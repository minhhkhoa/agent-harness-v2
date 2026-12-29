#//- client duy nhất kết nối ragflow retrieval api với parallel datasets, rag cache và self-healing (slice 8)
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from typing import Any

import httpx

from app.core.context import ExecutionContext
from app.core.enums import RagSkipReason
from app.core.registry import RedisRegistry
from app.core.schemas import RagDatasetMetadata
from app.knowledge.cache import RagCache
from app.knowledge.contract import KnowledgeChunk, KnowledgeSearchResult

logger = logging.getLogger("agent_server.knowledge.client")


def _is_dataset_not_found(status_code: int, message: str) -> bool:
    #//- nhận diện lỗi dataset id không tồn tại để kích hoạt self-healing 1 lần
    if status_code == 404:
        return True
    lowered = (message or "").lower()
    markers = ("not found", "doesn't exist", "does not exist", "no such dataset", "dataset is not")
    return any(marker in lowered for marker in markers)


def _chunk_dedupe_key(chunk: KnowledgeChunk) -> str:
    if chunk.chunk_id:
        return f"id:{chunk.chunk_id}"
    content_hash = hashlib.sha1(chunk.content.strip().encode("utf-8")).hexdigest()
    return f"content:{content_hash}"


class RagflowKnowledgeClient:
    #//- triển khai protocol KnowledgeClient gọi trực tiếp ragflow rest api v1
    def __init__(
        self,
        *,
        ragflow_api_url: str | None = None,
        ragflow_api_key: str | None = None,
        knowledge_server_url: str | None = None,
        knowledge_api_key: str | None = None,
        registry: RedisRegistry | None = None,
        cache: RagCache | None = None,
        top_k: int = 5,
        similarity_threshold: float = 0.2,
        timeout_seconds: float = 10.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._ragflow_url = (ragflow_api_url or "").strip().rstrip("/")
        self._ragflow_key = (ragflow_api_key or "").strip()
        self._knowledge_url = (knowledge_server_url or "").strip().rstrip("/")
        self._knowledge_key = (knowledge_api_key or "").strip()
        self._registry = registry
        self._cache = cache
        self._default_top_k = max(1, int(top_k))
        self._similarity_threshold = max(0.0, min(1.0, float(similarity_threshold)))
        self._timeout = float(timeout_seconds)
        self._external_http = http_client is not None
        self._http = http_client or httpx.AsyncClient(timeout=self._timeout)

    def _ragflow_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._ragflow_key:
            headers["Authorization"] = f"Bearer {self._ragflow_key}"
        return headers

    def _knowledge_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self._knowledge_key:
            headers["Authorization"] = f"Bearer {self._knowledge_key}"
        return headers

    async def _resolve_datasets(
        self,
        ctx: ExecutionContext,
        requested_ids: list[str] | None,
    ) -> list[RagDatasetMetadata]:
        #//- cô lập dataset theo đúng (project_code, tenant_id); không cho phép truy cập dataset tenant khác
        cleaned_requested = [str(ds_id).strip() for ds_id in (requested_ids or []) if str(ds_id).strip()]
        if self._registry is None:
            return [RagDatasetMetadata(id=ds_id) for ds_id in dict.fromkeys(cleaned_requested)]

        visible = await self._registry.list_rag_datasets(ctx.project_code, ctx.tenant_id)
        if not cleaned_requested:
            return visible

        visible_by_id = {ds.id: ds for ds in visible}
        resolved: list[RagDatasetMetadata] = []
        seen: set[str] = set()
        for ds_id in cleaned_requested:
            if ds_id in visible_by_id and ds_id not in seen:
                resolved.append(visible_by_id[ds_id])
                seen.add(ds_id)
            elif ds_id not in visible_by_id:
                logger.warning(
                    "[knowledge] chặn dataset_id=%s ngoài phạm vi project=%s tenant=%s",
                    ds_id,
                    ctx.project_code,
                    ctx.tenant_id,
                )
        return resolved

    async def _list_remote_datasets(self, name: str | None = None) -> list[dict[str, Any]]:
        #//- tra cứu dataset trên ragflow (ưu tiên lọc theo tên để không bị sót khi hệ thống >100 dataset)
        params: dict[str, Any] = {"page_size": 100}
        if name and name.strip():
            params["name"] = name.strip()
        resp = await self._http.get(
            f"{self._ragflow_url}/api/v1/datasets",
            headers=self._ragflow_headers(),
            params=params,
            timeout=self._timeout,
        )
        if resp.status_code != 200:
            return []
        payload = resp.json()
        data = payload.get("data")
        return data if isinstance(data, list) else []

    async def _retrieve_single_dataset(
        self,
        query: str,
        dataset_id: str,
        dataset_name: str | None,
        top_k: int,
    ) -> tuple[list[KnowledgeChunk], bool]:
        #//- trả về (danh sách chunk, needs_heal) khi dataset không còn tồn tại
        body = {
            "question": query,
            "dataset_ids": [dataset_id],
            "top_k": top_k,
            "similarity_threshold": self._similarity_threshold,
            "page_size": top_k,
        }
        resp = await self._http.post(
            f"{self._ragflow_url}/api/v1/retrieval",
            headers=self._ragflow_headers(),
            json=body,
            timeout=self._timeout,
        )
        if resp.status_code != 200:
            message = resp.text[:300]
            if _is_dataset_not_found(resp.status_code, message):
                return [], True
            raise RuntimeError(f"ragflow retrieval lỗi http {resp.status_code}: {message}")

        payload = resp.json()
        code = payload.get("code", 0)
        if code != 0:
            message = str(payload.get("message") or "")
            if _is_dataset_not_found(resp.status_code, message):
                return [], True
            raise RuntimeError(f"ragflow retrieval trả code={code}: {message}")

        data = payload.get("data") or {}
        raw_chunks = data.get("chunks") if isinstance(data, dict) else []
        if not isinstance(raw_chunks, list):
            return [], False

        chunks: list[KnowledgeChunk] = []
        for item in raw_chunks:
            if not isinstance(item, dict):
                continue
            content = str(item.get("content") or item.get("content_with_weight") or "").strip()
            if not content:
                continue
            raw_score = item.get("similarity", item.get("score", 0.0))
            try:
                score = float(raw_score)
            except (TypeError, ValueError):
                score = 0.0
            if score < self._similarity_threshold:
                continue
            chunks.append(
                KnowledgeChunk(
                    chunk_id=str(item.get("id")) if item.get("id") is not None else None,
                    content=content,
                    score=score,
                    dataset_id=str(item.get("dataset_id") or dataset_id),
                    dataset_name=dataset_name,
                    document_id=str(item.get("document_id")) if item.get("document_id") is not None else None,
                    document_name=item.get("document_keyword") or item.get("document_name"),
                    metadata={
                        k: v
                        for k, v in item.items()
                        if k
                        not in {
                            "id",
                            "content",
                            "content_with_weight",
                            "similarity",
                            "score",
                            "dataset_id",
                            "document_id",
                            "document_keyword",
                            "document_name",
                        }
                    },
                )
            )
        return chunks, False

    async def _heal_and_retry(
        self,
        ctx: ExecutionContext,
        query: str,
        missing_datasets: list[RagDatasetMetadata],
        top_k: int,
    ) -> tuple[list[KnowledgeChunk], dict[str, str], bool]:
        #//- tự động ánh xạ lại dataset id theo tên, retry đúng 1 lần và lưu id mới về redis
        named = [ds for ds in missing_datasets if (ds.name or "").strip()]
        if not named:
            return [], {}, True

        unique_names = list(dict.fromkeys(ds.name.strip() for ds in named))
        lookup_outcomes = await asyncio.gather(
            *[self._list_remote_datasets(name=ds_name) for ds_name in unique_names],
            return_exceptions=True,
        )

        by_name: dict[str, str] = {}
        for ds_name, outcome in zip(unique_names, lookup_outcomes):
            if isinstance(outcome, BaseException):
                logger.warning("[knowledge] self-healing lỗi khi tìm dataset name=%s: %s", ds_name, outcome)
                continue
            for item in outcome:
                name = str(item.get("name") or "").strip()
                ds_id = str(item.get("id") or "").strip()
                if name and ds_id:
                    by_name[name] = ds_id

        healed_map: dict[str, str] = {}
        retry_targets: list[tuple[RagDatasetMetadata, str]] = []
        heal_had_error = len(named) < len(missing_datasets)
        for ds in named:
            new_id = by_name.get(ds.name.strip())
            if new_id and new_id != ds.id:
                healed_map[ds.id] = new_id
                retry_targets.append((ds, new_id))
            else:
                heal_had_error = True

        if not retry_targets:
            return [], {}, True

        retry_results = await asyncio.gather(
            *[
                self._retrieve_single_dataset(query, new_id, ds.name or None, top_k)
                for ds, new_id in retry_targets
            ],
            return_exceptions=True,
        )
        recovered_chunks: list[KnowledgeChunk] = []
        persisted_heals: list[tuple[str, str]] = []
        for (ds, new_id), outcome in zip(retry_targets, retry_results):
            if isinstance(outcome, BaseException):
                heal_had_error = True
                logger.warning(
                    "[knowledge] self-healing retry thất bại old=%s new=%s: %s",
                    ds.id,
                    new_id,
                    outcome,
                )
                continue
            chunks, still_missing = outcome
            if still_missing:
                heal_had_error = True
            else:
                persisted_heals.append((ds.id, new_id))
            recovered_chunks.extend(chunks)

        #//- ghi đè lại dataset id mới vào redis registry để các lượt sau không bị 404 lặp lại
        if persisted_heals and self._registry is not None and hasattr(self._registry, "replace_rag_dataset_id"):
            for old_id, new_id in persisted_heals:
                try:
                    await self._registry.replace_rag_dataset_id(
                        ctx.project_code,
                        ctx.tenant_id,
                        old_id,
                        new_id,
                    )
                except Exception as exc:
                    logger.warning(
                        "[knowledge] lỗi lưu lại healed dataset id old=%s new=%s: %s",
                        old_id,
                        new_id,
                        exc,
                    )
        return recovered_chunks, healed_map, heal_had_error

    async def search(
        self,
        ctx: ExecutionContext,
        query: str,
        dataset_ids: list[str] | None = None,
        top_k: int | None = None,
        *,
        use_cache: bool = True,
    ) -> KnowledgeSearchResult:
        #//- tìm kiếm song song trên các dataset hợp lệ, hỗ trợ cache redis và self-healing
        started = time.perf_counter()
        cleaned_query = (query or "").strip()
        effective_top_k = max(1, int(top_k or self._default_top_k))

        if not cleaned_query:
            return KnowledgeSearchResult(query=query, skipped_reason=RagSkipReason.EMPTY_QUERY)

        if not self._ragflow_url:
            return KnowledgeSearchResult(query=cleaned_query, skipped_reason=RagSkipReason.NOT_CONFIGURED)

        datasets = await self._resolve_datasets(ctx, dataset_ids)
        if not datasets:
            return KnowledgeSearchResult(query=cleaned_query, skipped_reason=RagSkipReason.NO_DATASETS)

        resolved_ids = [ds.id for ds in datasets]
        if use_cache and self._cache is not None:
            cached = await self._cache.get(
                ctx,
                cleaned_query,
                resolved_ids,
                effective_top_k,
                self._similarity_threshold,
            )
            if cached is not None:
                return cached

        outcomes = await asyncio.gather(
            *[
                self._retrieve_single_dataset(
                    cleaned_query,
                    ds.id,
                    ds.name or None,
                    effective_top_k,
                )
                for ds in datasets
            ],
            return_exceptions=True,
        )

        collected: list[KnowledgeChunk] = []
        missing_datasets: list[RagDatasetMetadata] = []
        had_error = False
        for ds, outcome in zip(datasets, outcomes):
            if isinstance(outcome, BaseException):
                had_error = True
                logger.warning(
                    "[knowledge] lỗi truy vấn dataset=%s project=%s tenant=%s: %s",
                    ds.id,
                    ctx.project_code,
                    ctx.tenant_id,
                    outcome,
                )
                continue
            chunks, needs_heal = outcome
            if needs_heal:
                missing_datasets.append(ds)
            else:
                collected.extend(chunks)

        healed_map: dict[str, str] = {}
        if missing_datasets:
            healed_chunks, healed_map, heal_had_error = await self._heal_and_retry(
                ctx,
                cleaned_query,
                missing_datasets,
                effective_top_k,
            )
            had_error = had_error or heal_had_error
            collected.extend(healed_chunks)

        #//- khử trùng theo chunk_id (hoặc hash nội dung) và giữ chunk có điểm cao nhất
        deduped: dict[str, KnowledgeChunk] = {}
        for chunk in collected:
            key = _chunk_dedupe_key(chunk)
            existing = deduped.get(key)
            if existing is None or chunk.score > existing.score:
                deduped[key] = chunk

        ranked = sorted(deduped.values(), key=lambda c: c.score, reverse=True)[:effective_top_k]
        effective_ids = [healed_map.get(ds_id, ds_id) for ds_id in resolved_ids]
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)

        result = KnowledgeSearchResult(
            query=cleaned_query,
            chunks=ranked,
            dataset_ids=effective_ids,
            cache_hit=False,
            healed_dataset_ids=healed_map,
            latency_ms=elapsed_ms,
        )
        #//- không ghi cache khi có lỗi tạm thời hoặc còn dataset chưa heal được để tránh cache poisoning
        if use_cache and self._cache is not None and not had_error:
            await self._cache.set(
                ctx,
                cleaned_query,
                resolved_ids,
                effective_top_k,
                self._similarity_threshold,
                result,
            )
        return result

    async def health(self) -> bool:
        #//- kiểm tra kết nối tới ragflow hoặc knowledge-server tùy biến cấu hình
        try:
            if self._ragflow_url:
                resp = await self._http.get(
                    f"{self._ragflow_url}/api/v1/datasets",
                    headers=self._ragflow_headers(),
                    params={"page_size": 1},
                    timeout=min(self._timeout, 5.0),
                )
                return resp.status_code == 200
            if self._knowledge_url:
                resp = await self._http.get(
                    f"{self._knowledge_url}/health",
                    headers=self._knowledge_headers(),
                    timeout=min(self._timeout, 5.0),
                )
                return resp.status_code == 200
            return False
        except Exception as exc:
            logger.warning("[knowledge] health check thất bại: %s", exc)
            return False

    async def close(self) -> None:
        #//- chỉ đóng connection pool nếu client tự khởi tạo bên trong
        if not self._external_http:
            await self._http.aclose()
