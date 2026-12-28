#//- lưu trữ và thống kê usage token/llm calls trên redis cô lập theo project_code và tenant_id
import re
from datetime import datetime, timezone
from typing import Protocol

from pydantic import BaseModel, Field
from redis.asyncio import Redis

from app.core.context import ExecutionContext
from app.core.enums import DEFAULT_TENANT_ID
from app.core.errors import AppError

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
_INVALID_SEGMENT_RE = re.compile(r"[:\s]")


def _normalize_project(project_code: str) -> str:
    cleaned = project_code.strip()
    if not cleaned:
        raise AppError("project_code must not be empty", status_code=400, code="bad_request")
    if _INVALID_SEGMENT_RE.search(cleaned):
        raise AppError("project_code must not contain ':' or whitespace", status_code=400, code="bad_request")
    return cleaned


def _normalize_tenant(tenant_id: str | None) -> str:
    cleaned = (tenant_id or "").strip()
    if not cleaned:
        return "default"
    if _INVALID_SEGMENT_RE.search(cleaned):
        raise AppError("tenant_id must not contain ':' or whitespace", status_code=400, code="bad_request")
    return cleaned


def _utc_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _validate_filter_date(value: str | None, field_name: str, pattern: re.Pattern[str], fmt: str) -> str | None:
    if value is None or not value.strip():
        return None
    cleaned = value.strip()
    if not pattern.match(cleaned):
        raise AppError(f"invalid {field_name} format, expected {fmt}", status_code=400, code="bad_request")
    return cleaned


class UsageTenantBucket(BaseModel):
    #//- tổng hợp token và lượt gọi llm theo 1 nhóm (tenant hoặc ngày)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    llm_calls: int = 0


class UsageReportResponse(BaseModel):
    #//- kết quả thống kê trả về từ GET /api/agent/usage
    project_code: str
    tenant_id: str
    start_date: str | None = None
    end_date: str | None = None
    month: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    llm_calls: int = 0
    model_breakdown: dict[str, int] = Field(default_factory=dict)
    feature_breakdown: dict[str, int] = Field(default_factory=dict)
    tenant_breakdown: dict[str, UsageTenantBucket] = Field(default_factory=dict)
    daily_breakdown: dict[str, UsageTenantBucket] = Field(default_factory=dict)


class UsageRecorder(Protocol):
    #//- giao diện ghi nhận token sau mỗi lần gọi llm (dùng chung cho pipeline và summarizer)
    async def record(
        self,
        ctx: ExecutionContext,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        feature: str = "default",
        date_str: str | None = None,
        cached_tokens: int = 0,
    ) -> None: ...


