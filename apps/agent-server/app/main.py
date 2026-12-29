#//- điểm khởi tạo ứng dụng fastapi, quản lý lifespan redis/http pool và gắn router
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from redis.asyncio import Redis

from app.analytics.usage_store import RedisUsageStore
from app.api.chat import router as chat_router
from app.api.feedback import router as feedback_router
from app.api.health import router as health_router
from app.api.hitl import router as hitl_router
from app.api.logs import router as logs_router
from app.api.openai_compat import router as openai_compat_router
from app.api.playground import router as playground_router
from app.api.registry import router as registry_router
from app.api.usage import router as usage_router
from app.core.config import Settings, get_settings
from app.core.enums import ToolSource
from app.core.errors import AppError
from app.core.http_client import BaseToolHttpClient
from app.core.registry import RedisRegistry
from app.feedback import RedisFeedbackStore, RedisTraceSnapshotStore
from app.knowledge import RagCache, RagflowKnowledgeClient
from app.llm.gateway import TieredLLMGateway, load_llm_tiers_from_settings
from app.memory.short_term import RedisShortTermMemory
from app.memory.summarizer import BackgroundSummarizer
from app.observability.log_buffer import InMemoryLogBuffer, RingBufferLogHandler
from app.observability.logging_config import setup_logging
from app.observability.trace import InMemoryTraceStore
from app.prompts.builder import PromptBuilder
from app.routing.intent_router import IntentRouter
from app.runtime.hitl import RedisApprovalStore
from app.runtime.pipeline import ExecutionPipeline
from app.tools.builtin import build_pre_rag_retriever
from app.tools.builtin.executor import BuiltinToolExecutor, get_builtin_tool_contracts
from app.tools.contract import ToolContract
from app.tools.http_executor import HttpToolExecutor
from app.tools.registry import ToolRegistry


