import re
from typing import List, Optional
from loguru import logger
from core.config import settings
from normalizer.generator_agent import GeneratorAgent
from normalizer.verifier_agent import VerifierAgent


class HybridEngine:
    #//- bộ điều phối cỗ máy chuẩn hóa lai dual-agent kết hợp fallback rule-based an toàn
    def __init__(self):
        self.generator = GeneratorAgent()
        self.verifier = VerifierAgent()

    @staticmethod
    def sanitize_delimiter(text: str) -> str:
        #//- vệ sinh các ký tự ### trôi nổi trong thân đoạn văn tránh làm rách chunk ragflow
        lines = text.split("\n")
        cleaned_lines = []
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("###"):
                cleaned_lines.append(line)
            else:
                cleaned_lines.append(line.replace("###", "**"))
        return "\n".join(cleaned_lines)

    @staticmethod
    def enforce_chunk_guard(markdown_content: str, max_chars: Optional[int] = None) -> str:
        #//- bộ đệm bảo vệ kích thước chunk: chia nhỏ an toàn các đoạn vượt ngưỡng max_chars (mặc định lấy từ settings)
        threshold = max_chars or getattr(settings, "CHUNK_GUARD_MAX_CHARS", 1500)
        raw_blocks = re.split(r"(?=\n###\s+|^###\s+)", markdown_content)
        guarded_blocks: List[str] = []

        for block in raw_blocks:
            block_s = block.strip()
            if not block_s:
                continue

            if not block_s.startswith("###"):
                block_s = f"### [Nội dung]\n{block_s}"

            if len(block_s) <= threshold:
                guarded_blocks.append(block_s)
                continue

            lines = block_s.split("\n")
            header = lines[0]
            body = "\n".join(lines[1:]).strip()

            paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
            if not paragraphs:
                paragraphs = [body]

            sub_chunk: List[str] = []
            sub_len = 0
            part_idx = 1

            for p in paragraphs:
                p_len = len(p)
                if sub_len + p_len > threshold and sub_chunk:
                    guarded_blocks.append(
                        f"{header} (Phần {part_idx})\n" + "\n\n".join(sub_chunk)
                    )
                    sub_chunk = [p]
                    sub_len = p_len
                    part_idx += 1
                else:
                    sub_chunk.append(p)
                    sub_len += p_len + 2

            if sub_chunk:
                suffix = f" (Phần {part_idx})" if part_idx > 1 else ""
                guarded_blocks.append(f"{header}{suffix}\n" + "\n\n".join(sub_chunk))

        return "\n\n".join(guarded_blocks)

    async def normalize(self, raw_markdown: str, filename: str) -> str:
        #//- 1. nếu văn bản ngắn thì chuyển thẳng sang rule-based không tốn token llm
        clean_text = raw_markdown.strip()
        if len(clean_text) < 100:
            return self.rule_based_fallback(clean_text, filename)

        #//- 2. kiểm tra smart bypass: nếu tài liệu đã có cấu trúc phân đoạn ### chất lượng cao
        clean_text = self.sanitize_delimiter(clean_text)
        existing_chunks = [
            b.strip()
            for b in re.split(r"(?=\n###\s+|^###\s+)", clean_text)
            if b.strip().startswith("###")
        ]

        #//- nếu tài liệu đã có cấu trúc phân đoạn chuẩn ### (từ 2 khối ### trở lên), kích hoạt smart bypass và bảo toàn 100% nguyên bản
        if len(existing_chunks) >= 2:
            logger.info(
                f"[HYBRID_ENGINE] Tài liệu '{filename}' đã có sẵn {len(existing_chunks)} chunks chuẩn cấu trúc. Kích hoạt Smart Bypass (0 token LLM, giữ nguyên vẹn 100% không cắt nhỏ)."
            )
            return clean_text

        #//- 3. trường hợp văn bản phi cấu trúc cần llm chuẩn hóa
        try:
            draft = await self.generator.generate_chunks(clean_text, filename)
            audit = await self.verifier.verify(clean_text, draft)
            if audit.get("passed") is True and "###" in draft:
                logger.info(f"[DUAL-AGENT] Tài liệu '{filename}' vượt qua kiểm định Verifier thành công.")
                return self.enforce_chunk_guard(draft, max_chars=1500)
            else:
                reason = audit.get("reason", "Không xác định")
                logger.warning(f"[DUAL-AGENT] Verifier từ chối bản nháp của '{filename}' ({reason}). Kích hoạt Fallback.")
        except Exception as e:
            logger.warning(f"[DUAL-AGENT] Lỗi trong quá trình xử lý Dual-Agent cho '{filename}': {e}. Kích hoạt Fallback.")

        #//- 4. bước 4: fallback an toàn tuyệt đối bảo toàn 100% dữ liệu gốc
        return self.rule_based_fallback(clean_text, filename)

    def rule_based_fallback(self, raw_markdown: str, filename: str) -> str:
        #//- gắn thẻ ### dựa trên heading có sẵn của markitdown để rải phân đoạn
        lines = raw_markdown.split("\n")
        res = []
        has_chunk = False
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("# ") or stripped.startswith("## "):
                title = stripped.lstrip("#").strip()
                res.append(f"\n### [{title} - {filename}]\n")
                has_chunk = True
            elif stripped.startswith("### "):
                res.append(line)
                has_chunk = True
            else:
                res.append(line)

        #//- nếu không có bất kỳ heading nào thì bọc và chia nhỏ theo chunk guard
        if not has_chunk:
            base_content = f"### [Nội dung tài liệu - {filename}]\n" + "\n".join(res)
            return self.enforce_chunk_guard(base_content, max_chars=1200)

        result = "\n".join(res)
        return self.enforce_chunk_guard(result, max_chars=1500)
