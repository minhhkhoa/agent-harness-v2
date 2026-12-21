#//- kiểm thử tích hợp redis registry về cô lập multi-project, multi-tenant và crud policy
import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from redis.asyncio import Redis

from app.core.config import Settings, get_settings
from app.core.registry import RedisRegistry
from app.main import create_app

REDIS_TEST_URL = os.getenv("TEST_REDIS_URL", "redis://localhost:6379/15")
TEST_API_KEY = "slice1-test-key"
HEADERS = {"Authorization": f"Bearer {TEST_API_KEY}"}


@pytest.fixture
def isolated_env(monkeypatch: pytest.MonkeyPatch):
    #//- tạo cặp project_code ngẫu nhiên để tránh đụng dữ liệu giữa các lần chạy test
    suffix = uuid4().hex[:8]
    proj_a = f"test_proj_a_{suffix}"
    proj_b = f"test_proj_b_{suffix}"
    monkeypatch.setenv("API_KEY", TEST_API_KEY)
    monkeypatch.setenv("REDIS_URL", REDIS_TEST_URL)
    get_settings.cache_clear()
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(
        api_key=TEST_API_KEY,
        redis_url=REDIS_TEST_URL,
    )
    with TestClient(app) as client:
        yield client, proj_a, proj_b
    get_settings.cache_clear()


async def _cleanup_projects(*project_codes: str) -> None:
    redis_client = Redis.from_url(REDIS_TEST_URL, decode_responses=True)
    registry = RedisRegistry(redis_client)
    try:
        for code in project_codes:
            await registry.delete_project_keys(code)
    finally:
        await redis_client.aclose()


async def test_registry_requires_api_key(isolated_env) -> None:
    client, proj_a, proj_b = isolated_env
    try:
        resp = client.get("/api/agent/ecosystem", params={"project_code": proj_a})
        assert resp.status_code == 401
    finally:
        await _cleanup_projects(proj_a, proj_b)


async def test_tenant_and_project_isolation(isolated_env) -> None:
    #//- xác nhận default không thấy loc_01; loc_01 thấy default+loc_01 và không thấy loc_02
    client, proj_a, proj_b = isolated_env
    try:
        sync_resp = client.post(
            "/api/agent/sync",
            headers=HEADERS,
            json={
                "project_code": proj_a,
                "tenant_id": "default",
                "agents": [
                    {"id": "ag_shared", "name": "Shared Agent", "tenant_id": "default"},
                    {"id": "ag_override", "name": "Default Override", "tenant_id": "default"},
                    {"id": "ag_loc01", "name": "Loc 01 Agent", "tenant_id": "loc_01"},
                    {"id": "ag_override", "name": "Loc 01 Override", "tenant_id": "loc_01"},
                    {"id": "ag_loc02", "name": "Loc 02 Agent", "tenant_id": "loc_02"},
                ],
                "tools": [
                    {"id": "tool_default", "name": "Default Tool", "tenant_id": "default"},
                    {"id": "tool_loc01", "name": "Loc 01 Tool", "tenant_id": "loc_01"},
                    {"id": "tool_loc02", "name": "Loc 02 Tool", "tenant_id": "loc_02"},
                ],
                "rag_datasets": [
                    {"id": "ds_default", "name": "Default DS"},
                ],
            },
        )
        assert sync_resp.status_code == 200
        assert sync_resp.json()["upserted_agents"] == 5
        assert sync_resp.json()["upserted_tools"] == 3

        #//- default chỉ thấy default
        eco_default = client.get(
            "/api/agent/ecosystem",
            headers=HEADERS,
            params={"project_code": proj_a, "tenant_id": "default"},
        ).json()
        assert [a["id"] for a in eco_default["agents"]] == ["ag_override", "ag_shared"]
        assert [t["id"] for t in eco_default["tools"]] == ["tool_default"]
        assert eco_default["agents"][0]["name"] == "Default Override"

        #//- loc_01 thấy default + loc_01 (có overlay), không thấy loc_02
        eco_loc01 = client.get(
            "/api/agent/ecosystem",
            headers=HEADERS,
            params={"project_code": proj_a, "tenant_id": "loc_01"},
        ).json()
        assert [a["id"] for a in eco_loc01["agents"]] == ["ag_loc01", "ag_override", "ag_shared"]
        loc01_override = next(a for a in eco_loc01["agents"] if a["id"] == "ag_override")
        assert loc01_override["name"] == "Loc 01 Override"
        assert [t["id"] for t in eco_loc01["tools"]] == ["tool_default", "tool_loc01"]

        #//- loc_01 không lấy được tài nguyên riêng của loc_02
        assert (
            client.get(
                "/api/agent/agents/ag_loc02",
                headers=HEADERS,
                params={"project_code": proj_a, "tenant_id": "loc_01"},
            ).status_code
            == 404
        )
        assert (
            client.get(
                "/api/agent/tools/tool_loc02",
                headers=HEADERS,
                params={"project_code": proj_a, "tenant_id": "loc_01"},
            ).status_code
            == 404
        )

        #//- project khác tuyệt đối không fallback sang proj_a
        eco_b = client.get(
            "/api/agent/ecosystem",
            headers=HEADERS,
            params={"project_code": proj_b, "tenant_id": "default"},
        ).json()
        assert eco_b["agents"] == []
        assert eco_b["tools"] == []
        assert eco_b["rag_datasets"] == []

        #//- kiểm tra sync status full=true
        status = client.get(
            "/api/agent/sync/status",
            headers=HEADERS,
            params={"project_code": proj_a, "full": "true"},
        ).json()
        assert status["agent_count"] == 5
        assert status["tool_count"] == 3
        assert status["rag_dataset_count"] == 1
        assert status["tenants"]["loc_01"]["agents"] == 2

        #//- xóa agent ở default không ảnh hưởng loc_01
        del_resp = client.post(
            "/api/agent/sync",
            headers=HEADERS,
            json={
                "project_code": proj_a,
                "tenant_id": "default",
                "delete_agent_ids": ["ag_shared"],
            },
        )
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted_agents"] == 1
        assert (
            client.get(
                "/api/agent/agents/ag_shared",
                headers=HEADERS,
                params={"project_code": proj_a, "tenant_id": "default"},
            ).status_code
            == 404
        )
        assert (
            client.get(
                "/api/agent/agents/ag_loc01",
                headers=HEADERS,
                params={"project_code": proj_a, "tenant_id": "loc_01"},
            ).status_code
            == 200
        )
    finally:
        await _cleanup_projects(proj_a, proj_b)


