#//- khôi phục tool call từ text thô (json, python dict an toàn, xml/markdown) kèm kiểm tra phạm vi project
import ast
import json
import re
from typing import Any
from uuid import uuid4

from app.llm.contract import ToolCallRecord

_XML_TOOL_CALL_RE = re.compile(
    r"<tool_call>\s*(.*?)\s*</tool_call>",
    re.DOTALL | re.IGNORECASE,
)
_CODE_BLOCK_RE = re.compile(
    r"```(?:json|python|py)?\s*(.*?)\s*```",
    re.DOTALL | re.IGNORECASE,
)


def _is_tool_allowed_for_project(tool_name: str, allowed_tools: set[str] | None) -> bool:
    #//- chặn tuyệt đối mọi tool không nằm trong danh sách cho phép của project hiện tại
    cleaned = (tool_name or "").strip()
    if not cleaned:
        return False
    if allowed_tools is None:
        return False
    return cleaned in allowed_tools


def _coerce_tool_call(raw: Any, allowed_tools: set[str] | None) -> ToolCallRecord | None:
    #//- chuẩn hóa dict payload về ToolCallRecord sau khi kiểm tra phạm vi project
    if not isinstance(raw, dict):
        return None
    name = raw.get("name") or raw.get("tool") or raw.get("function")
    if isinstance(name, dict):
        #//- hỗ trợ cấu trúc kiểu openai function: {"function": {"name": ..., "arguments": ...}}
        args = name.get("arguments", {})
        name = name.get("name")
    else:
        args = raw.get("arguments", raw.get("args", {}))

    if not isinstance(name, str) or not _is_tool_allowed_for_project(name, allowed_tools):
        return None

    if isinstance(args, str):
        parsed_args = _safe_parse_object(args)
        args = parsed_args if isinstance(parsed_args, dict) else {}
    elif not isinstance(args, dict):
        args = {}

    call_id = str(raw.get("id") or f"recovered_{uuid4().hex[:8]}")
    return ToolCallRecord(
        id=call_id,
        name=name.strip(),
        arguments=args,
        recovered=True,
    )


def _safe_parse_object(raw_text: str) -> Any | None:
    #//- parse json trước, fallback sang ast.literal_eval (tuyệt đối không dùng eval/exec)
    cleaned = raw_text.strip()
    if not cleaned:
        return None
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    try:
        return ast.literal_eval(cleaned)
    except (ValueError, SyntaxError, TypeError, MemoryError):
        return None


def _extract_inline_json_objects(text: str) -> list[str]:
    #//- quét các json object hợp lệ nằm xen trong văn bản thường bằng JSONDecoder
    decoder = json.JSONDecoder()
    found: list[str] = []
    idx = 0
    length = len(text)
    while idx < length:
        start = text.find("{", idx)
        if start == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            idx = start + 1
            continue
        if isinstance(obj, dict):
            found.append(text[start:end])
        idx = end
    return found


def _extract_candidates(text: str) -> list[str]:
    #//- trích xuất các đoạn có thể chứa tool call từ xml tag, markdown block hoặc json xen văn bản
    candidates: list[str] = []
    candidates.extend(_XML_TOOL_CALL_RE.findall(text))
    candidates.extend(_CODE_BLOCK_RE.findall(text))
    stripped = text.strip()
    if stripped and (stripped.startswith("{") or stripped.startswith("[")):
        candidates.append(stripped)
    else:
        candidates.extend(_extract_inline_json_objects(text))
    return candidates


def recover_tool_calls(
    text: str,
    allowed_tools: set[str] | None,
) -> list[ToolCallRecord]:
    #//- quét và khôi phục danh sách tool call hợp lệ thuộc phạm vi project hiện tại
    if not text or not allowed_tools:
        return []

    recovered: list[ToolCallRecord] = []
    seen: set[tuple[str, str]] = set()

    for candidate in _extract_candidates(text):
        parsed = _safe_parse_object(candidate)
        if parsed is None:
            continue
        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items:
            call = _coerce_tool_call(item, allowed_tools)
            if call is None:
                continue
            dedup_key = (call.name, json.dumps(call.arguments, sort_keys=True, ensure_ascii=False))
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            recovered.append(call)

    return recovered
