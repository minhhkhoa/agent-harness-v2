#//- đồng bộ metadata rag_datasets và xóa rag cache trên redis theo đúng schema duy nhất của agent-server
import json
import redis
from redis.asyncio import Redis as AsyncRedis
from typing import Optional, List
from loguru import logger
from core.config import settings

REDIS_KEY_PREFIX = "agent_brain"


def _norm_project(project_code: str) -> str:
    return (project_code or "").strip()


def _norm_tenant(tenant_id: Optional[str]) -> str:
    cleaned = (tenant_id or "").strip()
    return cleaned or "default"


def _rag_datasets_hash_key(project_code: str, tenant_id: str) -> str:
    #//- khớp 1-1 với RedisRegistry._rag_key trong agent-server
    return f"{REDIS_KEY_PREFIX}:{_norm_project(project_code)}:rag_datasets:{_norm_tenant(tenant_id)}"


def _tenants_set_key(project_code: str) -> str:
    #//- khớp 1-1 với RedisRegistry._tenants_key trong agent-server
    return f"{REDIS_KEY_PREFIX}:{_norm_project(project_code)}:tenants"


def _rag_cache_pattern(project_code: str, tenant_id: str) -> str:
    #//- khớp 1-1 với RagCache._key_prefix trong agent-server
    return f"{REDIS_KEY_PREFIX}:{_norm_project(project_code)}:{_norm_tenant(tenant_id)}:rag_cache:*"


def _build_dataset_payload(
    dataset_id: str,
    tenant_id: str,
    name: str = "",
    description: str = "",
) -> str:
    #//- chuẩn hóa json khớp RagDatasetMetadata của agent-server
    return json.dumps(
        {
            "id": dataset_id,
            "name": (name or "").strip(),
            "description": (description or "").strip(),
            "tenant_id": _norm_tenant(tenant_id),
        },
        ensure_ascii=False,
    )


def invalidate_rag_cache_for_tenant(project_code: str, tenant_id: str) -> int:
    #//- xóa cache kết quả rag của đúng cặp (project_code, tenant_id) khi tri thức thay đổi
    norm_project = _norm_project(project_code)
    norm_tenant = _norm_tenant(tenant_id)
    if not norm_project:
        return 0
    try:
        r = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
        try:
            keys = list(r.scan_iter(match=_rag_cache_pattern(norm_project, norm_tenant)))
            if not keys:
                return 0
            return int(r.delete(*keys))
        finally:
            r.close()
    except Exception as e:
        logger.warning(f"[REDIS_SYNC] Lỗi xóa rag cache cho {norm_project}/{norm_tenant}: {e}")
        return 0


def sync_dataset_to_redis(
    project_code: str,
    tenant_id: str,
    dataset_id: str,
    name: str = "",
    description: str = "",
) -> bool:
    #//- đồng bộ dataset vào đúng hash agent_brain:{project}:rag_datasets:{tenant} dùng chung với agent-server
    norm_project = _norm_project(project_code)
    norm_tenant = _norm_tenant(tenant_id)
    did = (dataset_id or "").strip()
    if not norm_project or not did:
        return False
    try:
        r = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
        try:
            key = _rag_datasets_hash_key(norm_project, norm_tenant)
            r.hset(key, did, _build_dataset_payload(did, norm_tenant, name=name, description=description))
            r.sadd(_tenants_set_key(norm_project), norm_tenant)
        finally:
            r.close()
        invalidate_rag_cache_for_tenant(norm_project, norm_tenant)
        return True
    except Exception as e:
        logger.error(f"[REDIS_SYNC] Lỗi đồng bộ dataset sang redis: {e}")
        return False


async def async_sync_dataset_to_redis(
    project_code: str,
    tenant_id: str,
    dataset_id: str,
    name: str = "",
    description: str = "",
) -> bool:
    #//- đồng bộ bất đồng bộ dataset vào đúng hash dùng chung với agent-server
    norm_project = _norm_project(project_code)
    norm_tenant = _norm_tenant(tenant_id)
    did = (dataset_id or "").strip()
    if not norm_project or not did:
        return False
    try:
        r = AsyncRedis.from_url(settings.REDIS_URL, decode_responses=True)
        try:
            key = _rag_datasets_hash_key(norm_project, norm_tenant)
            await r.hset(key, did, _build_dataset_payload(did, norm_tenant, name=name, description=description))
            await r.sadd(_tenants_set_key(norm_project), norm_tenant)
            cache_keys = [k async for k in r.scan_iter(match=_rag_cache_pattern(norm_project, norm_tenant))]
            if cache_keys:
                await r.delete(*cache_keys)
        finally:
            await r.aclose()
        return True
    except Exception as e:
        logger.error(f"[REDIS_SYNC] Lỗi bất đồng bộ khi đồng bộ dataset sang redis: {e}")
        return False


def remove_dataset_from_redis(project_code: str, tenant_id: str, dataset_id: str) -> bool:
    #//- gỡ bỏ dataset_id khỏi hash redis và xóa rag cache của tenant
    norm_project = _norm_project(project_code)
    norm_tenant = _norm_tenant(tenant_id)
    did = (dataset_id or "").strip()
    if not norm_project or not did:
        return False
    try:
        r = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
        try:
            key = _rag_datasets_hash_key(norm_project, norm_tenant)
            r.hdel(key, did)
        finally:
            r.close()
        invalidate_rag_cache_for_tenant(norm_project, norm_tenant)
        return True
    except Exception as e:
        logger.error(f"[REDIS_SYNC] Lỗi gỡ bỏ dataset khỏi redis: {e}")
        return False


def get_dataset_from_redis(project_code: str, tenant_id: str = "default") -> Optional[str]:
    #//- đọc dataset id đầu tiên từ redis hash
    ids = get_dataset_ids_for_project(project_code, tenant_id)
    return ids[0] if ids else None


def get_dataset_ids_for_project(project_code: str, tenant_id: str = "default") -> List[str]:
    #//- lấy danh sách dataset_ids theo phân cấp tenant (chi nhánh + default) hoặc trụ sở (chỉ default)
    norm_project = _norm_project(project_code)
    norm_tenant = _norm_tenant(tenant_id)
    if not norm_project:
        return []
    dataset_ids: List[str] = []
    try:
        r = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
        try:
            tenants = [norm_tenant, "default"] if norm_tenant != "default" else ["default"]
            for tid in tenants:
                for did in sorted(r.hkeys(_rag_datasets_hash_key(norm_project, tid))):
                    if did and did not in dataset_ids:
                        dataset_ids.append(did)
        finally:
            r.close()
    except Exception as e:
        logger.error(f"[REDIS_SYNC] Lỗi đọc danh sách dataset ids từ redis: {e}")
    return dataset_ids
