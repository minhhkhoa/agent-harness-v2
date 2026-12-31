#//- kiểm thử xác thực inbound api key theo từng project_code, chống truy cập chéo dự án và đồng bộ .env.example
import json
import logging
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.core.schemas import (
    AgentMetadata,
    EcosystemResponse,
    RolePolicy,
    SyncPayload,
    SyncResult,
)
from app.llm.contract import LLMResponse
from app.main import create_app
from app.runtime.pipeline import ExecutionPipeline


class _InMemoryRegistry:
    #//- registry giả lập nhẹ trong bộ nhớ phục vụ test xác thực và cô lập project
    def __init__(self) -> None:
        self._agents: dict[str, dict[str, AgentMetadata]] = {}
        self._role_policies: dict[str, RolePolicy] = {}

    async def sync(self, payload: SyncPayload) -> SyncResult:
        bucket = self._agents.setdefault(payload.project_code, {})
        upserted = 0
        if payload.agent is not None:
            bucket[payload.agent.id] = payload.agent
            upserted += 1
        for ag in payload.agents:
            bucket[ag.id] = ag
            upserted += 1
        return SyncResult(
            project_code=payload.project_code,
            tenant_id=payload.tenant_id,
            upserted_agents=upserted,
        )

    async def get_ecosystem(self, project_code: str, tenant_id: str = "default") -> EcosystemResponse:
        return EcosystemResponse(
            project_code=project_code,
            tenant_id=tenant_id,
            agents=list(self._agents.get(project_code, {}).values()),
            tools=[],
            rag_datasets=[],
            role_policy=self._role_policies.get(project_code),
        )

    async def set_role_policy(self, project_code: str, policy: RolePolicy) -> RolePolicy:
        self._role_policies[project_code] = policy
        return policy


class _EchoLLMGateway:
    #//- mock llm gateway trả về phản hồi ngắn gọn để test luồng chat & openai-compat
    async def invoke(self, messages, tools, context, feature="default") -> LLMResponse:
        return LLMResponse(content=f"ok:{context.project_code}", model="mock", tier_name="tier1")

    async def stream(self, messages, tools, context, feature="default"):
        raise NotImplementedError


def _make_test_app(
    *,
    api_key: str | None = "admin-master-key",
    client_api_keys: str | None = None,
    proxy_signing_secrets: str | None = None,
) -> tuple[Any, _InMemoryRegistry]:
    #//- dựng app fastapi tách biệt không cần redis thật và gắn sẵn registry + pipeline
    settings = Settings(
        app_env="test",
        api_key=api_key,
        client_api_keys=client_api_keys,
        proxy_signing_secrets=proxy_signing_secrets,
        redis_url="",
    )
    app = create_app(settings=settings)
    registry = _InMemoryRegistry()
    app.state.registry = registry
    app.state.pipeline = ExecutionPipeline(
        registry=registry,
        llm_gateway=_EchoLLMGateway(),
    )
    return app, registry


