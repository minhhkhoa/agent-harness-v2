import json
import re
from loguru import logger
from core.config import settings
from core.llm_client import call_chat_completion, get_llm_candidates, has_valid_llm_config


class VerifierAgent:
    #//- agent 2: verifier guardrail kiểm định tính toàn vẹn số liệu và cú pháp delimiter
    def __init__(self):
        candidates = get_llm_candidates()
        first = candidates[0] if candidates else {}
        self.api_key = first.get("api_key", "") or settings.DEEPSEEK_API_KEY
        self.base_url = first.get("base_url", "") or settings.DEEPSEEK_BASE_URL.rstrip("/")
        self.model = first.get("model", "") or settings.DEEPSEEK_MODEL

    def _extract_numbers(self, text: str) -> set:
        #//- trích xuất các con số có ý nghĩa (>= 2 chữ số hoặc có ký hiệu tiền tệ) để bảo toàn
        found = re.findall(r"\b\d+[\.,]?\d*\b", text)
        return {n.replace(",", "").replace(".", "") for n in found if len(n) >= 2}

    async def verify(self, raw_markdown: str, generated_markdown: str) -> dict:
        #//- kiểm tra cú pháp tối thiểu: phải có tiền tố ###
        if "###" not in generated_markdown:
            return {
                "passed": False,
                "reason": "Bản chuẩn hóa thiếu tiền tố phân đoạn '###'.",
            }

        #//- kiểm tra bảo toàn số học cơ bản: các con số lớn ở bản gốc phải có mặt ở bản chuẩn hóa
        raw_nums = self._extract_numbers(raw_markdown)
        gen_nums = self._extract_numbers(generated_markdown)
        missing_nums = raw_nums - gen_nums
        if len(missing_nums) > 0 and len(raw_nums) > 0:
            #//- nếu tỷ lệ mất số > 30% thì cảnh báo vi phạm
            loss_ratio = len(missing_nums) / len(raw_nums)
            if loss_ratio > 0.3:
                return {
                    "passed": False,
                    "reason": f"Phát hiện mất mát số liệu quan trọng ({missing_nums}).",
                }

        #//- nếu không có api key thì cho qua bước kiểm tra llm nếu các bước trên đạt
        if not has_valid_llm_config() and not self.api_key:
            return {
                "passed": True,
                "reason": "Kiểm định regex cơ bản đạt (Bỏ qua LLM vì thiếu API key).",
            }

        #//- gọi llm động làm auditor kiểm định chuyên sâu
        prompt = (
            "Bạn là Quality Guardrail Auditor kiểm định dữ liệu RAG doanh nghiệp.\n"
            "So khớp giữa [VĂN BẢN GỐC] và [VĂN BẢN CHUẨN HÓA] và kiểm tra 3 điều kiện:\n"
            "1. Các con số, giá tiền, ngày tháng ở bản gốc có bị thay đổi/sai lệch không?\n"
            "2. Có thông tin/dịch vụ nào bị bịa đặt thêm ngoài văn bản gốc không?\n"
            "3. Các khối có bắt đầu bằng tiền tố '### [...]' hợp lệ không?\n"
            'Trả về DUY NHẤT một chuỗi JSON chuẩn: {"passed": true/false, "reason": "lý do ngắn gọn"}'
        )

        try:
            res_data = await call_chat_completion(
                messages=[
                    {"role": "system", "content": prompt},
                    {
                        "role": "user",
                        "content": f"[VĂN BẢN GỐC]:\n{raw_markdown[:6000]}\n\n[VĂN BẢN CHUẨN HÓA]:\n{generated_markdown[:6000]}",
                    },
                ],
                temperature=0.0,
                timeout=20.0,
                caller="knowledge_verifier",
            )
            text = res_data.get("content", "")
            start = text.find("{")
            end = text.rfind("}") + 1
            if start != -1 and end > start:
                return json.loads(text[start:end])
        except Exception as e:
            logger.warning(
                f"[VERIFIER] Lỗi gọi LLM Verifier ({e}), tạm thời chấp thuận theo regex."
            )

        #//- nếu llm gặp lỗi nhưng regex đạt thì chấp nhận
        return {"passed": True, "reason": "Chấp thuận theo kiểm định Regex."}
