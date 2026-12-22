#//- chốt chặn ssrf dùng chung cho fetch_web_page và analyze_image
import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import httpx

_ALLOWED_SCHEMES = {"http", "https"}
_BLOCKED_HOSTNAMES = {"localhost", "metadata.google.internal"}
_BLOCKED_HOST_SUFFIXES = (
    ".local",
    ".localhost",
    ".internal",
    ".ngrok.io",
    ".ngrok-free.app",
    ".ngrok.app",
    ".trycloudflare.com",
    ".localtunnel.me",
    ".loca.lt",
    ".serveo.net",
)


class SSRFBlockedError(ValueError):
    #//- ngoại lệ báo hiệu url đích vi phạm chính sách chống ssrf
    pass


def _is_ip_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    #//- unwrap ipv4-mapped ipv6 (vd ::ffff:127.0.0.1) để chặn triệt để bypass qua ipv6
    target: ipaddress.IPv4Address | ipaddress.IPv6Address = (
        ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None else ip
    )
    #//- chặn toàn bộ dải ip nội bộ, loopback, link-local, multicast, reserved và unspecified
    return (
        target.is_private
        or target.is_loopback
        or target.is_link_local
        or target.is_multicast
        or target.is_reserved
        or target.is_unspecified
    )


def _check_hostname_rules(hostname: str) -> None:
    #//- kiểm tra tên miền bị cấm hoặc trỏ tới dịch vụ tunnel công cộng
    host = hostname.strip().lower().rstrip(".")
    if not host:
        raise SSRFBlockedError("url thiếu hostname hợp lệ")
    if host in _BLOCKED_HOSTNAMES:
        raise SSRFBlockedError(f"hostname bị chặn vì lý do bảo mật: {host}")
    if any(host.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES):
        raise SSRFBlockedError(f"domain nội bộ hoặc tunnel bị chặn: {host}")


def _resolve_host_ips(hostname: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    #//- phân giải dns sang danh sách ip để chặn cả ip literal lẫn domain trỏ về mạng nội bộ
    try:
        return [ipaddress.ip_address(hostname)]
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"không thể phân giải dns cho host '{hostname}': {exc}") from exc

    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        raw_ip = sockaddr[0]
        try:
            ips.append(ipaddress.ip_address(raw_ip))
        except ValueError:
            continue
    return ips


async def validate_public_url(url: str) -> str:
    #//- xác thực url công khai an toàn (không phải private/loopback/tunnel)
    cleaned = (url or "").strip()
    if not cleaned:
        raise SSRFBlockedError("url không được để trống")

    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise SSRFBlockedError(f"scheme không được phép: {scheme or 'empty'}")
    if parsed.username or parsed.password:
        raise SSRFBlockedError("không cho phép thông tin đăng nhập trong url")

    hostname = parsed.hostname or ""
    _check_hostname_rules(hostname)

    port = parsed.port or (443 if scheme == "https" else 80)
    ips = await asyncio.to_thread(_resolve_host_ips, hostname, port)
    if not ips:
        raise SSRFBlockedError(f"không tìm thấy địa chỉ ip hợp lệ cho host: {hostname}")

    for ip in ips:
        if _is_ip_blocked(ip):
            raise SSRFBlockedError(f"địa chỉ ip bị chặn ({ip}) cho host: {hostname}")

    return cleaned


async def safe_http_get_bytes(
    client: httpx.AsyncClient,
    url: str,
    *,
    max_bytes: int,
    timeout_seconds: float = 20.0,
    max_redirects: int = 5,
    headers: dict[str, str] | None = None,
) -> tuple[bytes, str, str]:
    #//- tải nội dung http có kiểm tra ssrf trên mọi bước redirect và giới hạn kích thước byte
    current_url = url
    for _ in range(max_redirects + 1):
        safe_url = await validate_public_url(current_url)
        async with client.stream(
            "GET",
            safe_url,
            follow_redirects=False,
            timeout=timeout_seconds,
            headers=headers,
        ) as response:
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("location")
                if not location:
                    raise SSRFBlockedError("redirect thiếu header Location")
                current_url = urljoin(safe_url, location)
                continue

            response.raise_for_status()
            content_type = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
            declared_length = response.headers.get("content-length")
            if declared_length and declared_length.isdigit() and int(declared_length) > max_bytes:
                raise ValueError(f"nội dung vượt giới hạn {max_bytes} bytes")

            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"nội dung vượt giới hạn {max_bytes} bytes")
                chunks.append(chunk)
            return b"".join(chunks), content_type, safe_url

    raise SSRFBlockedError("vượt quá số lần redirect cho phép")
