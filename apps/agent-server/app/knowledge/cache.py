#//- redis rag cache cô lập theo (project_code, tenant_id) với chuẩn hóa query cơ bản (slice 8)
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

from app.core.context import ExecutionContext
from app.core.enums import DEFAULT_TENANT_ID
from app.knowledge.contract import KnowledgeSearchResult

logger = logging.getLogger("agent_server.knowledge.cache")

_WHITESPACE_RE = re.compile(r"\s+")
_TRAILING_PUNCT_RE = re.compile(r"[?!.,;:\u3002\uff1f\uff01]+$")


def normalize_rag_query(query: str) -> str:
    #//- chuẩn hóa cơ bản: trim, lowercase, gom khoảng trắng và bỏ dấu câu cuối (không hardcode ngôn ngữ)
    cleaned = _WHITESPACE_RE.sub(" ", (query or "").strip().lower())
    cleaned = _TRAILING_PUNCT_RE.sub("", cleaned).strip()
    return cleaned


def _normalize_tenant(tenant_id: str | None) -> str:
    value = (tenant_id or "").strip()
    return value or DEFAULT_TENANT_ID


class RagCache:
    #//- lớp cache kết quả tìm kiếm rag trên redis, fail-soft để không làm gãy luồng chính
    def __init__(self, redis_client: Any | None, ttl_seconds: int = 300) -> None:
        self._redis = redis_client
        self._ttl_seconds = max(0, int(ttl_seconds))

    def _key_prefix(self, project_code: str, tenant_id: str) -> str:
        return f"agent_brain:{project_code.strip()}:{_normalize_tenant(tenant_id)}:rag_cache:"

    def build_key(
        self,
        ctx: ExecutionContext,
        query: str,
        dataset_ids: list[str],
        top_k: int,
        similarity_threshold: float,
    ) -> str:
        #//- băm fingerprint từ query đã chuẩn hóa, danh sách dataset đã sort và tham số lọc
        payload = {
            "q": normalize_rag_query(query),
            "ds": sorted(set(dataset_ids)),
            "k": int(top_k),
            "th": round(float(similarity_threshold), 4),
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        return f"{self._key_prefix(ctx.project_code, ctx.tenant_id)}{digest}"

    async def get(
        self,
        ctx: ExecutionContext,
        query: str,
        dataset_ids: list[str],
        top_k: int,
        similarity_threshold: float,
    ) -> KnowledgeSearchResult | None:
        #//- đọc cache nếu ttl > 0; trả none khi miss hoặc redis gặp lỗi
        if self._redis is None or self._ttl_seconds <= 0 or not dataset_ids:
            return None
        key = self.build_key(ctx, query, dataset_ids, top_k, similarity_threshold)
        try:
            raw = await self._redis.get(key)
            if not raw:
                return None
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            result = KnowledgeSearchResult.model_validate_json(raw)
            return result.model_copy(update={"query": query, "cache_hit": True, "latency_ms": 0.0})
        except Exception as exc:
            logger.warning("[rag_cache] lỗi đọc cache key=%s: %s", key, exc)
            return None

    async def set(
        self,
        ctx: ExecutionContext,
        query: str,
        dataset_ids: list[str],
        top_k: int,
        similarity_threshold: float,
        result: KnowledgeSearchResult,
    ) -> None:
        #//- lưu kết quả tìm kiếm kèm ttl; fail-soft nếu redis lỗi
        if self._redis is None or self._ttl_seconds <= 0 or not dataset_ids:
            return
        key = self.build_key(ctx, query, dataset_ids, top_k, similarity_threshold)
        to_store = result.model_copy(update={"cache_hit": False, "latency_ms": 0.0})
        try:
            await self._redis.set(key, to_store.model_dump_json(), ex=self._ttl_seconds)
        except Exception as exc:
            logger.warning("[rag_cache] lỗi ghi cache key=%s: %s", key, exc)

    async def invalidate_tenant(self, project_code: str, tenant_id: str) -> int:
        #//- xóa toàn bộ rag cache của đúng cặp (project_code, tenant_id) bằng scan_iter
        if self._redis is None:
            return 0
        pattern = f"{self._key_prefix(project_code, tenant_id)}*"
        deleted = 0
        try:
            keys: list[Any] = []
            async for key in self._redis.scan_iter(match=pattern):
                keys.append(key)
            if keys:
                deleted = int(await self._redis.delete(*keys))
        except Exception as exc:
            logger.warning("[rag_cache] lỗi xóa cache pattern=%s: %s", pattern, exc)
        return deleted