def _build_lifespan(app_settings: Settings):
    #//- tạo lifespan gắn với settings đã inject hoặc đọc từ môi trường
    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        #//- mở http pool, log handler, redis client, llm gateway và pipeline khi khởi động; đóng sạch khi tắt
        http_pool = BaseToolHttpClient()
        await http_pool.startup()
        app.state.http_client = http_pool

        #//- bật log terminal có màu ansi, utf-8 và đồng bộ logger uvicorn/fastapi/httpx
        setup_logging(version="0.1.0", log_level="INFO")

        log_buffer = InMemoryLogBuffer()
        log_handler = RingBufferLogHandler(log_buffer)
        log_handler.setLevel(logging.INFO)
        root_logger = logging.getLogger()
        root_logger.addHandler(log_handler)
        app.state.log_buffer = log_buffer

        trace_store = InMemoryTraceStore()
        app.state.trace_store = trace_store
        prompt_builder = PromptBuilder(default_timezone=app_settings.default_timezone)
        app.state.prompt_builder = prompt_builder

        tiers = load_llm_tiers_from_settings(app_settings)
        llm_gateway = TieredLLMGateway(tiers) if tiers else None
        app.state.llm_gateway = llm_gateway

        redis_client: Redis | None = None
        summarizer: BackgroundSummarizer | None = None
        knowledge_client: RagflowKnowledgeClient | None = None
        intent_router = IntentRouter()
        if app_settings.redis_url and app_settings.redis_url.strip():
            redis_client = Redis.from_url(app_settings.redis_url.strip(), decode_responses=True)
            registry = RedisRegistry(redis_client)
            rag_cache = RagCache(
                redis_client=redis_client,
                ttl_seconds=app_settings.rag_cache_ttl_seconds,
            )
            knowledge_client = RagflowKnowledgeClient(
                ragflow_api_url=app_settings.ragflow_api_url,
                ragflow_api_key=app_settings.ragflow_api_key,
                knowledge_server_url=app_settings.knowledge_server_url,
                knowledge_api_key=app_settings.knowledge_api_key,
                registry=registry,
                cache=rag_cache,
                top_k=app_settings.rag_top_k,
                similarity_threshold=app_settings.rag_similarity_threshold,
                timeout_seconds=app_settings.rag_timeout_seconds,
                http_client=http_pool.get_client() if http_pool.is_open else None,
            )
            pre_rag_retriever = build_pre_rag_retriever(
                knowledge_client,
                intent_router=intent_router,
            )
            usage_store = RedisUsageStore(redis_client=redis_client)
            trace_snapshot_store = RedisTraceSnapshotStore(
                redis_client=redis_client,
                ttl_seconds=app_settings.trace_snapshot_ttl_seconds,
            )
            feedback_store = RedisFeedbackStore(
                redis_client=redis_client,
                snapshot_store=trace_snapshot_store,
                ttl_seconds=app_settings.feedback_ttl_seconds,
            )
            approval_store = RedisApprovalStore(
                redis_client=redis_client,
                ttl_seconds=app_settings.hitl_approval_ttl_seconds,
            )
            tool_registry = ToolRegistry()
            tool_registry.register_executor(
                ToolSource.BUILTIN,
                BuiltinToolExecutor(
                    http_client=http_pool,
                    knowledge_client=knowledge_client,
                    intent_router=intent_router,
                ),
            )
            http_tool_executor = HttpToolExecutor(http_client=http_pool, settings=app_settings)
            tool_registry.register_executor(ToolSource.HTTP, http_tool_executor)
            for builtin_contract in get_builtin_tool_contracts():
                tool_registry.register_tool(builtin_contract)

            async def _registry_tool_runner(tool_name: str, args: dict[str, object], ctx):
                #//- ưu tiên tra cứu tool động từ redis theo đúng phạm vi project/tenant rồi fallback builtin
                eco = await registry.get_ecosystem(
                    project_code=ctx.project_code,
                    tenant_id=ctx.tenant_id,
                )
                matched = next(
                    (
                        t
                        for t in eco.tools
                        if t.is_active and (t.name == tool_name or t.id == tool_name)
                    ),
                    None,
                )
                if matched is not None:
                    contract = ToolContract.from_metadata(matched, project_code=ctx.project_code)
                    if contract.source == ToolSource.HTTP:
                        return await http_tool_executor.execute(contract, args, ctx)
                return await tool_registry.execute(tool_name, args, ctx)
            memory = RedisShortTermMemory(
                redis_client=redis_client,
                max_history_messages=app_settings.max_history_messages,
                ttl_seconds=app_settings.checkpoint_ttl_seconds,
            )
            keep_recent = max(1, min(20, app_settings.max_history_messages - 1)) if app_settings.max_history_messages > 1 else 1
            if app_settings.max_history_messages >= 2 and llm_gateway is not None:
                summarizer = BackgroundSummarizer(
                    memory=memory,
                    redis_client=redis_client,
                    llm_gateway=llm_gateway,
                    usage_recorder=usage_store,
                    trigger_messages=app_settings.max_history_messages,
                    keep_recent_messages=keep_recent,
                    lock_ttl_seconds=90,
                    llm_timeout_seconds=60.0,
                )
                memory.set_summarizer(summarizer)
            app.state.redis = redis_client
            app.state.registry = registry
            app.state.memory = memory
            app.state.summarizer = summarizer
            app.state.history_checker = memory
            app.state.usage_store = usage_store
            app.state.trace_snapshot_store = trace_snapshot_store
            app.state.feedback_store = feedback_store
            app.state.approval_store = approval_store
            app.state.rag_cache = rag_cache
            app.state.knowledge_client = knowledge_client
            app.state.tool_registry = tool_registry
            app.state.hitl_tool_runner = _registry_tool_runner
            app.state.pipeline = ExecutionPipeline(
                registry=registry,
                llm_gateway=llm_gateway,
                prompt_builder=prompt_builder,
                trace_store=trace_store,
                memory_provider=memory,
                usage_recorder=usage_store,
                trace_snapshot_store=trace_snapshot_store,
                tool_runner=_registry_tool_runner,
                approval_store=approval_store,
                knowledge_retriever=pre_rag_retriever,
            )
        else:
            app.state.redis = None
            app.state.registry = None
            app.state.memory = None
            app.state.summarizer = None
            app.state.history_checker = None
            app.state.usage_store = None
            app.state.trace_snapshot_store = None
            app.state.feedback_store = None
            app.state.approval_store = None
            app.state.rag_cache = None
            app.state.knowledge_client = None
            app.state.hitl_tool_runner = None
            app.state.pipeline = None

        try:
            yield
        finally:
            root_logger.removeHandler(log_handler)
            if summarizer is not None:
                await summarizer.aclose()
            if knowledge_client is not None:
                await knowledge_client.close()
            if llm_gateway is not None:
                await llm_gateway.aclose()
            if redis_client is not None:
                await redis_client.aclose()
            await http_pool.shutdown()

    return _lifespan


def create_app(settings: Settings | None = None) -> FastAPI:
    #//- khởi tạo ứng dụng fastapi dùng chung cho runtime và test (cho phép inject settings)
    app_settings = settings if settings is not None else get_settings()
    app = FastAPI(
        title="Agent Harness v2 — Agent Server",
        version="0.1.0",
        docs_url="/docs" if app_settings.app_env != "production" else None,
        redoc_url=None,
        lifespan=_build_lifespan(app_settings),
    )
    if settings is not None:
        app.dependency_overrides[get_settings] = lambda: app_settings

    @app.exception_handler(AppError)
    async def _handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        #//- chuẩn hóa định dạng lỗi domain trả về cho client
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.code, "message": exc.message},
        )

    app.include_router(health_router)
    app.include_router(registry_router)
    app.include_router(chat_router)
    app.include_router(hitl_router)
    app.include_router(feedback_router)
    app.include_router(usage_router)
    app.include_router(openai_compat_router)
    app.mount(
        "/playground/static",
        StaticFiles(directory=Path(__file__).resolve().parent / "web"),
        name="playground_static",
    )
    app.include_router(logs_router)
    app.include_router(playground_router)
    return app


app = create_app()
