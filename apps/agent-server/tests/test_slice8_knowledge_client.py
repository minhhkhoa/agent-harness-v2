#//- kiểm thử đơn vị cho ragcache và ragflowknowledgeclient (slice 8 - phần 2)
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.core.context import ExecutionContext
from app.core.schemas import RagDatasetMetadata
from app.knowledge import (
    KnowledgeClient,
    RagCache,
    RagflowKnowledgeClient,
    normalize_rag_query,
)


class _FakeRedis:
    #//- giả lập redis async tối thiểu cho test rag cache (get/set/scan_iter/delete)
    def __init__(self, *, fail_get: bool = False, fail_set: bool = False) -> None:
        self.store: dict[str, tuple[str, int | None]] = {}
        self.fail_get = fail_get
        self.fail_set = fail_set

    async def get(self, key: str) -> str | None:
        if self.fail_get:
            raise RuntimeError("redis down")
        item = self.store.get(key)
        return item[0] if item else None

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        if self.fail_set:
            raise RuntimeError("redis write error")
        self.store[key] = (value, ex)

    async def scan_iter(self, match: str = "*"):
        prefix = match[:-1] if match.endswith("*") else match
        for key in list(self.store.keys()):
            if key.startswith(prefix):
                yield key

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                removed += 1
        return removed


class _FakeRegistry:
    #//- giả lập registry trả rag_datasets cô lập theo (project_code, tenant_id)
    def __init__(self, data: dict[tuple[str, str], list[RagDatasetMetadata]]) -> None:
        self._data = data

    async def list_rag_datasets(
        self,
        project_code: str,
        tenant_id: str = "default",
    ) -> list[RagDatasetMetadata]:
        merged: dict[str, RagDatasetMetadata] = {}
        for ds in self._data.get((project_code, "default"), []):
            merged[ds.id] = ds
        if tenant_id != "default":
            for ds in self._data.get((project_code, tenant_id), []):
                merged[ds.id] = ds
        return list(merged.values())

    async def replace_rag_dataset_id(
        self,
        project_code: str,
        tenant_id: str,
        old_id: str,
        new_id: str,
    ) -> bool:
        for tid in ([tenant_id, "default"] if tenant_id != "default" else ["default"]):
            items = self._data.get((project_code, tid), [])
            for idx, ds in enumerate(items):
                if ds.id == old_id:
                    items[idx] = ds.model_copy(update={"id": new_id})
                    return True
        return False


def _ctx(project: str = "demo", tenant: str = "default") -> ExecutionContext:
    return ExecutionContext(
        project_code=project,
        tenant_id=tenant,
        session_id="s1",
        trace_id="t1",
        channel="web",
    )


def test_normalize_rag_query_basic() -> None:
    assert normalize_rag_query("  Giá Gói   A?? ") == "giá gói a"
    assert normalize_rag_query("Hello   World!.") == "hello world"


def test_client_conforms_to_protocol() -> None:
    client = RagflowKnowledgeClient(ragflow_api_url="http://ragflow.local")
    assert isinstance(client, KnowledgeClient)


