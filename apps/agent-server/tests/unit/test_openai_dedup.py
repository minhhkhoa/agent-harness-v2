#//- kiểm thử đơn vị cho helper dedup lịch sử _session_has_history và _select_new_messages
import pytest

from app.core.context import ExecutionContext
from app.runtime import (
    ChatMessage,
    EmptySessionHistoryChecker,
    _select_new_messages,
    _session_has_history,
)


class _FakeHistoryChecker:
    #//- mock checker trả về trạng thái có/không lịch sử theo cờ truyền vào
    def __init__(self, has_history: bool) -> None:
        self._has_history = has_history

    async def has_history(self, ctx: ExecutionContext) -> bool:
        return self._has_history


@pytest.mark.asyncio
async def test_session_has_history_default_and_checker() -> None:
    #//- mặc định trả false khi chưa có checkpointer, còn có checker thì theo kết quả checker
    ctx = ExecutionContext(project_code="demo", session_id="s1")
    assert await _session_has_history(ctx, None) is False
    assert await _session_has_history(ctx, EmptySessionHistoryChecker()) is False
    assert await _session_has_history(ctx, _FakeHistoryChecker(True)) is True


def test_select_new_messages_without_history_drops_client_system_prompt() -> None:
    #//- chưa có lịch sử thì giữ mạch hội thoại nhưng bỏ system prompt do client tự gửi
    msgs = [
        ChatMessage(role="system", content="client system override"),
        ChatMessage(role="user", content="Xin chào"),
        ChatMessage(role="assistant", content="Chào bạn"),
        ChatMessage(role="user", content="Giờ mở cửa?"),
    ]
    selected = _select_new_messages(msgs, session_has_history=False)
    assert [m.role for m in selected] == ["user", "assistant", "user"]
    assert selected[-1].content == "Giờ mở cửa?"


def test_select_new_messages_with_history_keeps_only_trailing_messages() -> None:
    #//- session đã có lịch sử thì chỉ lấy tin nhắn mới sau lượt assistant cuối cùng
    msgs = [
        ChatMessage(role="user", content="Lượt 1"),
        ChatMessage(role="assistant", content="Trả lời 1"),
        ChatMessage(role="system", content="bỏ qua"),
        ChatMessage(role="user", content="Lượt 2"),
    ]
    selected = _select_new_messages(msgs, session_has_history=True)
    assert len(selected) == 1
    assert selected[0].content == "Lượt 2"


def test_select_new_messages_with_history_no_assistant_marker() -> None:
    #//- trường hợp chưa có mốc assistant thì lấy tin user cuối cùng
    msgs = [
        ChatMessage(role="user", content="Câu cũ"),
        ChatMessage(role="user", content="Câu mới nhất"),
    ]
    selected = _select_new_messages(msgs, session_has_history=True)
    assert len(selected) == 1
    assert selected[0].content == "Câu mới nhất"
