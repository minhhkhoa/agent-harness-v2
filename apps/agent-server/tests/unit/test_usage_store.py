#//- kiểm thử đơn vị cho RedisUsageStore: cô lập project/tenant, lọc ngày/tháng và breakdown model/feature
import pytest

from app.analytics import RedisUsageStore
from app.core.context import ExecutionContext
from app.core.errors import AppError


class _FakeUsageRedis:
    #//- giả lập set và hash redis tối giản để test hincrby atomic và lọc theo ngày/tháng
    def __init__(self) -> None:
        self.sets: dict[str, set[str]] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    async def sadd(self, key: str, value: str) -> int:
        bucket = self.sets.setdefault(key, set())
        before = len(bucket)
        bucket.add(value)
        return len(bucket) - before

    async def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    async def hincrby(self, key: str, field: str, amount: int = 1) -> int:
        h = self.hashes.setdefault(key, {})
        next_val = int(h.get(field, "0")) + amount
        h[field] = str(next_val)
        return next_val

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))


def _ctx(project: str, tenant: str = "default") -> ExecutionContext:
    return ExecutionContext(project_code=project, tenant_id=tenant, session_id="s1")


@pytest.mark.asyncio
async def test_usage_store_isolation_and_filters() -> None:
    #//- thống kê phải cô lập tuyệt đối theo project_code, hỗ trợ tenant_id cụ thể hoặc all, lọc tháng và khoảng ngày
    redis = _FakeUsageRedis()
    store = RedisUsageStore(redis)  # type: ignore[arg-type]

    await store.record(_ctx("demo", "default"), "gpt-a", 10, 5, 15, feature="agent:bot_1", date_str="2026-11-10")
    await store.record(_ctx("demo", "loc_01"), "gpt-a", 20, 10, 30, feature="agent:bot_1", date_str="2026-12-01")
    await store.record(_ctx("demo", "loc_01"), "gpt-b", 40, 20, 60, feature="summarizer", date_str="2026-12-15")
    await store.record(_ctx("other", "loc_01"), "gpt-c", 100, 100, 200, feature="agent:other", date_str="2026-12-15")

    #//- chỉ xem loc_01 trong tháng 12
    rep_loc_dec = await store.get_usage("demo", tenant_id="loc_01", month="2026-12")
    assert rep_loc_dec.prompt_tokens == 60
    assert rep_loc_dec.completion_tokens == 30
    assert rep_loc_dec.total_tokens == 90
    assert rep_loc_dec.llm_calls == 2
    assert rep_loc_dec.model_breakdown == {"gpt-a": 30, "gpt-b": 60}
    assert rep_loc_dec.feature_breakdown == {"agent:bot_1": 30, "summarizer": 60}
    assert list(rep_loc_dec.tenant_breakdown.keys()) == ["loc_01"]

    #//- xem tất cả tenant của project demo nhưng không được lẫn project other
    rep_all = await store.get_usage("demo", tenant_id="all")
    assert rep_all.total_tokens == 105
    assert rep_all.llm_calls == 3
    assert set(rep_all.tenant_breakdown.keys()) == {"default", "loc_01"}
    assert "gpt-c" not in rep_all.model_breakdown

    #//- lọc theo khoảng ngày chính xác
    rep_range = await store.get_usage("demo", tenant_id="all", start_date="2026-12-01", end_date="2026-12-10")
    assert rep_range.total_tokens == 30
    assert rep_range.llm_calls == 1
    assert list(rep_range.daily_breakdown.keys()) == ["2026-12-01"]


@pytest.mark.asyncio
async def test_usage_store_validates_date_and_month_formats() -> None:
    #//- định dạng ngày/tháng sai hoặc start_date > end_date phải ném AppError 400
    store = RedisUsageStore(_FakeUsageRedis())  # type: ignore[arg-type]

    with pytest.raises(AppError) as exc_month:
        await store.get_usage("demo", month="2026/12")
    assert exc_month.value.status_code == 400

    with pytest.raises(AppError) as exc_range:
        await store.get_usage("demo", start_date="2026-12-20", end_date="2026-12-01")
    assert exc_range.value.status_code == 400
