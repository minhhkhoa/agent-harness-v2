#//- định nghĩa các ngoại lệ domain chuẩn hóa cho toàn bộ agent-server


class AppError(Exception):
    #//- lỗi nền dùng chung cho toàn ứng dụng kèm mã trạng thái http
    def __init__(self, message: str, status_code: int = 500, code: str = "internal_error") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class ConfigError(AppError):
    #//- lỗi thiếu hoặc sai biến môi trường bắt buộc (fail-fast)
    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=500, code="config_error")


class AuthError(AppError):
    #//- lỗi xác thực api key không hợp lệ hoặc bị thiếu
    def __init__(self, message: str = "invalid or missing api key") -> None:
        super().__init__(message, status_code=401, code="unauthorized")


class ForbiddenError(AppError):
    #//- lỗi không đủ quyền truy cập tài nguyên theo rbac
    def __init__(self, message: str = "forbidden") -> None:
        super().__init__(message, status_code=403, code="forbidden")


class NotFoundError(AppError):
    #//- lỗi không tìm thấy tài nguyên trong phạm vi project/tenant hiện tại
    def __init__(self, message: str = "resource not found") -> None:
        super().__init__(message, status_code=404, code="not_found")


class ConflictError(AppError):
    #//- lỗi xung đột trạng thái nghiệp vụ (vd: duyệt lại yêu cầu hitl đã xử lý)
    def __init__(self, message: str = "resource state conflict") -> None:
        super().__init__(message, status_code=409, code="conflict")


class LLMGatewayError(AppError):
    #//- lỗi khi toàn bộ tầng llm fallback đều thất bại
    def __init__(self, message: str = "all llm tiers failed") -> None:
        super().__init__(message, status_code=502, code="llm_gateway_error")
