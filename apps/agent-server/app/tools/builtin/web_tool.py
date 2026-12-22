#//- công cụ tìm kiếm web (tavily + duckduckgo fallback) và đọc nội dung trang web an toàn
import asyncio
import html
import re
from html.parser import HTMLParser
from typing import Any

import httpx

from app.core.config import get_settings
from app.tools.builtin.ssrf_guard import safe_http_get_bytes

_TAVILY_SEARCH_URL = "https://api.tavily.com/search"
_DEFAULT_MAX_PAGE_BYTES = 2 * 1024 * 1024
_DEFAULT_MAX_PAGE_CHARS = 12_000
_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_NEWLINES_RE = re.compile(r"\n{3,}")


class _ReadableTextExtractor(HTMLParser):
    #//- tách văn bản hiển thị khỏi html và bỏ qua các thẻ script/style/svg
    _SKIP_TAGS = {"script", "style", "noscript", "svg", "head"}
    _BLOCK_TAGS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower == "title":
            self._in_title = True
        if lower in self._SKIP_TAGS:
            self._skip_depth += 1
        elif lower in self._BLOCK_TAGS and self._skip_depth == 0:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower == "title":
            self._in_title = False
        if lower in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif lower in self._BLOCK_TAGS and self._skip_depth == 0:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        if self._skip_depth == 0:
            self.text_parts.append(data)

    def get_result(self) -> tuple[str, str]:
        #//- chuẩn hóa khoảng trắng dư thừa trong tiêu đề và nội dung trang
        title = _WHITESPACE_RE.sub(" ", html.unescape(" ".join(self.title_parts))).strip()
        raw_text = "".join(self.text_parts)
        lines = [_WHITESPACE_RE.sub(" ", line).strip() for line in raw_text.splitlines()]
        cleaned = "\n".join(line for line in lines if line)
        cleaned = _NEWLINES_RE.sub("\n\n", cleaned).strip()
        return title, cleaned


def _search_duckduckgo_sync(query: str, max_results: int) -> list[dict[str, str]]:
    #//- gọi duckduckgo search đồng bộ (sẽ được bọc trong asyncio.to_thread)
    from duckduckgo_search import DDGS

    results: list[dict[str, str]] = []
    with DDGS() as ddgs:
        for item in ddgs.text(query, max_results=max_results):
            results.append(
                {
                    "title": str(item.get("title") or "").strip(),
                    "url": str(item.get("href") or item.get("url") or "").strip(),
                    "snippet": str(item.get("body") or item.get("snippet") or "").strip(),
                }
            )
    return results


async def _search_tavily(
    query: str,
    api_key: str,
    max_results: int,
    http_client: httpx.AsyncClient,
    timeout_seconds: float,
) -> list[dict[str, str]]:
    #//- gọi rest api của tavily bằng httpx async client dùng chung
    payload = {
        "api_key": api_key,
        "query": query,
        "max_results": max_results,
        "search_depth": "basic",
    }
    response = await http_client.post(_TAVILY_SEARCH_URL, json=payload, timeout=timeout_seconds)
    response.raise_for_status()
    data = response.json()
    raw_items = data.get("results") or []
    results: list[dict[str, str]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        results.append(
            {
                "title": str(item.get("title") or "").strip(),
                "url": str(item.get("url") or "").strip(),
                "snippet": str(item.get("content") or item.get("snippet") or "").strip(),
            }
        )
    return results


async def search_web(
    query: str,
    *,
    max_results: int = 5,
    http_client: httpx.AsyncClient | None = None,
    timeout_seconds: float = 15.0,
) -> dict[str, Any]:
    #//- ưu tiên tìm kiếm bằng tavily khi có api key, lỗi hoặc thiếu key sẽ fallback duckduckgo
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        raise ValueError("query tìm kiếm không được để trống")
    limit = max(1, min(int(max_results), 10))

    tavily_key = (get_settings().tavily_api_key or "").strip()
    fallback_reason: str | None = None
    if tavily_key:
        try:
            if http_client is not None:
                items = await _search_tavily(cleaned_query, tavily_key, limit, http_client, timeout_seconds)
            else:
                async with httpx.AsyncClient(timeout=timeout_seconds) as temp_client:
                    items = await _search_tavily(cleaned_query, tavily_key, limit, temp_client, timeout_seconds)
            return {
                "query": cleaned_query,
                "provider": "tavily",
                "results": items,
            }
        except Exception as exc:
            fallback_reason = str(exc)

    items = await asyncio.to_thread(_search_duckduckgo_sync, cleaned_query, limit)
    payload: dict[str, Any] = {
        "query": cleaned_query,
        "provider": "duckduckgo",
        "results": items,
    }
    if fallback_reason:
        payload["fallback_from"] = "tavily"
        payload["fallback_reason"] = fallback_reason
    return payload


async def fetch_web_page(
    url: str,
    *,
    http_client: httpx.AsyncClient | None = None,
    max_chars: int = _DEFAULT_MAX_PAGE_CHARS,
    max_bytes: int = _DEFAULT_MAX_PAGE_BYTES,
    timeout_seconds: float = 20.0,
) -> dict[str, Any]:
    #//- tải trang web qua ssrf_guard và trích xuất văn bản sạch có giới hạn độ dài
    limit_chars = max(200, min(int(max_chars), 50_000))
    headers = {"User-Agent": "agent-harness-v2/0.1 (+web-fetch)"}

    if http_client is not None:
        raw_bytes, content_type, final_url = await safe_http_get_bytes(
            http_client,
            url,
            max_bytes=max_bytes,
            timeout_seconds=timeout_seconds,
            headers=headers,
        )
    else:
        async with httpx.AsyncClient(timeout=timeout_seconds) as temp_client:
            raw_bytes, content_type, final_url = await safe_http_get_bytes(
                temp_client,
                url,
                max_bytes=max_bytes,
                timeout_seconds=timeout_seconds,
                headers=headers,
            )

    if content_type and not (
        content_type.startswith("text/")
        or content_type in {"application/xhtml+xml", "application/json", "application/xml"}
    ):
        raise ValueError(f"content-type không hỗ trợ đọc văn bản: {content_type}")

    decoded = raw_bytes.decode("utf-8", errors="replace")
    title = ""
    if "html" in content_type or "<html" in decoded[:500].lower():
        extractor = _ReadableTextExtractor()
        extractor.feed(decoded)
        extractor.close()
        title, content = extractor.get_result()
    else:
        content = decoded.strip()

    truncated = len(content) > limit_chars
    if truncated:
        content = content[:limit_chars].rstrip()

    return {
        "url": final_url,
        "content_type": content_type or "text/plain",
        "title": title,
        "content": content,
        "truncated": truncated,
    }
