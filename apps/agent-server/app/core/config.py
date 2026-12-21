from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    #//- cấu hình đọc từ biến môi trường hoặc file .env nội bộ
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = Field(default="local", description="môi trường chạy hiện tại")
    service_name: str = Field(default="agent-server", description="tên dịch vụ")

    #//- các secret/kết nối bắt buộc phải nạp từ môi trường ở các slice sau, không gán default nguy hiểm
    api_key: str | None = Field(default=None, description="api key bảo vệ endpoint nội bộ")
    redis_url: str | None = Field(default=None, description="chuỗi kết nối redis")


@lru_cache
def get_settings() -> Settings:
    #//- cache cấu hình để dùng chung trong suốt vòng đời ứng dụng
    return Settings()
