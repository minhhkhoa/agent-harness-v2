#//- pipeline xử lý ảnh an toàn (chống ssrf, validate mime, nén ảnh sang data uri, tách khỏi lịch sử text)
import asyncio
import base64
import io
import re
from typing import Any

import httpx
from PIL import Image, UnidentifiedImageError

from app.core.config import get_settings
from app.tools.builtin.ssrf_guard import safe_http_get_bytes, validate_public_url

_MAX_IMAGE_BYTES = 8 * 1024 * 1024
_ALLOWED_IMAGE_FORMATS: dict[str, str] = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
    "GIF": "image/gif",
}
_DATA_URI_RE = re.compile(r"^data:(image/[a-zA-Z0-9.+-]+);base64,(.+)$", re.DOTALL)


def _decode_data_uri(data_uri: str, max_bytes: int) -> tuple[bytes, str]:
    #//- giải mã data uri base64 có kiểm tra định dạng và giới hạn dung lượng
    match = _DATA_URI_RE.match(data_uri.strip())
    if not match:
        raise ValueError("data URI ảnh không hợp lệ")
    mime_type = match.group(1).lower()
    raw_b64 = re.sub(r"\s+", "", match.group(2))
    try:
        raw_bytes = base64.b64decode(raw_b64, validate=True)
    except Exception as exc:
        raise ValueError(f"base64 ảnh không hợp lệ: {exc}") from exc
    if len(raw_bytes) > max_bytes:
        raise ValueError(f"ảnh vượt giới hạn {max_bytes} bytes")
    return raw_bytes, mime_type


def _compress_image_sync(
    raw_bytes: bytes,
    *,
    max_dim: int,
    quality: int,
) -> tuple[bytes, str, int, int, int, int]:
    #//- xác thực mime thật bằng pillow, resize cạnh dài và nén ảnh để tiết kiệm token vision
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            if fmt not in _ALLOWED_IMAGE_FORMATS:
                raise ValueError(f"định dạng ảnh không được hỗ trợ: {fmt or 'unknown'}")

            orig_w, orig_h = img.size
            if orig_w <= 0 or orig_h <= 0:
                raise ValueError("kích thước ảnh không hợp lệ")

            #//- giữ kênh alpha cho png và webp để không làm hỏng ảnh trong suốt
            working = img.copy()
            if max(orig_w, orig_h) > max_dim:
                working.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)

            new_w, new_h = working.size
            output_buf = io.BytesIO()
            if fmt == "PNG" and working.mode in {"RGBA", "LA", "P"}:
                working.save(output_buf, format="PNG", optimize=True)
                output_mime = "image/png"
            elif fmt == "WEBP" and working.mode in {"RGBA", "LA", "P"}:
                working.save(output_buf, format="WEBP", quality=quality, method=4)
                output_mime = "image/webp"
            else:
                if working.mode != "RGB":
                    working = working.convert("RGB")
                working.save(output_buf, format="JPEG", quality=quality, optimize=True)
                output_mime = "image/jpeg"

            return output_buf.getvalue(), output_mime, orig_w, orig_h, new_w, new_h
    except Image.DecompressionBombError as exc:
        raise ValueError(f"ảnh vượt giới hạn điểm ảnh an toàn: {exc}") from exc
    except UnidentifiedImageError as exc:
        raise ValueError("dữ liệu không phải là ảnh hợp lệ") from exc


def format_safe_image_history_text(
    *,
    mime_type: str | None = None,
    width: int | None = None,
    height: int | None = None,
    note: str = "",
) -> str:
    #//- tạo placeholder text ngắn gọn lưu vào lịch sử hội thoại để không nhét chuỗi base64 dài
    mime_label = mime_type or "remote"
    size_label = f"{width}x{height}" if width is not None and height is not None else "unknown"
    suffix = f", note={note.strip()}" if note and note.strip() else ""
    return f"[image: {mime_label}, {size_label}{suffix}]"


