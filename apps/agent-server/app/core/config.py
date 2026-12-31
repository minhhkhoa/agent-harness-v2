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
    api_key: str | None = Field(default=None, description="api key quản trị tổng (admin/playground) cho endpoint nội bộ")
    client_api_keys: str | None = Field(
        default=None,
        description="json map project_code -> api_key (hoặc list api_key để rotate) cho chiều gọi vào từng dự án",
    )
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

    #//- cấu hình ttl trace snapshot và feedback (slice 6)
    trace_snapshot_ttl_seconds: int = Field(
        default=604800,
        ge=0,
        description="ttl của trace snapshot trên redis (giây); 0 là không hết hạn",
    )
    feedback_ttl_seconds: int = Field(
        default=2592000,
        ge=0,
        description="ttl của feedback trên redis (giây); 0 là không hết hạn",
    )
    hitl_approval_ttl_seconds: int = Field(
        default=1800,
        ge=0,
        description="ttl của yêu cầu chờ duyệt hitl trên redis (giây); 0 là không hết hạn",
    )

    #//- cấu hình built-in tools & tối ưu ảnh vision (slice 4a)
    tavily_api_key: str | None = Field(
        default=None,
        description="api key tavily dùng cho search_web; để rỗng sẽ fallback duckduckgo",
    )
    vision_force_base64: bool = Field(
        default=True,
        description="luôn chuyển ảnh sang data uri base64 trước khi gửi vision llm",
    )
    vision_image_max_dim: int = Field(
        default=1536,
        ge=64,
        description="kích thước cạnh dài tối đa khi nén/resize ảnh vision",
    )
    vision_image_quality: int = Field(
        default=85,
        ge=1,
        le=100,
        description="chất lượng nén jpeg/webp khi tối ưu ảnh vision",
    )

    #//- cấu hình ký hmac-sha256 cho http tool mode proxy (slice 4.5)
    proxy_signing_secrets: str | None = Field(
        default=None,
        description="json map project_code -> signing_secret nạp từ env (cấm lưu raw secret trong redis)",
    )
    proxy_require_signature: bool = Field(
        default=False,
        description="nếu bật sẽ fail-fast khi gọi proxy mà project_code chưa cấu hình signing_secret",
    )
    proxy_signature_ttl_seconds: int = Field(
        default=300,
        ge=1,
        description="độ lệch thời gian tối đa (giây) cho X-Timestamp khi verify chữ ký chống replay",
    )

    #//- cấu hình llm 3 tầng cho step 1.4, để rỗng khi chưa dùng
    llm_tier1_base_url: str | None = Field(default=None)
    llm_tier1_api_key: str | None = Field(default=None)
    llm_tier1_model: str | None = Field(default=None)
    llm_tier1_disable_thinking: bool = Field(
        default=False,
        description="tắt chế độ thinking cho tier 1 khi provider hỗ trợ tham số extra_body thinking.type=disabled",
    )

    llm_tier2_base_url: str | None = Field(default=None)
    llm_tier2_api_key: str | None = Field(default=None)
    llm_tier2_model: str | None = Field(default=None)
    llm_tier2_disable_thinking: bool = Field(
        default=False,
        description="tắt chế độ thinking cho tier 2 khi provider hỗ trợ tham số extra_body thinking.type=disabled",
    )

    llm_tier3_base_url: str | None = Field(default=None)
    llm_tier3_api_key: str | None = Field(default=None)
    llm_tier3_model: str | None = Field(default=None)
    llm_tier3_disable_thinking: bool = Field(
        default=False,
        description="tắt chế độ thinking cho tier 3 khi provider hỗ trợ tham số extra_body thinking.type=disabled",
    )

    #//- cấu hình kết nối ragflow và knowledge-server (slice 8)
    ragflow_api_url: str | None = Field(
        default=None,
        description="url gốc của ragflow api (vd: http://localhost:9380)",
    )
    ragflow_api_key: str | None = Field(
        default=None,
        description="api key gọi ragflow retrieval/datasets api",
    )
    knowledge_server_url: str | None = Field(
        default=None,
        description="url gốc của knowledge-server (vd: http://localhost:4008)",
    )
    knowledge_api_key: str | None = Field(
        default=None,
        description="api key gọi knowledge-server nội bộ",
    )
    rag_top_k: int = Field(
        default=5,
        ge=1,
        le=50,
        description="số chunk tri thức tối đa trả về cho mỗi truy vấn rag",
    )
    rag_similarity_threshold: float = Field(
        default=0.2,
        ge=0.0,
        le=1.0,
        description="ngưỡng điểm tương đồng tối thiểu khi lọc kết quả rag",
    )
    rag_timeout_seconds: float = Field(
        default=10.0,
        gt=0.0,
        description="thời gian chờ tối đa (giây) cho mỗi request retrieval sang ragflow/knowledge-server",
    )
    rag_cache_ttl_seconds: int = Field(
        default=300,
        ge=0,
        description="ttl cache kết quả rag trên redis (giây); 0 là tắt cache",
    )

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
