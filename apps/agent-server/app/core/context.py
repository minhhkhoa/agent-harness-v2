#//- định nghĩa execution context bất biến truyền xuyên suốt từ api xuống runtime
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.enums import DEFAULT_TENANT_ID


class ExecutionContext(BaseModel):
    #//- ngữ cảnh thực thi bất biến cô lập chặt theo project_code và tenant_id
    model_config = ConfigDict(frozen=True)

    project_code: str = Field(..., min_length=1, description="mã dự án đang thực thi")
    tenant_id: str = Field(default=DEFAULT_TENANT_ID, description="mã chi nhánh hoặc default")
    user_id: str | None = Field(default=None, description="định danh người dùng")
    staff_id: str | None = Field(default=None, description="định danh nhân sự nếu có")
    role_code: str | None = Field(default=None, description="mã vai trò dùng cho rbac")
    is_staff: bool = Field(default=False, description="cờ nhân sự fallback cho rbac tầng 1")
    allowed_agent_ids: list[str] | None = Field(
        default=None,
        description="danh sách agent được phép gọi tường minh (rbac tầng 3)",
    )
    session_id: str = Field(default_factory=lambda: uuid4().hex, description="mã phiên hội thoại")
    trace_id: str = Field(default_factory=lambda: uuid4().hex, description="mã truy vết lượt chạy")
    channel: str = Field(default="api", description="kênh gọi vào như web, app, api, voice")
    timezone: str | None = Field(
        default=None,
        description="múi giờ iana tùy chọn do service gọi lên truyền (vd: Asia/Ho_Chi_Minh, America/New_York)",
    )

    @field_validator("project_code", mode="before")
    @classmethod
    def _normalize_project_code(cls, value: str) -> str:
        #//- loại bỏ khoảng trắng thừa và chặn giá trị rỗng cho project_code
        normalized = (value or "").strip() if isinstance(value, str) else value
        if not normalized:
            raise ValueError("project_code must not be empty")
        return normalized

    @field_validator("tenant_id", mode="before")
    @classmethod
    def _normalize_tenant_id(cls, value: str | None) -> str:
        #//- chuẩn hóa tenant rỗng về default để tránh tách nhầm keyspace
        if value is None:
            return DEFAULT_TENANT_ID
        normalized = value.strip() if isinstance(value, str) else str(value).strip()
        return normalized or DEFAULT_TENANT_ID

    @field_validator("channel", mode="before")
    @classmethod
    def _normalize_channel(cls, value: str | None) -> str:
        #//- chuẩn hóa tên kênh về chữ thường
        if value is None:
            return "api"
        normalized = value.strip().lower()
        return normalized or "api"
