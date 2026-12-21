#//- chống nhân đôi lịch sử khi client openai sdk gửi lại toàn bộ messages[] mỗi lượt
from typing import Protocol

from app.core.context import ExecutionContext
from app.runtime.schemas import ChatMessage


class SessionHistoryChecker(Protocol):
    #//- giao diện kiểm tra session đã có lịch sử hay chưa (slice 3 cắm redis checkpointer thật vào đây)
    async def has_history(self, ctx: ExecutionContext) -> bool: ...


class EmptySessionHistoryChecker:
    #//- cài đặt mặc định cho slice 2 khi chưa gắn redis checkpointer
    async def has_history(self, ctx: ExecutionContext) -> bool:
        return False


async def _session_has_history(
    ctx: ExecutionContext,
    checker: SessionHistoryChecker | None = None,
) -> bool:
    #//- xác định phiên hiện tại đã có lịch sử lưu trữ ở backend hay chưa
    if checker is None:
        return False
    return await checker.has_history(ctx)


def _select_new_messages(
    messages: list[ChatMessage],
    session_has_history: bool,
) -> list[ChatMessage]:
    #//- nếu session đã có lịch sử thì chỉ tách phần tin nhắn mới sau lượt assistant cuối để tránh lặp lịch sử
    if not messages:
        return []
    if not session_has_history:
        #//- bỏ các system prompt do client tự gửi để giữ single source of truth ở PromptBuilder
        return [msg for msg in messages if msg.role != "system"]

    last_assistant_idx = -1
    for idx, msg in enumerate(messages):
        if msg.role == "assistant":
            last_assistant_idx = idx

    if last_assistant_idx == -1:
        #//- không thấy mốc assistant cũ thì lấy tin nhắn user cuối cùng
        for msg in reversed(messages):
            if msg.role == "user":
                return [msg]
        return [messages[-1]]

    trailing = [msg for msg in messages[last_assistant_idx + 1 :] if msg.role != "system"]
    if trailing:
        return trailing

    #//- fallback an toàn nếu client chỉ gửi tới lượt assistant
    for msg in reversed(messages):
        if msg.role == "user":
            return [msg]
    return [messages[-1]]
