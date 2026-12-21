#//- lọc nội dung suy luận nội bộ theo thời gian thực và làm sạch văn bản cho luồng voice/tts
import re

#//- danh sách cặp tag suy luận (mở, đóng) cần loại bỏ trước khi trả ra client
_THINK_TAG_PAIRS: tuple[tuple[str, str], ...] = (
    ("<think>", "</think>"),
    ("<|channel>thought", "<channel|>"),
)

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_RAW_URL_RE = re.compile(r"https?://\S+")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+", re.MULTILINE)
_BLOCKQUOTE_RE = re.compile(r"^\s*>\s?", re.MULTILINE)
_BULLET_RE = re.compile(r"^\s*(?:[-*+•]|\d+\.)\s+", re.MULTILINE)
_CODE_FENCE_RE = re.compile(r"```[\w-]*")
_INLINE_FORMAT_RE = re.compile(r"(\*\*|__|\*|_|~~|`)")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_MULTI_NEWLINE_RE = re.compile(r"\n{2,}")


def _longest_suffix_prefix_len(text: str, targets: tuple[str, ...]) -> int:
    #//- tìm độ dài hậu tố dài nhất của text đang khớp tiền tố của bất kỳ tag nào
    best = 0
    lowered = text.lower()
    for target in targets:
        target_lower = target.lower()
        max_check = min(len(lowered), len(target_lower) - 1)
        for length in range(max_check, best, -1):
            if lowered.endswith(target_lower[:length]):
                best = length
                break
    return best


class RedactedThinkingBuffer:
    #//- state machine lọc các khối suy luận bị cắt ngang qua nhiều chunk stream
    def __init__(self, tag_pairs: tuple[tuple[str, str], ...] = _THINK_TAG_PAIRS) -> None:
        #//- lưu cấu hình cặp tag và trạng thái buffer nội bộ
        self._tag_pairs = tag_pairs
        self._open_tags = tuple(pair[0] for pair in tag_pairs)
        self._buffer = ""
        self._active_close_tag: str | None = None

    def reset(self) -> None:
        #//- đưa buffer về trạng thái sạch ban đầu
        self._buffer = ""
        self._active_close_tag = None

    def feed(self, chunk: str) -> str:
        #//- nhận 1 mảnh text stream và trả về ngay phần văn bản an toàn đã lọc suy luận
        if not chunk:
            return ""
        self._buffer += chunk
        output_parts: list[str] = []

        while self._buffer:
            if self._active_close_tag is None:
                lowered = self._buffer.lower()
                found_idx = -1
                matched_open = ""
                matched_close = ""

                for open_tag, close_tag in self._tag_pairs:
                    idx = lowered.find(open_tag.lower())
                    if idx != -1 and (found_idx == -1 or idx < found_idx):
                        found_idx = idx
                        matched_open = open_tag
                        matched_close = close_tag

                if found_idx != -1:
                    if found_idx > 0:
                        output_parts.append(self._buffer[:found_idx])
                    self._buffer = self._buffer[found_idx + len(matched_open) :]
                    self._active_close_tag = matched_close
                    continue

                #//- giữ lại phần đuôi nếu đang khớp tiền tố của tag mở để chờ chunk kế tiếp
                hold_len = _longest_suffix_prefix_len(self._buffer, self._open_tags)
                if hold_len > 0:
                    emit = self._buffer[:-hold_len]
                    if emit:
                        output_parts.append(emit)
                    self._buffer = self._buffer[-hold_len:]
                else:
                    output_parts.append(self._buffer)
                    self._buffer = ""
                break

            close_lower = self._active_close_tag.lower()
            close_idx = self._buffer.lower().find(close_lower)
            if close_idx != -1:
                #//- bỏ toàn bộ nội dung suy luận và quay về trạng thái văn bản thường
                self._buffer = self._buffer[close_idx + len(self._active_close_tag) :]
                self._active_close_tag = None
                continue

            #//- đang ở trong block suy luận nên bỏ phần trước và chỉ giữ tiền tố nghi ngờ là tag đóng
            hold_len = _longest_suffix_prefix_len(self._buffer, (self._active_close_tag,))
            self._buffer = self._buffer[-hold_len:] if hold_len > 0 else ""
            break

        return "".join(output_parts)

    def flush(self) -> str:
        #//- kết thúc stream: nếu đang trong block suy luận chưa đóng thì bỏ sạch để tránh rò rỉ
        if self._active_close_tag is not None:
            self.reset()
            return ""
        remaining = self._buffer
        self.reset()
        return remaining


def strip_thinking_tags(text: str) -> str:
    #//- lọc thinking cho luồng đồng bộ bằng chính RedactedThinkingBuffer để đảm bảo 1 nguồn chân lý
    if not text:
        return ""
    redactor = RedactedThinkingBuffer()
    return redactor.feed(text) + redactor.flush()


def clean_voice_stream_seg(text: str) -> str:
    #//- làm sạch markdown, link, bullet và khoảng trắng thừa để đọc tts tự nhiên hơn
    if not text:
        return ""
    cleaned = _MD_LINK_RE.sub(r"\1", text)
    cleaned = _RAW_URL_RE.sub("", cleaned)
    cleaned = _CODE_FENCE_RE.sub("", cleaned)
    cleaned = _HEADING_RE.sub("", cleaned)
    cleaned = _BLOCKQUOTE_RE.sub("", cleaned)
    cleaned = _BULLET_RE.sub("", cleaned)
    cleaned = _INLINE_FORMAT_RE.sub("", cleaned)
    cleaned = _MULTI_NEWLINE_RE.sub(" ", cleaned)
    cleaned = cleaned.replace("\n", " ")
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned)
    return cleaned.strip()