async def test_role_and_guardrails_policy_crud(isolated_env) -> None:
    #//- kiểm tra đủ get/put/delete cho role_policy và guardrails_policy
    client, proj_a, proj_b = isolated_env
    try:
        assert (
            client.get(f"/api/agent/role-policy/{proj_a}", headers=HEADERS).status_code == 404
        )
        put_role = client.put(
            f"/api/agent/role-policy/{proj_a}",
            headers=HEADERS,
            json={
                "admin_roles": ["owner"],
                "internal_roles": ["staff"],
                "role_agent_map": {"staff": ["ag_shared"]},
            },
        )
        assert put_role.status_code == 200
        assert (
            client.get(f"/api/agent/role-policy/{proj_a}", headers=HEADERS).json()["admin_roles"]
            == ["owner"]
        )
        assert (
            client.get(f"/api/agent/role-policy/{proj_b}", headers=HEADERS).status_code == 404
        )
        assert (
            client.delete(f"/api/agent/role-policy/{proj_a}", headers=HEADERS).json()
            == {"deleted": True}
        )

        assert (
            client.get(f"/api/agent/guardrails-policy/{proj_a}", headers=HEADERS).status_code
            == 404
        )
        put_guard = client.put(
            f"/api/agent/guardrails-policy/{proj_a}",
            headers=HEADERS,
            json={"injection_enabled": True, "output_unmask_mode": "keep_masked"},
        )
        assert put_guard.status_code == 200
        assert (
            client.get(f"/api/agent/guardrails-policy/{proj_a}", headers=HEADERS).json()[
                "output_unmask_mode"
            ]
            == "keep_masked"
        )
        assert (
            client.delete(f"/api/agent/guardrails-policy/{proj_a}", headers=HEADERS).json()
            == {"deleted": True}
        )
    finally:
        await _cleanup_projects(proj_a, proj_b)


async def test_sync_inherits_payload_tenant_and_validates_guardrails_bounds(isolated_env) -> None:
    #//- đảm bảo agent/tool đơn lẻ không truyền tenant_id phải kế thừa payload.tenant_id
    client, proj_a, proj_b = isolated_env
    try:
        resp = client.post(
            "/api/agent/sync",
            headers=HEADERS,
            json={
                "project_code": proj_a,
                "tenant_id": "loc_01",
                "agent": {"id": "ag_inherited", "name": "Inherited Agent"},
                "tool": {"id": "tool_inherited", "name": "Inherited Tool"},
            },
        )
        assert resp.status_code == 200
        assert (
            client.get(
                "/api/agent/agents/ag_inherited",
                headers=HEADERS,
                params={"project_code": proj_a, "tenant_id": "default"},
            ).status_code
            == 404
        )
        ag_loc01 = client.get(
            "/api/agent/agents/ag_inherited",
            headers=HEADERS,
            params={"project_code": proj_a, "tenant_id": "loc_01"},
        )
        assert ag_loc01.status_code == 200
        assert ag_loc01.json()["tenant_id"] == "loc_01"

        tl_loc01 = client.get(
            "/api/agent/tools/tool_inherited",
            headers=HEADERS,
            params={"project_code": proj_a, "tenant_id": "loc_01"},
        )
        assert tl_loc01.status_code == 200
        assert tl_loc01.json()["tenant_id"] == "loc_01"

        #//- kiểm tra biên guardrails_policy trả 422
        assert (
            client.put(
                f"/api/agent/guardrails-policy/{proj_a}",
                headers=HEADERS,
                json={"injection_threshold": 1.5},
            ).status_code
            == 422
        )
        assert (
            client.put(
                f"/api/agent/guardrails-policy/{proj_a}",
                headers=HEADERS,
                json={"pii_ttl_seconds": 0},
            ).status_code
            == 422
        )
    finally:
        await _cleanup_projects(proj_a, proj_b)


def test_registry_returns_config_error_when_redis_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    #//- kiểm tra fail-fast 500 config_error khi gọi /api/agent/* mà chưa cấu hình REDIS_URL
    monkeypatch.setenv("API_KEY", TEST_API_KEY)
    monkeypatch.delenv("REDIS_URL", raising=False)
    get_settings.cache_clear()
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(
        api_key=TEST_API_KEY,
        redis_url=None,
    )
    with TestClient(app) as client:
        resp = client.get(
            "/api/agent/ecosystem",
            headers=HEADERS,
            params={"project_code": "demo"},
        )
        assert resp.status_code == 500
        assert resp.json()["error"] == "config_error"
    get_settings.cache_clear()

