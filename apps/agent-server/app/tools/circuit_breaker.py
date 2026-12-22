#//- circuit breaker (cầu dao ngắt call tool, khi tool lỗi thì ngắt call tool trong thời gian ngắn để giảm tải, cho tool nghỉ ngơi)
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Literal

CircuitState = Literal["closed", "open", "half_open"]
BreakerKey = tuple[str, str, str]


@dataclass
class _CircuitEntry:
    #//- trạng thái mạch của 1 cặp (project_code, tenant_id, tool_id)
    state: CircuitState = "closed"
    failures: deque[float] = field(default_factory=deque)
    opened_at: float | None = None
    half_open_in_flight: bool = False


class CircuitBreaker:
    #//- ngắt mạch fail-fast khi tool của 1 tenant lỗi upstream liên tiếp vượt ngưỡng
    def __init__(
        self,
        *,
        failure_threshold: int = 5,
        window_seconds: float = 30.0,
        cooldown_seconds: float = 30.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._failure_threshold = max(1, int(failure_threshold))
        self._window_seconds = max(1.0, float(window_seconds))
        self._cooldown_seconds = max(1.0, float(cooldown_seconds))
        self._clock = clock or time.monotonic
        self._entries: dict[BreakerKey, _CircuitEntry] = {}

    def _get_entry(self, key: BreakerKey) -> _CircuitEntry:
        entry = self._entries.get(key)
        if entry is None:
            entry = _CircuitEntry()
            self._entries[key] = entry
        return entry

    def get_state(self, key: BreakerKey) -> CircuitState:
        #//- trả về trạng thái hiện tại (tự chuyển open -> half_open khi hết cooldown)
        entry = self._get_entry(key)
        now = self._clock()
        if entry.state == "open" and entry.opened_at is not None:
            if now - entry.opened_at >= self._cooldown_seconds:
                entry.state = "half_open"
                entry.half_open_in_flight = False
        return entry.state

    def allow_request(self, key: BreakerKey) -> bool:
        #//- kiểm tra request có được phép đi qua mạch không (half_open chỉ cho 1 request thăm dò)
        state = self.get_state(key)
        entry = self._get_entry(key)
        if state == "closed":
            return True
        if state == "open":
            return False
        #//- trạng thái half_open: chỉ cho phép 1 request thăm dò tại một thời điểm
        if entry.half_open_in_flight:
            return False
        entry.half_open_in_flight = True
        return True

    def record_success(self, key: BreakerKey) -> None:
        #//- đóng mạch và xóa lịch sử lỗi khi gọi thành công
        entry = self._get_entry(key)
        entry.state = "closed"
        entry.failures.clear()
        entry.opened_at = None
        entry.half_open_in_flight = False

    def release_half_open(self, key: BreakerKey) -> None:
        #//- nhả cờ thăm dò khi lỗi phát sinh trước lúc gửi request lên upstream (vd validation/ssrf)
        entry = self._get_entry(key)
        if entry.state == "half_open":
            entry.half_open_in_flight = False

    def record_failure(self, key: BreakerKey) -> None:
        #//- ghi nhận lỗi upstream (5xx/timeout/mạng) và mở mạch khi vượt ngưỡng trong cửa sổ thời gian
        now = self._clock()
        entry = self._get_entry(key)
        if entry.state == "half_open":
            entry.state = "open"
            entry.opened_at = now
            entry.half_open_in_flight = False
            entry.failures.clear()
            return

        cutoff = now - self._window_seconds
        while entry.failures and entry.failures[0] < cutoff:
            entry.failures.popleft()
        entry.failures.append(now)

        if len(entry.failures) >= self._failure_threshold:
            entry.state = "open"
            entry.opened_at = now
            entry.half_open_in_flight = False


class TenantRateLimiter:
    #//- giới hạn tần suất gọi tool theo cửa sổ trượt cho từng (project_code, tenant_id, tool_id)
    def __init__(
        self,
        *,
        default_max_requests: int = 60,
        default_window_seconds: float = 60.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._default_max_requests = max(1, int(default_max_requests))
        self._default_window_seconds = max(1.0, float(default_window_seconds))
        self._clock = clock or time.monotonic
        self._hits: dict[BreakerKey, deque[float]] = {}

    def allow(
        self,
        key: BreakerKey,
        *,
        max_requests: int | None = None,
        window_seconds: float | None = None,
    ) -> bool:
        #//- kiểm tra và ghi nhận lượt gọi; vượt ngưỡng trong cửa sổ trượt sẽ trả false
        limit = max(1, int(max_requests)) if max_requests is not None else self._default_max_requests
        window = max(1.0, float(window_seconds)) if window_seconds is not None else self._default_window_seconds
        now = self._clock()
        cutoff = now - window

        bucket = self._hits.get(key)
        if bucket is None:
            bucket = deque()
            self._hits[key] = bucket

        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

        if len(bucket) >= limit:
            return False

        bucket.append(now)
        return True
