import re
import httpx
from loguru import logger
from core.config import settings
from core.llm_client import call_chat_completion, get_llm_candidates, has_valid_llm_config

#//- chỉ thị chuyên sâu cho AI chuẩn hóa tri thức doanh nghiệp sang định dạng RAG tự chứa
SYSTEM_PROMPT = """Bạn là AI chuyên gia chuẩn hóa tri thức doanh nghiệp phục vụ hệ thống RAG (Retrieval-Augmented Generation).
Nhiệm vụ: Chuyển đổi toàn bộ văn bản được cung cấp (chứa bảng biểu markdown, callout box, câu hỏi đáp lộn xộn) thành các ĐƠN VỊ TRI THỨC TỰ CHỨA (Self-Contained Knowledge Units).

QUY TẮC BẮT BUỘC:
1. Mỗi đơn vị tri thức BẮT BUỘC nằm trên đúng 1 dòng hoặc 1 đoạn duy nhất, mở đầu bằng tiền tố phân đoạn:
   ### [Tên chủ đề / Tình huống nghiệp vụ / Khái niệm]: [Nội dung giải thích đầy đủ ngữ cảnh]
2. Nếu là nội dung Hỏi - Đáp (Q&A):
   BẮT BUỘC gom trọn vẹn cả: Câu hỏi thường gặp của khách hàng + Hướng dẫn giải đáp chuẩn của CSKH + Chi tiết kỹ thuật & Quy trình xử lý (nếu có) vào chung 1 khối `###`.
   Ví dụ định dạng:
   ### [Tên tình huống]: Câu hỏi thường gặp: ... || Hướng dẫn giải đáp chuẩn: ... || Cơ chế kỹ thuật & Quy trình: ...
3. Nếu là Bảng biểu (Tables):
   TUYỆT ĐỐI KHÔNG GIỮ NGUYÊN cú pháp bảng markdown `| | |`. Phải diễn giải từng dòng của bảng thành một câu/đoạn hoàn chỉnh có đầy đủ chủ ngữ, điều kiện, bộ phận phụ trách và chính sách.
   Ví dụ định dạng:
   ### Chính sách [Tên chính sách]: Phụ trách: ... || Hướng dẫn xử lý: ...
4. Nguyên tắc Tự Chứa (Self-Contained):
   Mỗi khối `###` phải đứng độc lập, không dùng đại từ tham chiếu mơ hồ ('ở trên', 'sau đây', 'nó'). Người đọc chỉ cần đọc riêng khối đó là hiểu 100% vấn đề.
5. Bảo toàn 100% sự thật:
   Giữ nguyên 100% số liệu, tên riêng, thời hạn, ngày tháng. Tuyệt đối không bịa đặt.
Chỉ trả về danh sách các khối `###`, phân cách nhau bằng một dòng trống. Không chào hỏi, không thêm giải thích."""


class GeneratorAgent:
    #//- agent 1: contextual generator chia cửa sổ và chuẩn hóa tri thức đa định dạng
    def __init__(self):
        candidates = get_llm_candidates()
        first = candidates[0] if candidates else {}
        self.api_key = first.get("api_key", "") or settings.DEEPSEEK_API_KEY
        self.base_url = first.get("base_url", "") or settings.DEEPSEEK_BASE_URL.rstrip("/")
        self.model = first.get("model", "") or settings.DEEPSEEK_MODEL

    def _split_into_sections(self, text: str, max_chars: int = 7500) -> list[str]:
        #//- chia nhỏ văn bản dài thành các cửa sổ ngữ cảnh theo đoạn văn để không làm đứt ý
        paragraphs = text.split("\n\n")
        sections: list[str] = []
        current_sec: list[str] = []
        current_len = 0

        for p in paragraphs:
            p_len = len(p)
            if current_len + p_len > max_chars and current_sec:
                sections.append("\n\n".join(current_sec))
                current_sec = [p]
                current_len = p_len
            else:
                current_sec.append(p)
                current_len += p_len + 2

        if current_sec:
            sections.append("\n\n".join(current_sec))
        return sections

    async def _process_section(
        self, client: httpx.AsyncClient, sec: str, sec_idx: int, total_secs: int
    ) -> list[str]:
        #//- gửi từng cửa sổ ngữ cảnh tới llm động để trích xuất các khối ###
        try:
            res_data = await call_chat_completion(
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": f"Phần văn bản {sec_idx + 1}/{total_secs}:\n\n{sec}"},
                ],
                temperature=0.1,
                timeout=60.0,
                caller="knowledge_generator",
                client=client,
            )
            content = res_data.get("content", "")

            #//- tách các khối tri thức bắt đầu bằng tiền tố ### mà không làm rơi các dòng con bên dưới
            raw_blocks = re.split(r"(?=\n###\s+|^###\s+)", content)
            chunks = []
            for b in raw_blocks:
                b_s = b.strip()
                if b_s.startswith("###"):
                    chunks.append(b_s)
            return chunks
        except Exception as e:
            logger.error(f"[GENERATOR] Lỗi xử lý section {sec_idx + 1}: {e}")
            return []

    async def generate_chunks(self, raw_markdown: str, filename: str) -> str:
        #//- gọi llm động chuẩn hóa toàn bộ văn bản thông qua cửa sổ trượt
        if not has_valid_llm_config() and not self.api_key:
            raise ValueError("Chưa cấu hình API Key hợp lệ cho Fansipan hoặc DeepSeek.")

        sections = self._split_into_sections(raw_markdown, max_chars=7500)
        logger.info(
            f"[GENERATOR] Tài liệu '{filename}' ({len(raw_markdown)} ký tự) được chia thành {len(sections)} sections để AI chuẩn hóa."
        )

        all_chunks: list[str] = []
        async with httpx.AsyncClient() as client:
            for idx, sec in enumerate(sections):
                logger.info(f"[GENERATOR] Đang chuẩn hóa section {idx + 1}/{len(sections)}...")
                section_chunks = await self._process_section(client, sec, idx, len(sections))
                all_chunks.extend(section_chunks)

        if not all_chunks:
            logger.warning(f"[GENERATOR] Không trích xuất được chunk nào từ AI cho '{filename}'.")
            return ""

        result = "\n\n".join(all_chunks)
        logger.info(f"[GENERATOR] AI đã chuẩn hóa thành công {len(all_chunks)} chunks hợp lệ cho '{filename}'.")
        return result
