#//- kiểm thử unit cho module logging_config (format ansi, context đa tenant, chống trùng handler và sạch sse buffer)
import logging

from app.observability.log_buffer import InMemoryLogBuffer, RingBufferLogHandler
from app.observability.logging_config import (
    CONSOLE_HANDLER_MARKER,
    MANAGED_LIBRARY_LOGGERS,
    ConsoleLogFormatter,
    bind_log_context,
    get_log_context,
    setup_logging,
)


def _make_record(name: str, level: int, msg: str) -> logging.LogRecord:
    #//- tạo log record giả lập để kiểm thử formatter độc lập
    return logging.LogRecord(
        name=name,
        level=level,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=(),
        exc_info=None,
    )


def test_formatter_plain_and_context_prefix() -> None:
    #//- định dạng không màu phải gọn, rút gọn tiền tố app. và hiển thị đúng context request
    fmt = ConsoleLogFormatter(version="0.1.0", use_color=False)
    with bind_log_context(
        project_code="commerce_demo",
        tenant_id="loc_01",
        role_code="STAFF",
        session_id="session_1234567890",
        trace_id="tr_abcdef1234567890",
    ):
        line = fmt.format(_make_record("app.runtime.pipeline", logging.INFO, "xin chào"))
    assert "\033[" not in line
    assert "[0.1.0][runtime.pipeline]-INFO-" in line
    assert "project=commerce_demo" in line
    assert "tenant=loc_01" in line
    assert "role=STAFF" in line
    assert "sid=session_1234" in line
    assert "trace=tr_abcdef123" in line
    assert line.endswith("xin chào")
    #//- rời block context phải tự khôi phục rỗng để không rò sang request khác
    assert get_log_context() == {}


def test_formatter_with_ansi_colors() -> None:
    #//- khi bật màu ansi trên terminal phải có mã màu và reset đầy đủ
    fmt = ConsoleLogFormatter(version="0.1.0", use_color=True)
    line = fmt.format(_make_record("app.llm.gateway", logging.WARNING, "fallback tier"))
    assert "\033[" in line
    assert "llm.gateway" in line
    assert "WARNING" in line
    assert "fallback tier" in line


def test_setup_logging_is_idempotent_and_manages_library_loggers() -> None:
    #//- gọi setup_logging nhiều lần không gắn lặp handler console và gom logger thư viện về root
    root = setup_logging(version="0.1.0", log_level="INFO", use_color=False)
    setup_logging(version="0.1.0", log_level="INFO", use_color=False)

    console_handlers = [h for h in root.handlers if getattr(h, CONSOLE_HANDLER_MARKER, False)]
    assert len(console_handlers) == 1

    for lib_name in MANAGED_LIBRARY_LOGGERS:
        lib_logger = logging.getLogger(lib_name)
        assert lib_logger.handlers == []
        assert lib_logger.propagate is True


def test_ring_buffer_receives_plain_text_without_ansi() -> None:
    #//- log đẩy vào InMemoryLogBuffer cho web /logs sse không được lẫn mã màu ansi
    setup_logging(version="0.1.0", log_level="INFO", use_color=True)
    buf = InMemoryLogBuffer()
    ring_handler = RingBufferLogHandler(buf)
    test_logger = logging.getLogger("app.test.ansi_clean")
    test_logger.addHandler(ring_handler)
    try:
        test_logger.info("thông điệp kiểm thử sse")
    finally:
        test_logger.removeHandler(ring_handler)

    recent = buf.list_recent(limit=5)
    assert len(recent) == 1
    assert recent[0].message == "thông điệp kiểm thử sse"
    assert "\033[" not in recent[0].message