@pytest.mark.asyncio
async def test_parallel_datasets_dedupe_filter_and_cache_hit() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/retrieval":
            body = json.loads(request.content.decode("utf-8"))
            calls.append(body)
            ds_id = body["dataset_ids"][0]
            if ds_id == "ds_1":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "chunks": [
                                {"id": "c1", "content": "chunk 1", "similarity": 0.9, "document_keyword": "doc1.pdf"},
                                {"id": "c_low", "content": "below threshold", "similarity": 0.1},
                            ]
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "chunks": [
                            #//- trùng id với ds_1 nhưng score cao hơn để kiểm tra giữ bản điểm cao nhất
                            {"id": "c1", "content": "chunk 1 better", "similarity": 0.95},
                            {"id": "c2", "content": "chunk 2", "similarity": 0.7},
                        ]
                    },
                },
            )
        return httpx.Response(404)

    redis = _FakeRedis()
    registry = _FakeRegistry(
        {
            ("demo", "default"): [
                RagDatasetMetadata(id="ds_1", name="FAQ"),
                RagDatasetMetadata(id="ds_2", name="Pricing"),
            ]
        }
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RagflowKnowledgeClient(
            ragflow_api_url="http://ragflow.local",
            ragflow_api_key="rk-test",
            registry=registry,
            cache=RagCache(redis, ttl_seconds=300),
            top_k=5,
            similarity_threshold=0.2,
            http_client=http,
        )
        res1 = await client.search(_ctx("demo", "default"), "  Giá gói   A? ")
        assert res1.cache_hit is False
        assert len(calls) == 2
        assert [c.chunk_id for c in res1.chunks] == ["c1", "c2"]
        assert res1.chunks[0].score == 0.95

        #//- lần 2 cùng ý nghĩa sau chuẩn hóa -> cache hit, không gọi lại ragflow
        res2 = await client.search(_ctx("demo", "default"), "giá gói a")
        assert res2.cache_hit is True
        assert len(calls) == 2
        assert [c.chunk_id for c in res2.chunks] == ["c1", "c2"]


@pytest.mark.asyncio
async def test_tenant_isolation_blocks_cross_tenant_dataset_and_cache() -> None:
    requested_ds: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        requested_ds.extend(body["dataset_ids"])
        return httpx.Response(
            200,
            json={"code": 0, "data": {"chunks": [{"id": "c_loc1", "content": "private loc1", "similarity": 0.8}]}},
        )

    redis = _FakeRedis()
    registry = _FakeRegistry(
        {
            ("demo", "default"): [RagDatasetMetadata(id="ds_default", name="Default")],
            ("demo", "loc_01"): [RagDatasetMetadata(id="ds_loc1", name="Loc1")],
            ("demo", "loc_02"): [RagDatasetMetadata(id="ds_loc2", name="Loc2")],
        }
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RagflowKnowledgeClient(
            ragflow_api_url="http://ragflow.local",
            registry=registry,
            cache=RagCache(redis, ttl_seconds=300),
            http_client=http,
        )
        #//- loc_01 cố truyền ds_loc2 -> bị chặn, chỉ gọi ds_loc1
        res_loc1 = await client.search(_ctx("demo", "loc_01"), "chính sách", dataset_ids=["ds_loc1", "ds_loc2"])
        assert requested_ds == ["ds_loc1"]
        assert res_loc1.dataset_ids == ["ds_loc1"]

        #//- default cố truyền ds_loc1 -> bị chặn hết -> no_datasets
        res_default = await client.search(_ctx("demo", "default"), "chính sách", dataset_ids=["ds_loc1"])
        assert res_default.skipped_reason == "no_datasets"
        assert res_default.chunks == []

        #//- loc_02 không được ăn cache của loc_01
        res_loc2 = await client.search(_ctx("demo", "loc_02"), "chính sách", dataset_ids=["ds_loc2"])
        assert res_loc2.cache_hit is False


@pytest.mark.asyncio
async def test_partial_failure_still_returns_healthy_dataset_chunks() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if body["dataset_ids"][0] == "ds_bad":
            return httpx.Response(500, text="internal error")
        return httpx.Response(
            200,
            json={"code": 0, "data": {"chunks": [{"id": "ok1", "content": "ok content", "similarity": 0.85}]}},
        )

    registry = _FakeRegistry(
        {
            ("demo", "default"): [
                RagDatasetMetadata(id="ds_bad", name="Bad"),
                RagDatasetMetadata(id="ds_ok", name="Ok"),
            ]
        }
    )
    redis = _FakeRedis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RagflowKnowledgeClient(
            ragflow_api_url="http://ragflow.local",
            registry=registry,
            cache=RagCache(redis, ttl_seconds=300),
            http_client=http,
        )
        res = await client.search(_ctx(), "hỏi thử")
        assert [c.chunk_id for c in res.chunks] == ["ok1"]
        #//- lỗi một phần không được ghi vào redis cache để tránh cache poisoning
        assert redis.store == {}


@pytest.mark.asyncio
async def test_full_failure_and_unhealable_dataset_do_not_cache() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/datasets":
            return httpx.Response(200, json={"code": 0, "data": []})
        return httpx.Response(404, text="dataset not found")

    redis = _FakeRedis()
    registry = _FakeRegistry(
        {("demo", "default"): [RagDatasetMetadata(id="ds_gone", name="Missing Menu")]}
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RagflowKnowledgeClient(
            ragflow_api_url="http://ragflow.local",
            registry=registry,
            cache=RagCache(redis, ttl_seconds=300),
            http_client=http,
        )
        res = await client.search(_ctx(), "hỏi món")
        assert res.chunks == []
        assert res.healed_dataset_ids == {}
        assert redis.store == {}


@pytest.mark.asyncio
async def test_self_healing_dataset_id_retries_once() -> None:
    retrieval_calls: list[str] = []
    list_names: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/datasets":
            list_names.append(request.url.params.get("name"))
            return httpx.Response(
                200,
                json={"code": 0, "data": [{"id": "ds_new_id", "name": "Menu Chinh"}]},
            )
        if request.url.path == "/api/v1/retrieval":
            body = json.loads(request.content.decode("utf-8"))
            ds_id = body["dataset_ids"][0]
            retrieval_calls.append(ds_id)
            if ds_id == "ds_stale_id":
                return httpx.Response(200, json={"code": 102, "message": "Dataset doesn't exist"})
            return httpx.Response(
                200,
                json={"code": 0, "data": {"chunks": [{"id": "h1", "content": "recovered", "similarity": 0.9}]}},
            )
        return httpx.Response(404)

    registry = _FakeRegistry(
        {("demo", "default"): [RagDatasetMetadata(id="ds_stale_id", name="Menu Chinh")]}
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RagflowKnowledgeClient(
            ragflow_api_url="http://ragflow.local",
            registry=registry,
            http_client=http,
        )
        res = await client.search(_ctx(), "món đặc biệt")
        assert list_names == ["Menu Chinh"]
        assert retrieval_calls == ["ds_stale_id", "ds_new_id"]
        assert res.healed_dataset_ids == {"ds_stale_id": "ds_new_id"}
        assert res.dataset_ids == ["ds_new_id"]
        assert [c.chunk_id for c in res.chunks] == ["h1"]

        #//- lượt sau phải gọi thẳng ds_new_id đã lưu lại vào registry, không còn 404 ds_stale_id
        res2 = await client.search(_ctx(), "món đặc biệt 2", use_cache=False)
        assert retrieval_calls == ["ds_stale_id", "ds_new_id", "ds_new_id"]
        assert res2.healed_dataset_ids == {}


@pytest.mark.asyncio
async def test_cache_fail_soft_and_invalidate_tenant() -> None:
    redis = _FakeRedis()
    cache = RagCache(redis, ttl_seconds=300)
    await cache.set(
        _ctx("demo", "loc_01"),
        "abc",
        ["ds1"],
        5,
        0.2,
        await RagflowKnowledgeClient(ragflow_api_url="").search(_ctx("demo", "loc_01"), "abc"),
    )
    await cache.set(
        _ctx("demo", "loc_02"),
        "abc",
        ["ds2"],
        5,
        0.2,
        await RagflowKnowledgeClient(ragflow_api_url="").search(_ctx("demo", "loc_02"), "abc"),
    )
    deleted = await cache.invalidate_tenant("demo", "loc_01")
    assert deleted == 1
    assert len(redis.store) == 1

    broken_cache = RagCache(_FakeRedis(fail_get=True, fail_set=True), ttl_seconds=300)
    assert await broken_cache.get(_ctx(), "abc", ["ds1"], 5, 0.2) is None


@pytest.mark.asyncio
async def test_health_and_not_configured() -> None:
    unconfigured = RagflowKnowledgeClient()
    res = await unconfigured.search(_ctx(), "hello")
    assert res.skipped_reason == "not_configured"
    assert await unconfigured.health() is False

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "healthy"})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        ks_client = RagflowKnowledgeClient(
            knowledge_server_url="http://knowledge.local",
            http_client=http,
        )
        assert await ks_client.health() is True
