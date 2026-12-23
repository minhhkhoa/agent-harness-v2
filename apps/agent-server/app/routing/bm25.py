#//- bộ trích xuất từ vựng động từ metadata tool và chỉ mục bm25 thuần python siêu nhẹ
import math
from collections import Counter
from typing import Any

from app.routing.schemas import ToolScore
from app.routing.text_utils import tokenize
from app.tools.contract import ToolContract


def _schema_text(schema: dict[str, Any] | None) -> str:
    #//- gom tên tham số và mô tả trong input_schema để làm giàu từ vựng tool (không hardcode nghiệp vụ)
    if not schema or not isinstance(schema, dict):
        return ""
    parts: list[str] = []
    props = schema.get("properties")
    if isinstance(props, dict):
        for prop_name, prop_meta in props.items():
            parts.append(str(prop_name))
            if isinstance(prop_meta, dict) and prop_meta.get("description"):
                parts.append(str(prop_meta["description"]))
    return " ".join(parts)


def _tool_document_text(tool: ToolContract) -> str:
    #//- tạo chuỗi văn bản đại diện cho 1 tool từ id, tên, mô tả, metadata aliases/keywords và schema
    parts: list[str] = [tool.resolved_id, tool.name, tool.description, _schema_text(tool.input_schema)]
    extra = tool.metadata or {}
    for key in ("keywords", "aliases", "tags", "display_name"):
        val = extra.get(key)
        if isinstance(val, str):
            parts.append(val)
        elif isinstance(val, list):
            parts.extend(str(item) for item in val if item)
    return " ".join(part for part in parts if part)


def extract_tool_vocab(
    tools: list[ToolContract],
    *,
    do_strip_accents: bool = True,
) -> set[str]:
    #//- trích tập từ vựng động của đúng danh sách tool thuộc (project_code, tenant_id) hiện tại
    vocab: set[str] = set()
    for tool in tools:
        if not tool.is_active:
            continue
        vocab.update(tokenize(_tool_document_text(tool), do_strip_accents=do_strip_accents))
    return vocab


class BM25ToolIndex:
    #//- chỉ mục okapi bm25 thuần python giúp xếp hạng tool liên quan trong dưới 1ms
    def __init__(
        self,
        tools: list[ToolContract],
        *,
        do_strip_accents: bool = True,
        k1: float = 1.5,
        b: float = 0.5,
    ) -> None:
        self._do_strip_accents = do_strip_accents
        self._k1 = k1
        self._b = b
        self._tools: list[ToolContract] = [t for t in tools if t.is_active]
        self._doc_tokens: list[list[str]] = [
            tokenize(_tool_document_text(t), do_strip_accents=do_strip_accents) for t in self._tools
        ]
        self._doc_counters: list[Counter[str]] = [Counter(tokens) for tokens in self._doc_tokens]
        self._doc_lens: list[int] = [len(tokens) for tokens in self._doc_tokens]
        self._avgdl: float = (sum(self._doc_lens) / len(self._doc_lens)) if self._doc_lens else 0.0

        #//- tính idf cho toàn bộ từ vựng trong tập tool hiện tại
        df: Counter[str] = Counter()
        for counter in self._doc_counters:
            for term in counter:
                df[term] += 1
        n_docs = len(self._tools)
        self._idf: dict[str, float] = {
            term: math.log(1.0 + (n_docs - freq + 0.5) / (freq + 0.5))
            for term, freq in df.items()
        }

    @property
    def vocab(self) -> set[str]:
        #//- trả về toàn bộ từ vựng đang được lập chỉ mục
        return set(self._idf.keys())

    def score(self, query: str, *, top_k: int = 5) -> list[ToolScore]:
        #//- chấm điểm bm25 giữa câu truy vấn và danh sách tool, chỉ trả về tool có điểm dương
        if not self._tools or not query or not query.strip():
            return []
        q_tokens = tokenize(query, do_strip_accents=self._do_strip_accents)
        if not q_tokens:
            return []
        unique_q = list(dict.fromkeys(q_tokens))

        scored: list[ToolScore] = []
        for idx, tool in enumerate(self._tools):
            counter = self._doc_counters[idx]
            dl = self._doc_lens[idx]
            if dl == 0:
                continue
            total = 0.0
            matched: list[str] = []
            for term in unique_q:
                tf = counter.get(term, 0)
                if tf <= 0:
                    continue
                idf = self._idf.get(term, 0.0)
                denom = tf + self._k1 * (1.0 - self._b + self._b * (dl / self._avgdl if self._avgdl > 0 else 1.0))
                total += idf * (tf * (self._k1 + 1.0)) / denom
                matched.append(term)
            if total > 0.0:
                scored.append(
                    ToolScore(
                        tool_name=tool.name,
                        tool_id=tool.resolved_id,
                        score=round(total, 4),
                        matched_terms=matched,
                    )
                )

        scored.sort(key=lambda item: item.score, reverse=True)
        return scored[:top_k] if top_k > 0 else scored
