#//- quản lý vòng đời httpx async client dùng chung connection pool cho toàn bộ tool http
import httpx


class BaseToolHttpClient:
    #//- wrapper quản lý khởi tạo và đóng sạch connection pool khi app startup/shutdown
    def __init__(self, timeout_seconds: float = 30.0, max_connections: int = 100) -> None:
        self._timeout_seconds = timeout_seconds
        self._max_connections = max_connections
        self._client: httpx.AsyncClient | None = None

    @property
    def is_open(self) -> bool:
        #//- kiểm tra pool đã được mở và chưa đóng
        return self._client is not None and not self._client.is_closed

    async def startup(self) -> None:
        #//- khởi tạo async client dùng chung nếu chưa mở
        if self.is_open:
            return
        limits = httpx.Limits(max_connections=self._max_connections)
        self._client = httpx.AsyncClient(timeout=self._timeout_seconds, limits=limits)

    async def shutdown(self) -> None:
        #//- đóng sạch connection pool khi server dừng
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def get_client(self) -> httpx.AsyncClient:
        #//- trả về async client đang mở, báo lỗi rõ nếu chưa khởi động
        if not self.is_open or self._client is None:
            raise RuntimeError("BaseToolHttpClient is not started; call startup() first")
        return self._client