async def resolve_image_to_data_uri(
    image_source: str,
    *,
    http_client: httpx.AsyncClient | None = None,
    max_bytes: int = _MAX_IMAGE_BYTES,
    max_dim: int | None = None,
    quality: int | None = None,
    timeout_seconds: float = 20.0,
) -> dict[str, Any]:
    #//- tải ảnh an toàn (qua ssrf_guard nếu là url), validate mime thật, nén và trả data uri
    settings = get_settings()
    target_max_dim = max_dim if max_dim is not None else settings.vision_image_max_dim
    target_quality = quality if quality is not None else settings.vision_image_quality

    source = (image_source or "").strip()
    if not source:
        raise ValueError("thiếu đường dẫn hoặc dữ liệu ảnh")

    if source.lower().startswith("data:"):
        raw_bytes, _declared_mime = _decode_data_uri(source, max_bytes=max_bytes)
        source_type = "data_uri"
        resolved_url: str | None = None
    else:
        #//- khi tắt vision_force_base64 thì vẫn chặn ssrf nhưng giữ nguyên url công khai, không tải/encode
        if not settings.vision_force_base64:
            safe_url = await validate_public_url(source)
            return {
                "source_type": "url",
                "source_url": safe_url,
                "mime_type": None,
                "original_width": None,
                "original_height": None,
                "width": None,
                "height": None,
                "byte_size": None,
                "data_uri": safe_url,
                "history_placeholder": format_safe_image_history_text(),
            }

        if http_client is not None:
            raw_bytes, header_mime, resolved_url = await safe_http_get_bytes(
                http_client,
                source,
                max_bytes=max_bytes,
                timeout_seconds=timeout_seconds,
                headers={"User-Agent": "agent-harness-v2/0.1 (+vision-fetch)"},
            )
        else:
            async with httpx.AsyncClient(timeout=timeout_seconds) as temp_client:
                raw_bytes, header_mime, resolved_url = await safe_http_get_bytes(
                    temp_client,
                    source,
                    max_bytes=max_bytes,
                    timeout_seconds=timeout_seconds,
                    headers={"User-Agent": "agent-harness-v2/0.1 (+vision-fetch)"},
                )
        if header_mime and not header_mime.startswith("image/") and header_mime != "application/octet-stream":
            raise ValueError(f"content-type không phải ảnh: {header_mime}")
        source_type = "url"

    compressed_bytes, output_mime, orig_w, orig_h, new_w, new_h = await asyncio.to_thread(
        _compress_image_sync,
        raw_bytes,
        max_dim=target_max_dim,
        quality=target_quality,
    )
    encoded = base64.b64encode(compressed_bytes).decode("ascii")
    data_uri = f"data:{output_mime};base64,{encoded}"

    return {
        "source_type": source_type,
        "source_url": resolved_url,
        "mime_type": output_mime,
        "original_width": orig_w,
        "original_height": orig_h,
        "width": new_w,
        "height": new_h,
        "byte_size": len(compressed_bytes),
        "data_uri": data_uri,
        "history_placeholder": format_safe_image_history_text(
            mime_type=output_mime,
            width=new_w,
            height=new_h,
        ),
    }


async def analyze_image(
    image_url: str,
    prompt: str = "Mô tả ngắn gọn nội dung chính của ảnh này.",
    *,
    http_client: httpx.AsyncClient | None = None,
    timeout_seconds: float = 20.0,
) -> dict[str, Any]:
    #//- tiền xử lý ảnh an toàn sang data uri kèm placeholder tách khỏi lịch sử text
    prepared = await resolve_image_to_data_uri(
        image_url,
        http_client=http_client,
        timeout_seconds=timeout_seconds,
    )
    history_text = format_safe_image_history_text(
        mime_type=prepared["mime_type"],
        width=prepared["width"],
        height=prepared["height"],
        note=prompt[:80],
    )
    return {
        **prepared,
        "prompt": prompt,
        "history_placeholder": history_text,
    }