@pytest.mark.asyncio
async def test_project_key_allows_own_project_and_blocks_cross_project() -> None:
    #//- key của proj_a chỉ được gọi đúng proj_a qua query, path, body, header và bị 403 khi gọi sang proj_b
    keys_json = json.dumps({"proj_a": "key-a-secret", "proj_b": "key-b-secret"})
    app, _registry = _make_test_app(client_api_keys=keys_json)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers_a = {"Authorization": "Bearer key-a-secret"}

        #//- sync đúng proj_a -> 200
        sync_ok = await client.post(
            "/api/agent/sync",
            headers=headers_a,
            json={
                "project_code": "proj_a",
                "agent": AgentMetadata(id="ag_a", name="Agent A", access_level="PUBLIC").model_dump(),
            },
        )
        assert sync_ok.status_code == 200

        #//- sync chéo sang proj_b -> 403
        sync_cross = await client.post(
            "/api/agent/sync",
            headers=headers_a,
            json={
                "project_code": "proj_b",
                "agent": AgentMetadata(id="ag_b", name="Agent B", access_level="PUBLIC").model_dump(),
            },
        )
        assert sync_cross.status_code == 403

        #//- query param ecosystem: đúng proj_a -> 200, sai proj_b -> 403
        eco_ok = await client.get("/api/agent/ecosystem", params={"project_code": "proj_a"}, headers=headers_a)
        assert eco_ok.status_code == 200
        eco_cross = await client.get("/api/agent/ecosystem", params={"project_code": "proj_b"}, headers=headers_a)
        assert eco_cross.status_code == 403

        #//- path param role-policy: đúng proj_a -> 200, sai proj_b -> 403
        pol_ok = await client.put(
            "/api/agent/role-policy/proj_a",
            headers=headers_a,
            json={"admin_roles": ["owner"], "internal_roles": ["staff"]},
        )
        assert pol_ok.status_code == 200
        pol_cross = await client.put(
            "/api/agent/role-policy/proj_b",
            headers=headers_a,
            json={"admin_roles": ["owner"], "internal_roles": ["staff"]},
        )
        assert pol_cross.status_code == 403

        #//- chat body: đúng proj_a -> 200, sai proj_b -> 403
        chat_ok = await client.post(
            "/api/agent/chat",
            headers=headers_a,
            json={"project_code": "proj_a", "message": "xin chào"},
        )
        assert chat_ok.status_code == 200
        chat_cross = await client.post(
            "/api/agent/chat",
            headers=headers_a,
            json={"project_code": "proj_b", "message": "xin chào"},
        )
        assert chat_cross.status_code == 403

        #//- openai-compat header x-project-code: đúng proj_a -> 200, sai proj_b -> 403
        oai_ok = await client.post(
            "/v1/chat/completions",
            headers={**headers_a, "x-project-code": "proj_a"},
            json={"model": "ag_a", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert oai_ok.status_code == 200
        oai_cross = await client.post(
            "/v1/chat/completions",
            headers={**headers_a, "x-project-code": "proj_b"},
            json={"model": "ag_a", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert oai_cross.status_code == 403

        #//- danh sách built-in tools dùng chung luôn đọc được với key dự án hợp lệ
        builtins_res = await client.get("/api/agent/builtins", headers=headers_a)
        assert builtins_res.status_code == 200


@pytest.mark.asyncio
async def test_admin_key_accesses_all_projects_and_rotation_list_works() -> None:
    #//- admin key truy cập được mọi dự án và 1 dự án có thể dùng danh sách key để rotate không downtime
    keys_json = json.dumps({"proj_a": ["key-a-old", "key-a-new"]})
    app, _registry = _make_test_app(api_key="admin-master-key", client_api_keys=keys_json)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        #//- cả 2 key cũ/mới đều gọi được proj_a nhưng bị chặn ở proj_b
        for key in ("key-a-old", "key-a-new"):
            ok = await client.get("/api/agent/ecosystem", params={"project_code": "proj_a"}, headers={"x-api-key": key})
            assert ok.status_code == 200
            denied = await client.get("/api/agent/ecosystem", params={"project_code": "proj_b"}, headers={"x-api-key": key})
            assert denied.status_code == 403

        #//- admin master key truy cập được cả proj_a lẫn proj_b
        for proj in ("proj_a", "proj_b"):
            res = await client.get(
                "/api/agent/ecosystem",
                params={"project_code": proj},
                headers={"Authorization": "Bearer admin-master-key"},
            )
            assert res.status_code == 200


@pytest.mark.asyncio
async def test_env_fallback_client_api_key_per_project(monkeypatch: pytest.MonkeyPatch) -> None:
    #//- hỗ trợ biến môi trường riêng CLIENT_API_KEY_<PROJECT_CODE> đồng nhất với PROXY_SIGNING_SECRET_<PROJECT_CODE>
    monkeypatch.setenv("CLIENT_API_KEY_MY_SHOP", "shop-env-key")
    app, _registry = _make_test_app(api_key=None, client_api_keys=None)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ok = await client.get(
            "/api/agent/ecosystem",
            params={"project_code": "my-shop"},
            headers={"Authorization": "Bearer shop-env-key"},
        )
        assert ok.status_code == 200

        denied = await client.get(
            "/api/agent/ecosystem",
            params={"project_code": "other-shop"},
            headers={"Authorization": "Bearer shop-env-key"},
        )
        assert denied.status_code == 403


@pytest.mark.asyncio
async def test_fail_fast_when_no_keys_or_invalid_json() -> None:
    #//- thiếu cả API_KEY lẫn CLIENT_API_KEYS hoặc sai json phải trả 500 fail-fast
    app_empty, _ = _make_test_app(api_key=None, client_api_keys=None)
    async with AsyncClient(transport=ASGITransport(app=app_empty), base_url="http://test") as client:
        res = await client.get("/api/agent/ecosystem", params={"project_code": "proj_a"}, headers={"x-api-key": "any"})
        assert res.status_code == 500

    app_bad_json, _ = _make_test_app(api_key="admin", client_api_keys="{not-json")
    async with AsyncClient(transport=ASGITransport(app=app_bad_json), base_url="http://test") as client:
        res = await client.get("/api/agent/ecosystem", params={"project_code": "proj_a"}, headers={"x-api-key": "admin"})
        assert res.status_code == 500


@pytest.mark.asyncio
async def test_warns_when_inbound_key_reuses_proxy_signing_secret(caplog: pytest.LogCaptureFixture) -> None:
    #//- ghi log cảnh báo khi dự án cấu hình trùng key chiều vào (CLIENT_API_KEYS) với chiều ra (PROXY_SIGNING_SECRETS)
    shared = "dangerous-reused-secret"
    app, _ = _make_test_app(
        api_key="admin-key",
        client_api_keys=json.dumps({"proj_a": shared}),
        proxy_signing_secrets=json.dumps({"proj_a": shared}),
    )
    with caplog.at_level(logging.WARNING, logger="app.core.security"):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            res = await client.get(
                "/api/agent/ecosystem",
                params={"project_code": "proj_a"},
                headers={"Authorization": f"Bearer {shared}"},
            )
            assert res.status_code == 200
    assert any("matches PROXY_SIGNING_SECRET" in rec.message for rec in caplog.records)


def test_env_example_contains_every_settings_field() -> None:
    #//- chốt tự động chống lệch: mọi field trong Settings (config.py) phải có mặt trong .env.example
    env_example_path = Path(__file__).resolve().parent.parent / ".env.example"
    declared_keys: set[str] = set()
    for raw_line in env_example_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        declared_keys.add(line.split("=", 1)[0].strip())

    expected_keys = {field_name.upper() for field_name in Settings.model_fields}
    missing = sorted(expected_keys - declared_keys)
    assert not missing, f".env.example is missing Settings keys: {missing}"
