from pathlib import Path
from typing import Optional
from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

#//- xác định thư mục server và ưu tiên nạp file .env nội bộ của knowledge-server
_KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent
_ROOT_DIR = _KNOWLEDGE_DIR.parent.parent

_LOCAL_ENV = _KNOWLEDGE_DIR / ".env"
_ROOT_ENV = _ROOT_DIR / ".env"

if _ROOT_ENV.exists():
    load_dotenv(_ROOT_ENV, override=False)
if _LOCAL_ENV.exists():
    load_dotenv(_LOCAL_ENV, override=True)

#//- lớp cấu hình hệ thống nạp động từ biến môi trường
class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="allow")

    HOST: str = "0.0.0.0"
    PORT: int = Field(default=4008, validation_alias="KNOWLEDGE_PORT")
    API_KEY: str = Field(default="vb-client-secret-key-2026", validation_alias="AGENT_BRAIN_API_KEY")
    AUTH_ENABLED: bool = Field(default=True, validation_alias="AGENT_BRAIN_AUTH_ENABLED")

    #//- kết nối redis cache lưu trữ ánh xạ dataset
    REDIS_URL: str = "redis://localhost:6373/0"

    #//- kết nối mysql shadow database theo dõi tiến độ nạp tài liệu
    MYSQL_HOST: str = "localhost"
    MYSQL_PORT: int = 3303
    MYSQL_USER: str = "root"
    MYSQL_PASSWORD: str = "123456"
    MYSQL_DATABASE: str = "agent_brain_db"

    #//- thông tin kết nối ragflow engine
    RAGFLOW_API_URL: str = "http://localhost:9380"
    RAGFLOW_API_KEY: str = ""

    #//- cấu hình llm normalizer cho generator và verifier
    LLM_PROVIDER: str = "deepseek"
    DEEPSEEK_API_KEY: str = ""
    DEEPSEEK_BASE_URL: str = "https://api.deepseek.com"
    DEEPSEEK_MODEL: str = "deepseek-chat"

    #//- cấu hình llm fallback
    FANSIPAN_API_KEY: str = ""
    FANSIPAN_BASE_URL: str = "https://openai.fansipan.technology/v1"
    FANSIPAN_MODEL: str = "gemma4"

    #//- cấu hình bộ đệm bảo vệ kích thước chunk và polling ragflow
    CHUNK_GUARD_MAX_CHARS: int = 1500
    RAGFLOW_CHUNK_TOKEN_NUM: int = 10
    RAGFLOW_POLL_TIMEOUT: int = 90
    RAGFLOW_POLL_INTERVAL: float = 2.0

settings = Settings()
