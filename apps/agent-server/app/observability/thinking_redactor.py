#//- lọc nội dung suy luận nội bộ, tag tool lọt ra text, orphan tag và làm sạch văn bản voice/tts
import re

#//- danh sách cặp tag suy luận và tag gọi tool lọt ra text (mở, đóng) cần loại bỏ hoàn toàn
_THINK_TAG_PAIRS: tuple[tuple[str, str], ...] = (
    ("<think>", "</think>"),
    ("<|channel>thought", "<channel|>"),
    ("<thinking>", "</thinking>"),
    ("<thought>", "</thought>"),
    ("<reasoning>", "</reasoning>"),
    ("<reason>", "</reason>"),
    ("<redacted_thinking>", "</redacted_thinking>"),
    ("<|begin_of_thought|>", "<|end_of_thought|>"),
    ("<｜begin▁of▁thinking｜>", "<｜end▁of▁thinking｜>"),
    ("<tool_call>", "</tool_call>"),
    ("<tool_calls>", "</tool_calls>"),
    ("<tool_calling>", "</tool_calling>"),
    ("<function_call>", "</function_call>"),
    ("<function_calls>", "</function_calls>"),
)

#//- các tag rác mồ côi chỉ loại bỏ khi không nằm trong khối suy luận (sắp xếp dài trước để khớp tham lam)
ORPHAN_JUNK_TAGS: tuple[str, ...] = (
    "<|channel|>analysis",
    "<|channel|>",
    "<channel|>",
    "<|thought>",
    "</thinking>",
    "</thought>",
    "</think>",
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
    #//- state machine lọc các khối suy luận, tag tool và orphan tag bị cắt ngang qua nhiều chunk stream
    def __init__(
        self,
        tag_pairs: tuple[tuple[str, str], ...] = _THINK_TAG_PAIRS,
        orphan_tags: tuple[str, ...] = ORPHAN_JUNK_TAGS,
    ) -> None:
        #//- lưu cấu hình cặp tag, orphan tag và trạng thái buffer nội bộ
        self._tag_pairs = tag_pairs
        self._open_tags = tuple(pair[0] for pair in tag_pairs)
        self._orphan_tags = tuple(sorted(orphan_tags, key=len, reverse=True))
        self._normal_watch_tags = self._open_tags + self._orphan_tags
        self._buffer = ""
        self._active_close_tag: str | None = None

    def reset(self) -> None:
        #//- đưa buffer về trạng thái sạch ban đầu
        self._buffer = ""
        self._active_close_tag = None

    def feed(self, chunk: str) -> str:
        #//- nhận 1 mảnh text stream và trả về ngay phần văn bản an toàn đã lọc suy luận/rác
        if not chunk:
            return ""
        self._buffer += chunk
        output_parts: list[str] = []

        while self._buffer:
            if self._active_close_tag is None:
                lowered = self._buffer.lower()
                best_idx = -1
                best_len = 0
                best_open = ""
                best_close: str | None = None

                #//- tìm tag mở xuất hiện sớm nhất (cùng vị trí ưu tiên tag dài hơn)
                for open_tag, close_tag in self._tag_pairs:
                    idx = lowered.find(open_tag.lower())
                    if idx != -1 and (
                        best_idx == -1 or idx < best_idx or (idx == best_idx and len(open_tag) > best_len)
                    ):
                        best_idx = idx
                        best_len = len(open_tag)
                        best_open = open_tag
                        best_close = close_tag

                #//- kiểm tra các orphan tag xuất hiện ở chế độ thường (cùng vị trí ưu tiên tag dài hơn)
                for orphan in self._orphan_tags:
                    idx = lowered.find(orphan.lower())
                    if idx != -1 and (
                        best_idx == -1 or idx < best_idx or (idx == best_idx and len(orphan) > best_len)
                    ):
                        best_idx = idx
                        best_len = len(orphan)
                        best_open = orphan
                        best_close = None

                if best_idx != -1:
                    #//- nếu đoạn từ best_idx đang là tiền tố của 1 tag dài hơn thì chờ thêm chunk mới
                    tail_lower = lowered[best_idx:]
                    if any(
                        len(tag) > len(tail_lower) and tag.lower().startswith(tail_lower)
                        for tag in self._normal_watch_tags
                    ):
                        if best_idx > 0:
                            output_parts.append(self._buffer[:best_idx])
                            self._buffer = self._buffer[best_idx:]
                        break

                    if best_idx > 0:
                        output_parts.append(self._buffer[:best_idx])
                    self._buffer = self._buffer[best_idx + len(best_open) :]
                    if best_close is not None:
                        self._active_close_tag = best_close
                    continue

                #//- giữ lại phần đuôi nếu đang khớp tiền tố của tag mở hoặc orphan tag để chờ chunk kế tiếp
                hold_len = _longest_suffix_prefix_len(self._buffer, self._normal_watch_tags)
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
                #//- bỏ toàn bộ nội dung suy luận/tool và quay về trạng thái văn bản thường
                self._buffer = self._buffer[close_idx + len(self._active_close_tag) :]
                self._active_close_tag = None
                continue

            #//- đang ở trong block bị ẩn nên bỏ phần trước và chỉ giữ tiền tố nghi ngờ là tag đóng
            hold_len = _longest_suffix_prefix_len(self._buffer, (self._active_close_tag,))
            self._buffer = self._buffer[-hold_len:] if hold_len > 0 else ""
            break

        return "".join(output_parts)

    def flush(self) -> str:
        #//- kết thúc stream: bỏ sạch block chưa đóng và quét nốt orphan tag còn sót ở đuôi buffer
        if self._active_close_tag is not None:
            self.reset()
            return ""
        remaining = self._buffer
        self.reset()
        if not remaining:
            return ""
        lowered = remaining.lower()
        for orphan in self._orphan_tags:
            orphan_lower = orphan.lower()
            idx = lowered.find(orphan_lower)
            while idx != -1:
                remaining = remaining[:idx] + remaining[idx + len(orphan) :]
                lowered = remaining.lower()
                idx = lowered.find(orphan_lower)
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
