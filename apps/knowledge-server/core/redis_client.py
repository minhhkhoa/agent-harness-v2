import json
import redis
from redis.asyncio import Redis as AsyncRedis
from typing import Optional, List, Union
from loguru import logger
from core.config import settings

REDIS_RAG_DATASET_PREFIX = "agent_brain:rag:dataset:"


def _parse_dataset_ids_from_val(val: Union[str, bytes]) -> List[str]:
    #//- phân tích chuỗi redis thành danh sách dataset_id hỗ trợ cả json array và chuỗi đơn
    if not val:
        return []
    s = val.decode("utf-8") if isinstance(val, bytes) else str(val).strip()
    if not s:
        return []
    try:
        parsed = json.loads(s)
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
        if isinstance(parsed, str) and parsed.strip():
            return [parsed.strip()]
    except Exception:
        pass
    if "," in s:
        return [x.strip() for x in s.split(",") if x.strip()]
    return [s]


def sync_dataset_to_redis(project_code: str, tenant_id: str, dataset_id: str) -> bool:
    #//- đồng bộ ánh xạ danh sách dataset_ids vào redis cache hỗ trợ đa kho
    norm_tenant = (tenant_id or "default").strip()
    did = (dataset_id or "").strip()
    if not did:
        return False
    try:
        r = redis.Redis.from_url(settings.REDIS_URL)
        key = f"{REDIS_RAG_DATASET_PREFIX}{project_code}:{norm_tenant}"
        curr = r.get(key)
        ids = _parse_dataset_ids_from_val(curr)
        if did not in ids:
            ids.append(did)
        r.set(key, json.dumps(ids))
        return True
    except Exception as e:
        logger.error(f"[REDIS_SYNC] Lỗi đồng bộ dataset sang redis: {e}")
        return False


async def async_sync_dataset_to_redis(project_code: str, tenant_id: str, dataset_id: str) -> bool:
    #//- đồng bộ ánh xạ danh sách dataset_ids sang redis cache bất đồng bộ
    norm_tenant = (tenant_id or "default").strip()
    did = (dataset_id or "").strip()
    if not did:
        return False
    try:
        r = AsyncRedis.from_url(settings.REDIS_URL)
        key = f"{REDIS_RAG_DATASET_PREFIX}{project_code}:{norm_tenant}"
        curr = await r.get(key)
        ids = _parse_dataset_ids_from_val(curr)
        if did not in ids:
            ids.append(did)
        await r.set(key, json.dumps(ids))
        await r.aclose()
        return True
    except Exception as e:
        logger.error(f"[REDIS_SYNC] Lỗi bất đồng bộ khi đồng bộ dataset sang redis: {e}")
        return False


def remove_dataset_from_redis(project_code: str, tenant_id: str, dataset_id: str) -> bool:
    #//- gỡ bỏ dataset_id khỏi redis cache khi kho tri thức bị xóa
    norm_tenant = (tenant_id or "default").strip()
    did = (dataset_id or "").strip()
    try:
        r = redis.Redis.from_url(settings.REDIS_URL)
        key = f"{REDIS_RAG_DATASET_PREFIX}{project_code}:{norm_tenant}"
        curr = r.get(key)
        if not curr:
            return True
        ids = _parse_dataset_ids_from_val(curr)
        if did in ids:
            ids = [x for x in ids if x != did]
            if ids:
                r.set(key, json.dumps(ids))
            else:
                r.delete(key)
        return True
    except Exception as e:
        logger.error(f"[REDIS_SYNC] Lỗi gỡ bỏ dataset khỏi redis: {e}")
        return False


def get_dataset_from_redis(project_code: str, tenant_id: str = "default") -> Optional[str]:
    #//- đọc dataset id đầu tiên từ redis cache
    ids = get_dataset_ids_for_project(project_code, tenant_id)
    return ids[0] if ids else None


def get_dataset_ids_for_project(project_code: str, tenant_id: str = "default") -> list:
    #//- lấy danh sách dataset_ids theo phân cấp chi nhánh (branch + default) hoặc trụ sở (chỉ default)
    norm_tenant = (tenant_id or "default").strip()
    dataset_ids = []
    try:
        r = redis.Redis.from_url(settings.REDIS_URL)
        if norm_tenant and norm_tenant != "default":
            branch_key = f"{REDIS_RAG_DATASET_PREFIX}{project_code}:{norm_tenant}"
            b_val = r.get(branch_key)
            if b_val:
                for did in _parse_dataset_ids_from_val(b_val):
                    if did not in dataset_ids:
                        dataset_ids.append(did)

        default_key = f"{REDIS_RAG_DATASET_PREFIX}{project_code}:default"
        d_val = r.get(default_key)
        if d_val:
            for did in _parse_dataset_ids_from_val(d_val):
                if did not in dataset_ids:
                    dataset_ids.append(did)
    except Exception as e:
        logger.error(f"[REDIS_SYNC] Lỗi đọc danh sách dataset ids từ redis: {e}")
    return dataset_ids

