#//- đọc và kiểm tra cấu hình ứng dụng từ biến môi trường theo nguyên tắc fail-fast
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.errors import ConfigError


class Settings(BaseSettings):
    #//- cấu hình đọc từ biến môi trường hoặc file .env nội bộ
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = Field(default="local", description="môi trường chạy hiện tại")
    service_name: str = Field(default="agent-server", description="tên dịch vụ")
    default_timezone: str = Field(
        default="UTC",
        description="múi giờ mặc định chuẩn iana khi request không gửi timezone riêng",
    )

    #//- các secret và chuỗi kết nối bắt buộc nạp từ môi trường, không gán default nguy hiểm
    api_key: str | None = Field(default=None, description="api key bảo vệ endpoint nội bộ")
    logs_api_key: str | None = Field(default=None, description="api key riêng bảo vệ /api/logs/*")
    redis_url: str | None = Field(default=None, description="chuỗi kết nối redis")

    #//- cấu hình bộ nhớ ngắn hạn (slice 3)
    max_history_messages: int = Field(
        default=60,
        ge=1,
        description="số tin nhắn tối đa trong sliding window nạp vào llm",
    )
    checkpoint_ttl_seconds: int = Field(
        default=604800,
        ge=0,
        description="ttl của checkpoint trên redis (giây); 0 là không hết hạn",
    )

    #//- cấu hình llm 3 tầng cho step 1.4, để rỗng khi chưa dùng
    llm_tier1_base_url: str | None = Field(default=None)
    llm_tier1_api_key: str | None = Field(default=None)
    llm_tier1_model: str | None = Field(default=None)

    llm_tier2_base_url: str | None = Field(default=None)
    llm_tier2_api_key: str | None = Field(default=None)
    llm_tier2_model: str | None = Field(default=None)

    llm_tier3_base_url: str | None = Field(default=None)
    llm_tier3_api_key: str | None = Field(default=None)
    llm_tier3_model: str | None = Field(default=None)

    def require_api_key(self) -> str:
        #//- fail-fast nếu thiếu api key khi bảo vệ endpoint nội bộ
        value = (self.api_key or "").strip()
        if not value:
            raise ConfigError("missing required environment variable: API_KEY")
        return value

    def require_logs_api_key(self) -> str:
        #//- fail-fast nếu thiếu logs_api_key khi truy cập dashboard/api logs
        value = (self.logs_api_key or "").strip()
        if not value:
            raise ConfigError("missing required environment variable: LOGS_API_KEY")
        return value

    def require_redis_url(self) -> str:
        #//- fail-fast nếu thiếu redis url khi khởi tạo registry hoặc checkpointer
        value = (self.redis_url or "").strip()
        if not value:
            raise ConfigError("missing required environment variable: REDIS_URL")
        return value


@lru_cache
def get_settings() -> Settings:
    #//- cache cấu hình để dùng chung trong suốt vòng đời ứng dụng
    return Settings()
