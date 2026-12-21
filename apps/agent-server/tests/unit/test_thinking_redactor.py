#//- kiểm thử đơn vị cho RedactedThinkingBuffer, strip_thinking_tags và clean_voice_stream_seg
import pytest

from app.observability import (
    RedactedThinkingBuffer,
    clean_voice_stream_seg,
    strip_thinking_tags,
)


def _stream_chunks(chunks: list[str]) -> str:
    #//- mô phỏng đẩy từng mảnh text qua buffer và gọi flush cuối stream
    redactor = RedactedThinkingBuffer()
    parts = [redactor.feed(chunk) for chunk in chunks]
    parts.append(redactor.flush())
    return "".join(parts)


def test_strip_thinking_tags_handles_think_and_channel_thought() -> None:
    #//- lọc sạch cả 2 định dạng <think>...</think> và <|channel>thought...<channel|>
    raw_think = "<think>phân tích nội bộ</think>Xin chào anh!"
    assert strip_thinking_tags(raw_think) == "Xin chào anh!"

    raw_channel = "Trước. <|channel>thought suy luận ẩn<channel|> Sau."
    assert strip_thinking_tags(raw_channel) == "Trước.  Sau."


@pytest.mark.parametrize(
    "full_text,expected",
    [
        ("<think>suy luận dài</think>Câu trả lời cuối.", "Câu trả lời cuối."),
        ("A<think>b</think>C<|channel>thought d<channel|>E", "ACE"),
        ("<THINK>hoa thường lẫn lộn</Think>OK", "OK"),
        ("Kết quả: a < b và giá < 50k.", "Kết quả: a < b và giá < 50k."),
    ],
)
def test_redacted_thinking_buffer_char_by_char(full_text: str, expected: str) -> None:
    #//- kiểm tra cắt nhỏ từng ký tự một để chắc chắn tag mở/đóng bị xé lẻ vẫn lọc sạch
    assert _stream_chunks(list(full_text)) == expected


def test_redacted_thinking_buffer_split_across_arbitrary_chunks() -> None:
    #//- mô phỏng trường hợp tag mở và tag đóng bị cắt ngang giữa 2-3 chunk sse
    chunks = ["Xin ", "chào. <th", "ink>nội dung bí ", "mật</thi", "nk> Hoàn tất!"]
    assert _stream_chunks(chunks) == "Xin chào.  Hoàn tất!"


def test_redacted_thinking_buffer_drops_unclosed_thinking_block() -> None:
    #//- nếu llm bị ngắt trước khi đóng tag suy luận thì flush phải bỏ sạch phần bên trong
    chunks = ["Bắt đầu. ", "<think>nội dung nhạy cảm chưa đóng"]
    assert _stream_chunks(chunks) == "Bắt đầu. "

    chunks_channel = ["OK. ", "<|channel>thought chưa kết thúc"]
    assert _stream_chunks(chunks_channel) == "OK. "


def test_clean_voice_stream_seg_removes_markdown_and_urls() -> None:
    #//- đảm bảo bóc markdown, link, url trần, bullet nhưng giữ nguyên tiếng việt có dấu
    raw = (
        "## **Thông báo**\n"
        "- Xem chi tiết tại [trang chủ](https://example.com/a).\n"
        "> Link gốc: https://example.com/raw\n"
        "Cảm ơn `anh` rất nhiều!"
    )
    cleaned = clean_voice_stream_seg(raw)
    assert cleaned == "Thông báo Xem chi tiết tại trang chủ. Link gốc: Cảm ơn anh rất nhiều!"
    assert "**" not in cleaned
    assert "https://" not in cleaned
    assert "##" not in cleaned


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("<thinking>ẩn</thinking>OK", "OK"),
        ("<thought>ẩn</thought>OK", "OK"),
        ("<reasoning>ẩn</reasoning>OK", "OK"),
        ("<reason>ẩn</reason>OK", "OK"),
        ("<redacted_thinking>ẩn</redacted_thinking>OK", "OK"),
        ("<|begin_of_thought|>ẩn<|end_of_thought|>OK", "OK"),
        ("<｜begin▁of▁thinking｜>suy luận deepseek<｜end▁of▁thinking｜>Trả lời", "Trả lời"),
        ('<tool_call>{"name":"x"}</tool_call>Xong', "Xong"),
        ('<tool_calls>[]</tool_calls>Xong', "Xong"),
        ('<tool_calling>abc</tool_calling>Xong', "Xong"),
        ('<function_call>{"name":"f"}</function_call>Xong', "Xong"),
        ('<function_calls>[]</function_calls>Xong', "Xong"),
    ],
)
def test_redacted_thinking_buffer_extended_tags_and_tool_tags_streaming(raw: str, expected: str) -> None:
    #//- kiểm tra toàn bộ cặp tag suy luận mở rộng (gồm deepseek full-width) và tool tag lọt ra text
    assert strip_thinking_tags(raw) == expected
    assert _stream_chunks(list(raw)) == expected


def test_redacted_thinking_buffer_strips_orphan_junk_tags_across_chunks() -> None:
    #//- orphan tag bị cắt ngang giữa nhiều chunk vẫn bị loại bỏ sạch khi ở chế độ thường
    samples = [
        (["Chào ", "<|channel|>ana", "lysis", " anh!"], "Chào  anh!"),
        (["A", "<cha", "nnel|>", "B"], "AB"),
        (["A", "<|tho", "ught>", "B"], "AB"),
        (["A", "</th", "ink>", "B"], "AB"),
        (["A", "</thou", "ght>", "B"], "AB"),
        (["A", "</think", "ing>", "B"], "AB"),
        (["A", "<|chan", "nel|>", "B"], "AB"),
    ]
    for chunks, expected in samples:
        assert _stream_chunks(chunks) == expected
