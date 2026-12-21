#//- kiểm thử tích hợp cho /logs, /api/logs/* (auth riêng, raw logs, sse stream) và /playground
import asyncio
import logging

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.main import create_app
from app.observability import InMemoryLogBuffer, InMemoryTraceStore, LogEntry, TraceRecord


@pytest.mark.asyncio
async def test_logs_api_requires_separate_logs_api_key_and_fails_fast() -> None:
    #//- thiếu cấu hình LOGS_API_KEY phải trả 500 fail-fast
    app_no_key = create_app(Settings(app_env="test", api_key="main-key", logs_api_key=None, redis_url=None))
    async with AsyncClient(transport=ASGITransport(app=app_no_key), base_url="http://test") as client:
        resp = await client.get("/api/logs/traces")
        assert resp.status_code == 500

    #//- cấu hình đầy đủ nhưng gửi sai/dùng nhầm api_key chính phải trả 401
    app = create_app(Settings(app_env="test", api_key="main-key", logs_api_key="logs-secret", redis_url=None))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        missing = await client.get("/api/logs/traces")
        assert missing.status_code == 401

        wrong_key = await client.get("/api/logs/traces", headers={"Authorization": "Bearer main-key"})
        assert wrong_key.status_code == 401

        ok = await client.get("/api/logs/traces", headers={"x-logs-api-key": "logs-secret"})
        assert ok.status_code == 200
        assert ok.json() == []


@pytest.mark.asyncio
async def test_logs_traces_raw_logs_and_html_pages() -> None:
    #//- xác nhận trả đúng trace, chi tiết trace, raw log và 2 trang html không lộ secret
    app = create_app(Settings(app_env="test", api_key="main-key", logs_api_key="logs-secret", redis_url=None))
    trace_store = InMemoryTraceStore()
    trace_store.add(
        TraceRecord(
            trace_id="trace_abc",
            session_id="sess_1",
            project_code="demo",
            tenant_id="default",
            agent_id="bot_1",
            user_message="Xin chào",
            reply_preview="Chào anh!",
        )
    )
    log_buffer = InMemoryLogBuffer()
    log_buffer.append(LogEntry(level="INFO", logger="test.logger", message="dòng log mẫu"))
    app.state.trace_store = trace_store
    app.state.log_buffer = log_buffer

    headers = {"Authorization": "Bearer logs-secret"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        traces_resp = await client.get("/api/logs/traces?project_code=demo", headers=headers)
        assert traces_resp.status_code == 200
        assert [t["trace_id"] for t in traces_resp.json()] == ["trace_abc"]

        detail_resp = await client.get("/api/logs/traces/trace_abc", headers=headers)
        assert detail_resp.status_code == 200
        assert detail_resp.json()["agent_id"] == "bot_1"

        not_found = await client.get("/api/logs/traces/unknown", headers=headers)
        assert not_found.status_code == 404

        #//- rest endpoint không chấp nhận query param ?token=, chỉ nhận header
        raw_query_rejected = await client.get("/api/logs/raw?token=logs-secret")
        assert raw_query_rejected.status_code == 401

        raw_resp = await client.get("/api/logs/raw", headers=headers)
        assert raw_resp.status_code == 200
        assert any(r["message"] == "dòng log mẫu" for r in raw_resp.json())

        logs_html = await client.get("/logs")
        assert logs_html.status_code == 200
        assert "logs-secret" not in logs_html.text
        assert "main-key" not in logs_html.text

        pg_html = await client.get("/playground")
        assert pg_html.status_code == 200
        assert "main-key" not in pg_html.text


@pytest.mark.asyncio
async def test_log_buffer_subscribe_unsubscribe_and_handler() -> None:
    #//- xác nhận subscribe/unsubscribe dọn sạch subscriber và handler nhận được log python
    buf = InMemoryLogBuffer(max_lines=10)
    token = buf.subscribe()
    assert buf.subscriber_count() == 1

    from app.observability.log_buffer import RingBufferLogHandler

    handler = RingBufferLogHandler(buf)
    logger = logging.getLogger("test.slice2c")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        logger.info("hello slice 2c")
        _loop, queue = token
        entry = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert "hello slice 2c" in entry.message
    finally:
        logger.removeHandler(handler)
        buf.unsubscribe(token)

    assert buf.subscriber_count() == 0
