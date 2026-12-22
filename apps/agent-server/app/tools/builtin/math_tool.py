#//- công cụ tính toán toán học an toàn bằng ast parser (tuyệt đối không dùng eval)
import ast
import math
import operator
from typing import Any, Callable

_MAX_EXPRESSION_LENGTH = 500
_MAX_AST_DEPTH = 25
_MAX_EXPONENT = 1000
_MAX_ABS_VALUE = 1e150

_BINARY_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_UNARY_OPS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_SAFE_FUNCS: dict[str, Callable[..., Any]] = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": sum,
    "sqrt": math.sqrt,
    "ceil": math.ceil,
    "floor": math.floor,
    "log": math.log,
    "log10": math.log10,
    "exp": math.exp,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "pow": pow,
}

_SAFE_CONSTANTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
}


_MAX_INT_BIT_LENGTH = 500


def _check_result_safe(result: Any) -> Any:
    #//- kiểm tra kết quả số an toàn với cả int rất lớn và tránh overflow khi so sánh float
    if isinstance(result, bool):
        raise ValueError("kết quả biểu thức không phải giá trị số hợp lệ")
    if isinstance(result, int):
        if result.bit_length() > _MAX_INT_BIT_LENGTH:
            raise ValueError("kết quả vượt ngưỡng biểu diễn an toàn")
        if abs(result) > _MAX_ABS_VALUE:
            raise ValueError("kết quả vượt ngưỡng biểu diễn an toàn")
        return result
    if isinstance(result, float):
        if math.isnan(result) or math.isinf(result) or abs(result) > _MAX_ABS_VALUE:
            raise ValueError("kết quả vượt ngưỡng biểu diễn an toàn")
    return result


def _eval_node(node: ast.AST, depth: int = 0) -> float | int:
    #//- duyệt cây ast theo whitelist nghiêm ngặt để chặn mọi biểu thức thực thi mã tùy ý
    if depth > _MAX_AST_DEPTH:
        raise ValueError("biểu thức quá lồng sâu")

    if isinstance(node, ast.Expression):
        return _eval_node(node.body, depth + 1)

    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ValueError("chỉ chấp nhận hằng số dạng số")
        return node.value

    if isinstance(node, ast.Name):
        if node.id in _SAFE_CONSTANTS:
            return _SAFE_CONSTANTS[node.id]
        raise ValueError(f"biến hoặc định danh không được phép: {node.id}")

    if isinstance(node, ast.UnaryOp):
        op = _UNARY_OPS.get(type(node.op))
        if op is None:
            raise ValueError(f"toán tử một ngôi không được phép: {type(node.op).__name__}")
        return op(_eval_node(node.operand, depth + 1))

    if isinstance(node, ast.BinOp):
        op = _BINARY_OPS.get(type(node.op))
        if op is None:
            raise ValueError(f"toán tử không được phép: {type(node.op).__name__}")
        left = _eval_node(node.left, depth + 1)
        right = _eval_node(node.right, depth + 1)
        if isinstance(node.op, ast.Pow):
            if abs(right) > _MAX_EXPONENT:
                raise ValueError(f"số mũ vượt ngưỡng an toàn ({_MAX_EXPONENT})")
            if abs(left) > 1e50 and right > 3:
                raise ValueError("phép lũy thừa quá lớn có nguy cơ tràn bộ nhớ")
        try:
            result = op(left, right)
        except OverflowError as exc:
            raise ValueError("kết quả phép toán bị tràn số") from exc
        return _check_result_safe(result)

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ValueError("không cho phép gọi thuộc tính hoặc biểu thức động")
        func_name = node.func.id
        func = _SAFE_FUNCS.get(func_name)
        if func is None:
            raise ValueError(f"hàm không được phép: {func_name}")
        if node.keywords:
            raise ValueError("không hỗ trợ keyword arguments trong biểu thức toán")
        args = [_eval_node(arg, depth + 1) for arg in node.args]
        if func_name == "pow" and len(args) >= 2 and abs(args[1]) > _MAX_EXPONENT:
            raise ValueError(f"số mũ vượt ngưỡng an toàn ({_MAX_EXPONENT})")
        try:
            if func_name == "sum":
                result = func(args)
            else:
                result = func(*args)
        except OverflowError as exc:
            raise ValueError("kết quả hàm toán học bị tràn số") from exc
        return _check_result_safe(result)

    raise ValueError(f"cú pháp không được phép: {type(node).__name__}")


def calculate_math(expression: str) -> dict[str, Any]:
    #//- tính biểu thức toán học từ chuỗi bằng ast an toàn và trả về kết quả chuẩn hóa
    cleaned = (expression or "").strip()
    if not cleaned:
        raise ValueError("biểu thức toán không được để trống")
    if len(cleaned) > _MAX_EXPRESSION_LENGTH:
        raise ValueError(f"biểu thức vượt giới hạn {_MAX_EXPRESSION_LENGTH} ký tự")
    #//- chặn các ký tự dunder sớm để rõ thông điệp lỗi bảo mật
    if "__" in cleaned:
        raise ValueError("biểu thức chứa định danh không được phép")

    try:
        parsed = ast.parse(cleaned, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"biểu thức không đúng cú pháp: {exc.msg}") from exc

    value = _eval_node(parsed)
    return {
        "expression": cleaned,
        "result": value,
    }
