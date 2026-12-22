#//- phân loại nguyên nhân lỗi http 403 thành thiếu quyền hoặc vi phạm chính sách nghiệp vụ
from typing import Any, Literal

ForbiddenIntent = Literal["forbidden_permission", "forbidden_policy"]

_POLICY_KEYWORDS = (
    "policy",
    "quota",
    "limit exceeded",
    "rate limit",
    "blocked",
    "suspended",
    "expired",
    "maintenance",
    "business rule",
    "time window",
    "outside hours",
    "chính sách",
    "hạn mức",
    "quá hạn",
    "bị khóa",
    "tạm khóa",
    "không trong khung giờ",
    "vi phạm quy tắc",
)

_PERMISSION_KEYWORDS = (
    "permission",
    "unauthorized",
    "forbidden",
    "access denied",
    "not allowed",
    "role",
    "scope",
    "tenant",
    "privilege",
    "rbac",
    "không có quyền",
    "thiếu quyền",
    "chưa được cấp quyền",
    "truy cập trái phép",
)


def _extract_error_text(response_text: str, response_json: Any) -> str:
    #//- gom thông điệp lỗi từ cả json lẫn body text để phân loại chính xác hơn
    parts: list[str] = []
    if isinstance(response_json, dict):
        for key in ("code", "error_code", "reason", "error", "message", "detail"):
            val = response_json.get(key)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip())
            elif isinstance(val, dict):
                parts.append(_extract_error_text("", val))
    if response_text:
        parts.append(response_text[:500])
    return " ".join(parts).lower()


def _classify_forbidden_intent(response_text: str, response_json: Any = None) -> ForbiddenIntent:
    #//- ưu tiên nhận diện lỗi chính sách nghiệp vụ rõ ràng; mặc định fallback thiếu quyền (default-deny)
    combined = _extract_error_text(response_text, response_json)
    if not combined:
        return "forbidden_permission"

    policy_hits = sum(1 for kw in _POLICY_KEYWORDS if kw in combined)
    permission_hits = sum(1 for kw in _PERMISSION_KEYWORDS if kw in combined)

    if policy_hits > 0 and policy_hits >= permission_hits:
        return "forbidden_policy"
    return "forbidden_permission"
