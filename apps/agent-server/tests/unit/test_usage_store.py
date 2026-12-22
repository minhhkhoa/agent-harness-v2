#//- kiểm thử đơn vị cho RedisUsageStore: transaction atomic, cô lập project/tenant, chặn all và ':'
import pytest

from app.analytics import RedisUsageStore
from app.core.context import ExecutionContext
from app.core.errors import AppError


class _FakeUsagePipeline:
    #//- giả lập transaction pipeline của redis, chỉ commit khi gọi execute()
    def __init__(self, redis: "_FakeUsageRedis") -> None:
        self._redis = redis
        self._ops: list[tuple[str, tuple[object, ...]]] = []

    async def __aenter__(self) -> "_FakeUsagePipeline":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self._ops.clear()

    def sadd(self, key: str, value: str) -> "_FakeUsagePipeline":
        self._ops.append(("sadd", (key, value)))
        return self

    def hincrby(self, key: str, field: str, amount: int = 1) -> "_FakeUsagePipeline":
        self._ops.append(("hincrby", (key, field, amount)))
        return self

    async def execute(self) -> list[int]:
        self._redis.executed_transactions += 1
        results: list[int] = []
        for op, args in self._ops:
            if op == "sadd":
                key, value = str(args[0]), str(args[1])
                bucket = self._redis.sets.setdefault(key, set())
                before = len(bucket)
                bucket.add(value)
                results.append(len(bucket) - before)
            elif op == "hincrby":
                key, field, amount = str(args[0]), str(args[1]), int(args[2])  # type: ignore[arg-type]
                h = self._redis.hashes.setdefault(key, {})
                next_val = int(h.get(field, "0")) + amount
                h[field] = str(next_val)
                results.append(next_val)
        self._ops.clear()
        return results


class _FakeUsageRedis:
    #//- giả lập set/hash redis có transaction pipeline để kiểm tra tính atomic
    def __init__(self) -> None:
        self.sets: dict[str, set[str]] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.executed_transactions = 0

    async def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    def pipeline(self, transaction: bool = True) -> _FakeUsagePipeline:
        assert transaction is True
        return _FakeUsagePipeline(self)


def _ctx(project: str, tenant: str = "default") -> ExecutionContext:
    return ExecutionContext(project_code=project, tenant_id=tenant, session_id="s1")


@pytest.mark.asyncio
async def test_usage_store_isolation_transaction_and_filters() -> None:
    #//- ghi usage phải chạy qua pipeline transaction và thống kê đúng phạm vi project/tenant/ngày/tháng
    redis = _FakeUsageRedis()
    store = RedisUsageStore(redis)  # type: ignore[arg-type]

    await store.record(_ctx("demo", "default"), "gpt-a", 10, 5, 15, feature="agent:bot_1", date_str="2026-11-10", cached_tokens=4)
    await store.record(_ctx("demo", "loc_01"), "gpt-a", 20, 10, 30, feature="agent:bot_1", date_str="2026-12-01", cached_tokens=10)
    await store.record(_ctx("demo", "loc_01"), "gpt-b", 40, 20, 60, feature="summarizer", date_str="2026-12-15", cached_tokens=20)
    await store.record(_ctx("other", "loc_01"), "gpt-c", 100, 100, 200, feature="agent:other", date_str="2026-12-15", cached_tokens=50)

    assert redis.executed_transactions == 4

    rep_loc_dec = await store.get_usage("demo", tenant_id="loc_01", month="2026-12")
    assert rep_loc_dec.prompt_tokens == 60
    assert rep_loc_dec.completion_tokens == 30
    assert rep_loc_dec.total_tokens == 90
    assert rep_loc_dec.cached_tokens == 30
    assert rep_loc_dec.llm_calls == 2
    assert rep_loc_dec.model_breakdown == {"gpt-a": 30, "gpt-b": 60}
    assert rep_loc_dec.feature_breakdown == {"agent:bot_1": 30, "summarizer": 60}
    assert list(rep_loc_dec.tenant_breakdown.keys()) == ["loc_01"]

    rep_all = await store.get_usage("demo", tenant_id="all")
    assert rep_all.total_tokens == 105
    assert rep_all.cached_tokens == 34
    assert rep_all.llm_calls == 3
    assert set(rep_all.tenant_breakdown.keys()) == {"default", "loc_01"}
    assert "gpt-c" not in rep_all.model_breakdown

    rep_range = await store.get_usage("demo", tenant_id="all", start_date="2026-12-01", end_date="2026-12-10")
    assert rep_range.total_tokens == 30
    assert rep_range.llm_calls == 1
    assert list(rep_range.daily_breakdown.keys()) == ["2026-12-01"]


@pytest.mark.asyncio
async def test_usage_store_rejects_reserved_all_and_invalid_keyspace() -> None:
    #//- cấm ghi tenant_id='all' và cấm ':' hoặc whitespace trong project_code/tenant_id bằng AppError 400
    store = RedisUsageStore(_FakeUsageRedis())  # type: ignore[arg-type]

    with pytest.raises(AppError) as exc_all:
        await store.record(_ctx("demo", "all"), "gpt-a", 1, 1, 2)
    assert exc_all.value.status_code == 400

    with pytest.raises(AppError) as exc_proj:
        await store.record(_ctx("demo:bad", "loc_01"), "gpt-a", 1, 1, 2)
    assert exc_proj.value.status_code == 400

    with pytest.raises(AppError) as exc_tenant:
        await store.record(_ctx("demo", "loc:01"), "gpt-a", 1, 1, 2)
    assert exc_tenant.value.status_code == 400

    with pytest.raises(AppError) as exc_ws:
        await store.get_usage("demo proj", tenant_id="default")
    assert exc_ws.value.status_code == 400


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
