#//- cấu hình log terminal chuẩn hóa bằng stdlib logging (màu ansi, utf-8, context đa project/tenant)
from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from datetime import datetime
from typing import Any

#//- đánh dấu handler console của ứng dụng để tránh gắn trùng khi create_app() gọi nhiều lần
CONSOLE_HANDLER_MARKER = "_agent_harness_console_handler"

#//- danh sách logger thư viện cần đồng bộ về cùng định dạng console
MANAGED_LIBRARY_LOGGERS: tuple[str, ...] = (
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
    "fastapi",
    "httpx",
    "httpcore",
)

#//- mã màu ansi cơ bản cho terminal
_RESET = "\033[0m"
_GREEN = "\033[32m"
_CYAN = "\033[36m"
_BLUE = "\033[94m"
_LIGHT_GREEN = "\033[92m"
_YELLOW = "\033[33m"
_RED = "\033[31m"
_BOLD_RED = "\033[1;31m"
_DIM = "\033[2m"

_LEVEL_COLORS: dict[str, str] = {
    "DEBUG": _DIM,
    "INFO": _GREEN,
    "WARNING": _YELLOW,
    "ERROR": _RED,
    "CRITICAL": _BOLD_RED,
}

#//- biến ngữ cảnh bất đồng bộ lưu thông tin định danh request cho mọi dòng log trong cùng lượt
_log_context_var: ContextVar[dict[str, str]] = ContextVar("agent_harness_log_context", default={})


def enter_log_context(
    *,
    project_code: str | None = None,
    tenant_id: str | None = None,
    role_code: str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    trace_id: str | None = None,
) -> Token[dict[str, str]]:
    #//- gắn thông tin ngữ cảnh request và trả token để reset trong khối finally
    current = dict(_log_context_var.get())
    updates = {
        "project": project_code,
        "tenant": tenant_id,
        "role": role_code,
        "sid": session_id,
        "user": user_id,
        "trace": trace_id,
    }
    for key, value in updates.items():
        if value is not None and str(value).strip():
            current[key] = str(value).strip()
    return _log_context_var.set(current)


def reset_log_context(token: Token[dict[str, str]]) -> None:
    #//- khôi phục ngữ cảnh log; tránh crash khi async generator đóng ở context khác trong starlette
    try:
        _log_context_var.reset(token)
    except ValueError:
        _log_context_var.set({})


@contextmanager
def bind_log_context(
    *,
    project_code: str | None = None,
    tenant_id: str | None = None,
    role_code: str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    trace_id: str | None = None,
) -> Iterator[None]:
    #//- gắn thông tin ngữ cảnh request vào contextvar và tự khôi phục khi rời khỏi block
    token = enter_log_context(
        project_code=project_code,
        tenant_id=tenant_id,
        role_code=role_code,
        session_id=session_id,
        user_id=user_id,
        trace_id=trace_id,
    )
    try:
        yield
    finally:
        reset_log_context(token)


def get_log_context() -> dict[str, str]:
    #//- trả về bản sao ngữ cảnh log hiện tại để kiểm tra hoặc định dạng
    return dict(_log_context_var.get())


def _format_context_prefix(ctx: dict[str, str]) -> str:
    #//- dựng tiền tố [proj=... tenant=... role=... sid=...] ngắn gọn khi có ngữ cảnh request
    if not ctx:
        return ""
    parts: list[str] = []
    for key in ("project", "tenant", "role", "user", "sid", "trace"):
        value = ctx.get(key)
        if not value:
            continue
        display = value[:12] if key in ("sid", "trace") and len(value) > 12 else value
        parts.append(f"{key}={display}")
    return f"[{' '.join(parts)}] " if parts else ""


def _shorten_logger_name(name: str) -> str:
    #//- rút gọn tiền tố app. để tag trên terminal ngắn và dễ đọc hơn
    if name.startswith("app."):
        return name[4:]
    return name or "root"


class ConsoleLogFormatter(logging.Formatter):
    #//- formatter xuất log terminal trực quan theo phong cách gọn gàng, tùy chọn mã màu ansi
    def __init__(self, version: str = "0.1.0", use_color: bool = True) -> None:
        super().__init__()
        self._version = version
        self._use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        #//- định dạng timestamp, version, tag, level, context và message thành 1 dòng rõ ràng
        ts = datetime.fromtimestamp(record.created).strftime("%y%m%d %H:%M:%S")
        tag = _shorten_logger_name(record.name)
        level = record.levelname
        ctx_prefix = _format_context_prefix(_log_context_var.get())
        message = record.getMessage()

        if record.exc_info:
            exc_text = self.formatException(record.exc_info)
            message = f"{message}\n{exc_text}" if message else exc_text
        if record.stack_info:
            stack_text = self.formatStack(record.stack_info)
            message = f"{message}\n{stack_text}" if message else stack_text

        if not self._use_color:
            return f"{ts}[{self._version}][{tag}]-{level}-{ctx_prefix}{message}"

        lvl_color = _LEVEL_COLORS.get(level, _GREEN)
        return (
            f"{_GREEN}{ts}{_RESET}"
            f"{_CYAN}[{self._version}]{_RESET}"
            f"[{_BLUE}{tag}{_RESET}]-"
            f"{lvl_color}{level}{_RESET}-"
            f"{_LIGHT_GREEN}{ctx_prefix}{_RESET}{message}"
        )


def _ensure_utf8_stream() -> Any:
    #//- đảm bảo luồng console trên windows xuất utf-8 an toàn không bị lỗi tiếng việt
    stream = sys.stdout
    reconfigure = getattr(stream, "reconfigure", None)
    if callable(reconfigure):
        try:
            encoding = (getattr(stream, "encoding", "") or "").lower()
            if encoding != "utf-8":
                reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    return stream


def _resolve_use_color(use_color: bool | None) -> bool:
    #//- tự quyết định bật màu ansi theo cấu hình truyền vào hoặc biến môi trường NO_COLOR
    if use_color is not None:
        return use_color
    if os.getenv("NO_COLOR"):
        return False
    return True


def setup_logging(
    version: str = "0.1.0",
    log_level: str = "INFO",
    use_color: bool | None = None,
) -> logging.Logger:
    #//- thiết lập handler console duy nhất cho root logger và gom logger thư viện về cùng format
    level_value = getattr(logging, log_level.upper(), logging.INFO)
    root_logger = logging.getLogger()

    if root_logger.level == logging.NOTSET or root_logger.level > level_value:
        root_logger.setLevel(level_value)

    color_enabled = _resolve_use_color(use_color)
    has_console = any(getattr(h, CONSOLE_HANDLER_MARKER, False) for h in root_logger.handlers)
    if not has_console:
        console_handler = logging.StreamHandler(stream=_ensure_utf8_stream())
        console_handler.setLevel(level_value)
        console_handler.setFormatter(ConsoleLogFormatter(version=version, use_color=color_enabled))
        setattr(console_handler, CONSOLE_HANDLER_MARKER, True)
        root_logger.addHandler(console_handler)

    #//- chuyển hướng log của uvicorn/fastapi/httpx/httpcore về root logger để đồng nhất format
    for lib_name in MANAGED_LIBRARY_LOGGERS:
        lib_logger = logging.getLogger(lib_name)
        lib_logger.handlers.clear()
        lib_logger.propagate = True

    return root_logger
