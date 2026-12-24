#//- bộ đệm raw console log dạng ring buffer hỗ trợ phát sse real-time và tự dọn subscriber
import asyncio
import logging
from collections import deque
from datetime import datetime, timezone
from threading import Lock
from typing import Any

from pydantic import BaseModel, Field


class LogEntry(BaseModel):
    #//- cấu trúc 1 dòng log chuẩn hóa lưu trong ring buffer và gửi qua sse
    timestamp: str = Field(default_factory=lambda: datetime.now(tz=timezone.utc).isoformat())
    level: str = "INFO"
    logger: str = ""
    message: str = ""


class InMemoryLogBuffer:
    #//- lưu giữ N dòng log gần nhất và phát tới các subscriber sse đang kết nối
    def __init__(self, max_lines: int = 500, queue_size: int = 100) -> None:
        self._max_lines = max(1, max_lines)
        self._queue_size = max(10, queue_size)
        self._entries: deque[LogEntry] = deque(maxlen=self._max_lines)
        self._lock = Lock()
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[LogEntry]]] = set()

    def append(self, entry: LogEntry) -> None:
        #//- thêm log mới vào buffer và đẩy an toàn sang event loop của từng subscriber
        with self._lock:
            self._entries.append(entry)
            subscribers = list(self._subscribers)

        for loop, queue in subscribers:
            if loop.is_closed():
                continue
            loop.call_soon_threadsafe(self._push_nowait, queue, entry)

    @staticmethod
    def _push_nowait(queue: asyncio.Queue[LogEntry], entry: LogEntry) -> None:
        #//- bỏ qua khi queue đầy để subscriber chậm không làm nghẽn toàn hệ thống
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(entry)
        except asyncio.QueueFull:
            pass

    def list_recent(self, limit: int = 200, session_id: str | None = None) -> list[LogEntry]:
        #//- trả về tối đa limit dòng log gần nhất, hỗ trợ lọc theo session_id
        bounded = max(1, min(limit, self._max_lines))
        sid_filter = session_id.strip().lower() if session_id and session_id.strip() else None
        with self._lock:
            items = list(self._entries)
        if sid_filter:
            items = [e for e in items if sid_filter in (e.message or "").lower()]
        return items[-bounded:]

    def subscribe(self) -> tuple[asyncio.AbstractEventLoop, asyncio.Queue[LogEntry]]:
        #//- đăng ký 1 subscriber sse mới gắn với event loop hiện tại
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[LogEntry] = asyncio.Queue(maxsize=self._queue_size)
        with self._lock:
            self._subscribers.add((loop, queue))
        return loop, queue

    def unsubscribe(self, token: tuple[asyncio.AbstractEventLoop, asyncio.Queue[LogEntry]]) -> None:
        #//- hủy đăng ký subscriber khi client ngắt kết nối sse
        with self._lock:
            self._subscribers.discard(token)

    def subscriber_count(self) -> int:
        #//- đếm số subscriber hiện đang kết nối (hữu ích cho test chống rò rỉ)
        with self._lock:
            return len(self._subscribers)

    def clear(self) -> None:
        #//- xóa toàn bộ dòng log trong buffer
        with self._lock:
            self._entries.clear()


class RingBufferLogHandler(logging.Handler):
    #//- logging handler chuyển tiếp log python sang InMemoryLogBuffer
    def __init__(self, buffer: InMemoryLogBuffer) -> None:
        super().__init__()
        self._buffer = buffer

    def emit(self, record: logging.LogRecord) -> None:
        #//- bỏ qua lỗi format nội bộ để không làm gián đoạn luồng nghiệp vụ
        try:
            msg = self.format(record) if self.formatter else record.getMessage()
            self._buffer.append(
                LogEntry(
                    timestamp=datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
                    level=record.levelname,
                    logger=record.name,
                    message=msg,
                )
            )
        except Exception:
            self.handleError(record)
