#//- tập trung các enum chuỗi (StrEnum) và hằng số đóng dùng chung toàn hệ thống (single source of truth)
from enum import Enum

try:
    from enum import StrEnum  # type: ignore[attr-defined]
except ImportError:
    class StrEnum(str, Enum):
        #//- lớp tương thích StrEnum cho python 3.10 để không lỗi import
        def __str__(self) -> str:
            return str(self.value)

#//- định danh tenant mặc định dùng cho cô lập dữ liệu và kế thừa phân cấp
DEFAULT_TENANT_ID: str = "default"


class AccessLevel(StrEnum):
    #//- mức phân quyền agent và routing role
    PUBLIC = "PUBLIC"
    INTERNAL = "INTERNAL"
    ADMIN = "ADMIN"


class ToolAccessLevel(StrEnum):
    #//- mức độ tác động của tool phục vụ rbac và hitl
    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"


class ToolSource(StrEnum):
    #//- nguồn cung cấp tool trong tool registry
    BUILTIN = "builtin"
    HTTP = "http"
    MCP = "mcp"


class ToolExecutionMode(StrEnum):
    #//- chế độ thực thi tool
    LOCAL = "local"
    PROXY = "proxy"
    DIRECT = "direct"


class IntentType(StrEnum):
    #//- 7 nhóm intent chuẩn của intent router 3 tầng
    CHITCHAT = "CHITCHAT"
    MATH = "MATH"
    DATE = "DATE"
    KNOWLEDGE = "KNOWLEDGE"
    ACTION = "ACTION"
    IMAGE_ANALYSIS = "IMAGE_ANALYSIS"
    COMPLEX = "COMPLEX"


class RoutingLayer(StrEnum):
    #//- tầng đã khớp kết quả trong intent router
    REGEX = "regex"
    DIALOGUE_STATE = "dialogue_state"
    VOCAB = "vocab"
    BM25 = "bm25"
    FALLBACK = "fallback"


class BuiltinToolName(StrEnum):
    #//- tên chuẩn của các tool built-in trong hệ thống
    CALCULATE_MATH = "calculate_math"
    GET_CURRENT_TIME = "get_current_time"
    CALCULATE_RELATIVE_DATE = "calculate_relative_date"
    SEARCH_WEB = "search_web"
    FETCH_WEB_PAGE = "fetch_web_page"
    ANALYZE_IMAGE = "analyze_image"
    SEARCH_RAG = "search_rag"


class RagSkipReason(StrEnum):
    #//- lý do bỏ qua tìm kiếm rag chuẩn hóa
    EMPTY_QUERY = "empty_query"
    CHITCHAT = "chitchat"
    NOT_CONFIGURED = "not_configured"
    NO_DATASETS = "no_datasets"
