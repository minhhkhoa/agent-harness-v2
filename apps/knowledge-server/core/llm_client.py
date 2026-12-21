#//- module gọi llm dùng chung cho knowledge-server: dynamic theo llm_provider (fansipan gemma4 <-> deepseek) và theo dõi token in/out
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx
import redis
from loguru import logger

from core.config import settings

_PLACEHOLDER_KEYS = {
    "",
    "your_deepseek_api_key_here",
    "your_fansipan_api_key_here",
    "your_openai_api_key_here",
    "dummy",
    "none",
}


def is_valid_api_key(key: Optional[str]) -> bool:
    #//- kiểm tra api key hợp lệ không phải chuỗi giữ chỗ
    if not key:
        return False
    clean = str(key).strip().lower()
    if clean in _PLACEHOLDER_KEYS or len(clean) <= 8:
        return False
    if clean.startswith("your_") or clean.endswith("_here") or "placeholder" in clean or "dummy" in clean:
        return False
    return True


def get_llm_candidates() -> List[Dict[str, Any]]:
    #//- xây dựng danh sách provider/model theo thứ tự ưu tiên động từ settings.LLM_PROVIDER
    primary_provider = (getattr(settings, "LLM_PROVIDER", "fansipan") or "fansipan").strip().lower()
    order = (
        ["fansipan", "deepseek"]
        if primary_provider in ("fansipan", "fansipanllm")
        else ["deepseek", "fansipan"]
    )

    candidates: List[Dict[str, Any]] = []
    for idx, prov in enumerate(order):
        if prov == "fansipan":
            api_key = getattr(settings, "FANSIPAN_API_KEY", "")
            if is_valid_api_key(api_key):
                model = getattr(settings, "FANSIPAN_MODEL", "") or "gemma4"
                base_url = (
                    getattr(settings, "FANSIPAN_BASE_URL", "")
                    or "https://openai.fansipan.technology/v1"
                ).rstrip("/")
                candidates.append(
                    {
                        "provider": "fansipan",
                        "name": f"fansipan:{model}",
                        "model": model,
                        "base_url": base_url,
                        "api_key": api_key,
                        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
                        "is_backup": len(candidates) > 0,
                    }
                )
        elif prov == "deepseek":
            api_key = getattr(settings, "DEEPSEEK_API_KEY", "")
            if is_valid_api_key(api_key):
                model = getattr(settings, "DEEPSEEK_MODEL", "") or "deepseek-flash"
                base_url = (
                    getattr(settings, "DEEPSEEK_BASE_URL", "")
                    or "https://api.deepseek.com"
                ).rstrip("/")
                candidates.append(
                    {
                        "provider": "deepseek",
                        "name": f"deepseek:{model}",
                        "model": model,
                        "base_url": base_url,
                        "api_key": api_key,
                        "extra_body": None,
                        "is_backup": len(candidates) > 0,
                    }
                )
    return candidates


def has_valid_llm_config() -> bool:
    #//- kiểm tra có ít nhất một llm provider khả dụng
    return len(get_llm_candidates()) > 0


def _extract_usage(resp_json: Dict[str, Any]) -> Optional[Dict[str, int]]:
    #//- trích xuất chuẩn hóa prompt_tokens, completion_tokens, total_tokens, cached_tokens từ openai response
    raw = resp_json.get("usage") if isinstance(resp_json, dict) else None
    if not isinstance(raw, dict):
        return None
    in_tok = int(raw.get("prompt_tokens") or raw.get("input_tokens") or 0)
    out_tok = int(raw.get("completion_tokens") or raw.get("output_tokens") or 0)
    tot_tok = int(raw.get("total_tokens") or (in_tok + out_tok))
    details = raw.get("prompt_tokens_details") or raw.get("input_token_details") or {}
    cached_tok = int(details.get("cached_tokens") or details.get("cache_read") or 0) if isinstance(details, dict) else 0
    return {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": tot_tok,
        "cached_tokens": max(0, min(cached_tok, in_tok)),
    }


