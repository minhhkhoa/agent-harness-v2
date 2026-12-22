# Hướng Dẫn Xác Thực HTTP Tool Mode `PROXY` (Slice 4.5)

Khi `agent-server` gọi API của service khách ở chế độ `PROXY`, ngoài 4 header truy vết (`X-Tenant-Id`, `X-Staff-Id`, `x-session-id`, `x-tool-call-id`), nếu `project_code` có cấu hình `signing_secret` thì request sẽ tự động đính kèm:

- `X-Timestamp`: unix timestamp (giây) tại thời điểm ký.
- `X-Signature`: chữ ký `HMAC-SHA256` (hex lowercase).
- `Authorization: Bearer <token>` *(tùy chọn)*: pass-through token người dùng chỉ sống trong RAM của lượt chạy hiện tại.

## 1. Cấu hình phía `agent-server` (`.env`)

Mỗi `project_code` dùng **1 khóa bí mật riêng**, **không lưu raw secret trong Redis**:

```env
# Cách 1: gom chung dạng JSON
PROXY_SIGNING_SECRETS={"crm":"secret_crm_rat_manh","erp":"secret_erp_rat_manh"}

# Cách 2 (fallback): tách theo từng dự án
PROXY_SIGNING_SECRET_CRM=secret_crm_rat_manh

# Bật true nếu muốn fail-fast khi dự án thiếu secret
PROXY_REQUIRE_SIGNATURE=true
PROXY_SIGNATURE_TTL_SECONDS=300
```

## 2. Công thức ký chuẩn

```text
canonical = "{X-Timestamp}\n{METHOD_UPPER}\n{path}\n{X-Tenant-Id}\n".encode("utf-8") + raw_body_bytes
X-Signature = HMAC-SHA256(signing_secret.encode("utf-8"), canonical).hexdigest()
```

- `path`: phần đường dẫn của URL (vd `/api/orders`), **không** gồm scheme, host hay query string.
- `raw_body_bytes`: với `GET` / `DELETE` / `HEAD` là `b""`; với `POST` / `PUT` / `PATCH` là đúng bytes body nhận được.

## 3. Snippet Verify mẫu phía Service Khách (FastAPI)

```python
import hashlib
import hmac
import time
from fastapi import Header, HTTPException, Request

SIGNING_SECRET = "secret_crm_rat_manh"
MAX_SKEW_SECONDS = 300


async def verify_agent_proxy_request(
    request: Request,
    x_timestamp: str = Header(..., alias="X-Timestamp"),
    x_signature: str = Header(..., alias="X-Signature"),
    x_tenant_id: str = Header(..., alias="X-Tenant-Id"),
) -> None:
    try:
        ts_value = int(x_timestamp.strip())
    except ValueError:
        raise HTTPException(status_code=401, detail="invalid timestamp")

    if abs(int(time.time()) - ts_value) > MAX_SKEW_SECONDS:
        raise HTTPException(status_code=401, detail="expired signature")

    raw_body = await request.body()
    canonical = (
        f"{x_timestamp.strip()}\n{request.method.upper()}\n{request.url.path or '/'}\n{x_tenant_id.strip()}\n"
    ).encode("utf-8") + raw_body

    expected = hmac.new(SIGNING_SECRET.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(x_signature.strip().lower(), expected):
        raise HTTPException(status_code=401, detail="invalid signature")
```

## 4. Lưu ý bảo mật

- Luôn so sánh chữ ký bằng `hmac.compare_digest` (chống timing attack).
- Đọc body dạng `raw bytes` trước khi parse JSON để tránh sai lệch khoảng trắng hoặc thứ tự key.
- Pass-through token (`Authorization: Bearer <token>`) chỉ được gắn cho request `PROXY`, tuyệt đối không gắn sang `DIRECT` và không lưu vào log hay Redis.
