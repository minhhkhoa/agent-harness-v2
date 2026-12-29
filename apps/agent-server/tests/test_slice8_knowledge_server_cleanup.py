#//- kiểm thử dọn dẹp bảo mật, đồng bộ redis key, verifier và inspection api của apps/knowledge-server (slice 8)
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_KS_DIR = Path(__file__).resolve().parent.parent.parent / "knowledge-server"


def test_knowledge_server_router_has_no_compat_router() -> None:
    router_src = (_KS_DIR / "api" / "v1" / "router.py").read_text(encoding="utf-8")
    main_src = (_KS_DIR / "main.py").read_text(encoding="utf-8")
    assert "api_v1_compat_router" not in router_src
    assert "api_v1_compat_router" not in main_src
    assert 'prefix="/api/v1/knowledge"' in router_src


def test_knowledge_server_health_does_not_leak_mysql_details() -> None:
    main_src = (_KS_DIR / "main.py").read_text(encoding="utf-8")
    assert "mysql_host" not in main_src
    assert "mysql_port" not in main_src
    assert "mysql_database" not in main_src
    assert "allow_credentials=not _allow_wildcard" in main_src


def test_knowledge_server_security_uses_compare_digest() -> None:
    security_src = (_KS_DIR / "core" / "security.py").read_text(encoding="utf-8")
    assert "secrets.compare_digest" in security_src


def test_knowledge_server_redis_key_matches_agent_server_registry() -> None:
    redis_src = (_KS_DIR / "core" / "redis_client.py").read_text(encoding="utf-8")
    config_src = (_KS_DIR / "core" / "config.py").read_text(encoding="utf-8")
    assert "agent_brain:rag:dataset:" not in redis_src
    assert ":rag_datasets:" in redis_src
    assert ":rag_cache:*" in redis_src
    assert "6379" in config_src


def test_knowledge_server_exposes_inspection_api_endpoints() -> None:
    docs_src = (_KS_DIR / "api" / "v1" / "documents.py").read_text(encoding="utf-8")
    for route in (
        '@router.get("/documents")',
        '@router.get("/documents/{document_id}/status")',
        '@router.get("/documents/{document_id}/chunks")',
        '@router.post("/parser/preview")',
        '@router.post("/retrieval-test")',
    ):
        assert route in docs_src, f"thiếu endpoint inspection api: {route}"


def test_knowledge_server_verifier_detects_missing_numbers_and_delimiter() -> None:
    script = (
        "import asyncio, sys; "
        f"sys.path.insert(0, {str(_KS_DIR)!r}); "
        "from normalizer.verifier_agent import VerifierAgent; "
        "v = VerifierAgent(); "
        "v.api_key = ''; "
        "raw = 'Bảng giá: Gói A 299000, Gói B 599000, Gói C 999000, bảo hành 24 tháng.'; "
        "r_no_delim = asyncio.run(v.verify(raw, 'Gói A 299000 Gói B 599000')); "
        "assert r_no_delim['passed'] is False, r_no_delim; "
        "r_lost_nums = asyncio.run(v.verify(raw, '### [Bảng giá]\\nGói A giá ưu đãi, Gói B giá tốt.')); "
        "assert r_lost_nums['passed'] is False, r_lost_nums; "
        "r_ok = asyncio.run(v.verify(raw, '### [Bảng giá]\\nGói A 299000, Gói B 599000, Gói C 999000, bảo hành 24 tháng.')); "
        "assert r_ok['passed'] is True, r_ok"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    if "ModuleNotFoundError" in proc.stderr:
        pytest.skip(f"môi trường test thiếu dependency riêng của knowledge-server: {proc.stderr.strip()}")
    assert proc.returncode == 0, proc.stderr


def test_knowledge_server_config_fails_fast_when_secrets_missing() -> None:
    script = (
        "import sys; "
        f"sys.path.insert(0, {str(_KS_DIR)!r}); "
        "from core.config import Settings; "
        "s = Settings(AGENT_BRAIN_AUTH_ENABLED=True, AGENT_BRAIN_API_KEY='', MYSQL_PASSWORD=''); "
        "s.validate_required_secrets()"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    if "ModuleNotFoundError" in proc.stderr:
        pytest.skip(f"môi trường test thiếu dependency riêng của knowledge-server: {proc.stderr.strip()}")
    assert proc.returncode != 0
    assert "AGENT_BRAIN_API_KEY" in proc.stderr
    assert "MYSQL_PASSWORD" in proc.stderr