def _record_knowledge_usage_to_redis(
    model_name: str,
    usage: Dict[str, int],
    project_code: str = "default",
    tenant_id: str = "default",
) -> None:
    #//- cộng dồn token in/out của knowledge-server vào redis theo ngày (an toàn nếu redis chưa bật)
    try:
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        prj = (project_code or "default").strip().lower() or "default"
        ten = (tenant_id or "default").strip().lower() or "default"
        key = f"agent_brain:usage:knowledge:{prj}:{ten}:daily:{date_str}"

        r = redis.from_url(settings.REDIS_URL, decode_responses=False)
        pipe = r.pipeline()
        pipe.hincrby(key, "input_tokens", usage["input_tokens"])
        pipe.hincrby(key, "output_tokens", usage["output_tokens"])
        pipe.hincrby(key, "total_tokens", usage["total_tokens"])
        pipe.hincrby(key, "cached_tokens", usage["cached_tokens"])
        pipe.hincrby(key, "llm_calls_count", 1)
        pipe.hincrby(key, f"model:{model_name}:input_tokens", usage["input_tokens"])
        pipe.hincrby(key, f"model:{model_name}:output_tokens", usage["output_tokens"])
        pipe.hincrby(key, f"model:{model_name}:total_tokens", usage["total_tokens"])
        pipe.hincrby(key, f"model:{model_name}:calls", 1)
        pipe.expire(key, 86400 * 90)
        pipe.execute()
    except Exception:
        pass


async def call_chat_completion(
    messages: List[Dict[str, Any]],
    temperature: float = 0.1,
    max_tokens: Optional[int] = None,
    timeout: float = 45.0,
    caller: str = "knowledge_llm",
    client: Optional[httpx.AsyncClient] = None,
    project_code: str = "default",
    tenant_id: str = "default",
) -> Dict[str, Any]:
    #//- gọi chat completions theo llm_provider động có fallback tự động và ghi nhận token in/out
    candidates = get_llm_candidates()
    if not candidates:
        raise ValueError("Chưa cấu hình API Key hợp lệ cho Fansipan hoặc DeepSeek.")

    last_error: Optional[Exception] = None
    own_client = client is None
    active_client = client or httpx.AsyncClient(timeout=timeout)
    try:
        for idx, cand in enumerate(candidates):
            url = f"{cand['base_url']}/chat/completions"
            headers = {"Authorization": f"Bearer {cand['api_key']}"}
            payload: Dict[str, Any] = {
                "model": cand["model"],
                "messages": messages,
                "temperature": temperature,
            }
            if max_tokens is not None:
                payload["max_tokens"] = max_tokens
            if cand.get("extra_body"):
                payload.update(cand["extra_body"])

            t0 = time.monotonic()
            try:
                res = await active_client.post(url, headers=headers, json=payload, timeout=timeout)
                res.raise_for_status()
                res_json = res.json()
                dur_ms = int((time.monotonic() - t0) * 1000)

                content = (
                    res_json.get("choices", [{}])[0]
                    .get("message", {})
                    .get("content", "")
                    or ""
                ).strip()
                usage = _extract_usage(res_json)
                if usage:
                    logger.info(
                        f"🔢 [KNOWLEDGE_LLM] caller={caller} model={cand['name']} "
                        f"in={usage['input_tokens']} out={usage['output_tokens']} "
                        f"cached={usage['cached_tokens']} total={usage['total_tokens']} duration={dur_ms}ms"
                    )
                    _record_knowledge_usage_to_redis(
                        cand["name"],
                        usage,
                        project_code=project_code,
                        tenant_id=tenant_id,
                    )
                else:
                    logger.warning(
                        f"[KNOWLEDGE_LLM] caller={caller} model={cand['name']} không trả về usage (duration={dur_ms}ms)."
                    )

                return {
                    "content": content,
                    "model": cand["name"],
                    "is_fallback": cand["is_backup"],
                    "usage": usage,
                }
            except Exception as exc:
                last_error = exc
                if idx + 1 < len(candidates):
                    logger.warning(
                        f"[KNOWLEDGE_LLM] Model '{cand['name']}' lỗi ({exc}), chuyển sang fallback '{candidates[idx + 1]['name']}'..."
                    )
                else:
                    logger.error(f"[KNOWLEDGE_LLM] Model '{cand['name']}' thất bại: {exc}")

        raise RuntimeError(f"Toàn bộ LLM candidates đều thất bại. Lỗi cuối: {last_error}")
    finally:
        if own_client:
            await active_client.aclose()