class RedisUsageStore:
    #//- kho thống kê usage trên redis dùng hincrby atomic để tránh race condition khi nhiều request đồng thời
    def __init__(self, redis_client: Redis, key_prefix: str = "agent_brain") -> None:
        self._redis = redis_client
        self._prefix = key_prefix.strip(":")

    def _tenants_key(self, project_code: str) -> str:
        return f"{self._prefix}:{_normalize_project(project_code)}:usage:tenants"

    def _dates_key(self, project_code: str, tenant_id: str) -> str:
        return f"{self._prefix}:{_normalize_project(project_code)}:usage:{_normalize_tenant(tenant_id)}:dates"

    def _day_key(self, project_code: str, tenant_id: str, date_str: str) -> str:
        return f"{self._prefix}:{_normalize_project(project_code)}:usage:{_normalize_tenant(tenant_id)}:day:{date_str}"

    async def record(
        self,
        ctx: ExecutionContext,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        feature: str = "default",
        date_str: str | None = None,
        cached_tokens: int = 0,
    ) -> None:
        #//- cộng dồn token và llm_calls nguyên tử trong 1 transaction redis
        project = _normalize_project(ctx.project_code)
        tenant = _normalize_tenant(ctx.tenant_id)
        if tenant.lower() == "all":
            raise AppError("tenant_id 'all' is reserved for usage queries", status_code=400, code="bad_request")
        day = _validate_filter_date(date_str, "date", _DATE_RE, "YYYY-MM-DD") or _utc_today()

        safe_prompt = max(0, int(prompt_tokens))
        safe_completion = max(0, int(completion_tokens))
        safe_total = max(0, int(total_tokens)) if total_tokens else (safe_prompt + safe_completion)
        safe_cached = max(0, int(cached_tokens))
        model_key = (model or "unknown").strip() or "unknown"
        feature_key = (feature or "default").strip() or "default"

        day_hash_key = self._day_key(project, tenant, day)
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.sadd(self._tenants_key(project), tenant)
            pipe.sadd(self._dates_key(project, tenant), day)
            pipe.hincrby(day_hash_key, "prompt_tokens", safe_prompt)
            pipe.hincrby(day_hash_key, "completion_tokens", safe_completion)
            pipe.hincrby(day_hash_key, "total_tokens", safe_total)
            pipe.hincrby(day_hash_key, "cached_tokens", safe_cached)
            pipe.hincrby(day_hash_key, "llm_calls", 1)
            pipe.hincrby(day_hash_key, f"model:{model_key}", safe_total)
            pipe.hincrby(day_hash_key, f"feature:{feature_key}", safe_total)
            await pipe.execute()

    async def get_usage(
        self,
        project_code: str,
        tenant_id: str = DEFAULT_TENANT_ID,
        start_date: str | None = None,
        end_date: str | None = None,
        month: str | None = None,
    ) -> UsageReportResponse:
        #//- truy vấn và tổng hợp usage đúng phạm vi project_code, tenant_id (hoặc all) và khoảng ngày/tháng
        project = _normalize_project(project_code)
        norm_tenant = _normalize_tenant(tenant_id)
        norm_start = _validate_filter_date(start_date, "start_date", _DATE_RE, "YYYY-MM-DD")
        norm_end = _validate_filter_date(end_date, "end_date", _DATE_RE, "YYYY-MM-DD")
        norm_month = _validate_filter_date(month, "month", _MONTH_RE, "YYYY-MM")

        if norm_start and norm_end and norm_start > norm_end:
            raise AppError("start_date must be <= end_date", status_code=400, code="bad_request")

        report = UsageReportResponse(
            project_code=project,
            tenant_id=norm_tenant,
            start_date=norm_start,
            end_date=norm_end,
            month=norm_month,
        )

        if norm_tenant == "all":
            raw_tenants = await self._redis.smembers(self._tenants_key(project))
            target_tenants = sorted(str(t) for t in raw_tenants)
        else:
            target_tenants = [norm_tenant]

        for tenant in target_tenants:
            raw_dates = await self._redis.smembers(self._dates_key(project, tenant))
            for raw_day in sorted(str(d) for d in raw_dates):
                if norm_month and not raw_day.startswith(f"{norm_month}-"):
                    continue
                if norm_start and raw_day < norm_start:
                    continue
                if norm_end and raw_day > norm_end:
                    continue

                data = await self._redis.hgetall(self._day_key(project, tenant, raw_day))
                if not data:
                    continue

                p_tok = int(data.get("prompt_tokens", 0))
                c_tok = int(data.get("completion_tokens", 0))
                t_tok = int(data.get("total_tokens", 0))
                cached_tok = int(data.get("cached_tokens", 0))
                calls = int(data.get("llm_calls", 0))

                report.prompt_tokens += p_tok
                report.completion_tokens += c_tok
                report.total_tokens += t_tok
                report.cached_tokens += cached_tok
                report.llm_calls += calls

                tenant_bucket = report.tenant_breakdown.setdefault(tenant, UsageTenantBucket())
                tenant_bucket.prompt_tokens += p_tok
                tenant_bucket.completion_tokens += c_tok
                tenant_bucket.total_tokens += t_tok
                tenant_bucket.cached_tokens += cached_tok
                tenant_bucket.llm_calls += calls

                day_bucket = report.daily_breakdown.setdefault(raw_day, UsageTenantBucket())
                day_bucket.prompt_tokens += p_tok
                day_bucket.completion_tokens += c_tok
                day_bucket.total_tokens += t_tok
                day_bucket.cached_tokens += cached_tok
                day_bucket.llm_calls += calls

                for field, raw_val in data.items():
                    val = int(raw_val)
                    if field.startswith("model:"):
                        model_name = field[6:]
                        report.model_breakdown[model_name] = report.model_breakdown.get(model_name, 0) + val
                    elif field.startswith("feature:"):
                        feature_name = field[8:]
                        report.feature_breakdown[feature_name] = report.feature_breakdown.get(feature_name, 0) + val

        return report
