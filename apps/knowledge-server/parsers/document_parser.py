import csv
import datetime
import io
import json
import os
import re
from typing import Optional, List, Any
import charset_normalizer
import docx
import httpx
import openpyxl
from markitdown import MarkItDown
from loguru import logger
from core.config import settings

# //- danh sách các đuôi file được hỗ trợ bóc tách sang markdown
SUPPORTED_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".xlsx",
    ".xls",
    ".pptx",
    ".csv",
    ".txt",
    ".md",
    ".html",
    ".htm",
}

# //- danh sách từ khóa phát hiện style heading trên word đa ngôn ngữ (anh, việt, pháp, đức, tây ban nha...)
HEADING_STYLE_KEYWORDS = ("heading", "tiêu đề", "tựa đề", "titre", "überschrift", "encabezado", "title")

# //- biểu thức chính quy phát hiện tiêu đề phân đoạn cấu trúc đa ngôn ngữ: Điều, Chương, Phần, Mục, Khoản, Chapter, Section, Article...
STRUCTURAL_HEADING_REGEX = re.compile(
    r"^(điều|chương|phần|mục|khoản|bài|phụ\s*lục|tiểu\s*mục|chapter|section|part|article|clause|appendix|topic)\s+([ivxlcdm\d]+|[a-zA-Z]|\d+(\.\d+)*)",
    re.IGNORECASE,
)
LEGAL_CLAUSE_REGEX = STRUCTURAL_HEADING_REGEX

# //- biểu thức chính quy phát hiện tiêu đề đánh số thứ tự đa cấp: 1., 1.1, 1.2.3, I., II., A., B.
NUMBERED_HEADING_REGEX = re.compile(
    r"^(\d+(\.\d+)*|[ivxlcdm]+|[a-z])[\.\)\-]\s+",
    re.IGNORECASE,
)
LIST_PREFIX_REGEX = NUMBERED_HEADING_REGEX

# //- biểu thức chính quy phát hiện tiểu mục số la mã dạng I.1, II.3, VII.1 (hỗ trợ cả dấu chấm kết thúc số)
ROMAN_SUB_HEADING_REGEX = re.compile(r"^[ivxlcdm]+\.\d+(\.\d+)*\.?\s+", re.IGNORECASE)

# //- biểu thức chính quy phát hiện tiểu mục số dạng 1.1, 1.2, 2.3 (hỗ trợ cả dấu chấm kết thúc số)
NUMBERED_SUB_HEADING_REGEX = re.compile(r"^\d+\.\d+(\.\d+)*\.?\s+")

# //- biểu thức chính quy phát hiện danh sách gạch đầu dòng liệt kê thông thường
LIST_BULLET_REGEX = re.compile(r"^[\-\•\*\–\—\+\▸\⚠]\s+")


class DocumentParser:
    # //- lớp bao bọc bóc tách tài liệu đa định dạng kết hợp schema-level ai và parser xác định
    def __init__(self):
        # //- khởi tạo core engine markitdown cho pdf và tài liệu phức tạp
        self.md = MarkItDown()

    def is_supported(self, filename: str) -> bool:
        # //- kiểm tra xem phần mở rộng file có nằm trong danh mục hỗ trợ không
        ext = os.path.splitext(filename)[1].lower()
        return ext in SUPPORTED_EXTENSIONS

    @staticmethod
    def _format_cell_value(val: Any) -> str:
        # //- chuẩn hóa giá trị ô bảng biểu tránh float thừa hoặc ngày tháng khó đọc
        if val is None:
            return ""
        if isinstance(val, (datetime.datetime, datetime.date)):
            return val.strftime("%d/%m/%Y")
        if isinstance(val, float):
            if val.is_integer():
                return str(int(val))
            return f"{val:.4f}".rstrip("0").rstrip(".")
        if isinstance(val, bool):
            return "Có" if val else "Không"
        return str(val).strip()

    @staticmethod
    def _extract_best_label(row_items: List[str], fallback_label: str) -> str:
        # //- ưu tiên tìm cột chứa tên, tiêu đề dịch vụ hoặc sản phẩm làm nhãn
        if not row_items:
            return fallback_label

        # //- cấp độ 1: cột chứa "ten", "name", "title"
        p1 = [
            item
            for item in row_items
            if any(k in item.split(":", 1)[0].lower() for k in ("ten", "name", "title"))
        ]
        if p1:
            return p1[0].split(":", 1)[-1].strip()

        # //- cấp độ 2: cột chứa "dich_vu", "san_pham", "mon" nhưng không phải nhóm hoặc mã
        p2 = [
            item
            for item in row_items
            if any(
                k in item.split(":", 1)[0].lower()
                for k in ("dich_vu", "san_pham", "mon")
            )
            and not any(
                neg in item.split(":", 1)[0].lower()
                for neg in ("nhom", "ma", "loai", "id", "stt")
            )
        ]
        if p2:
            return p2[0].split(":", 1)[-1].strip()

        # //- cấp độ 3: cột đầu tiên không phải là id hoặc mã
        p3 = [
            item
            for item in row_items
            if not any(
                neg in item.split(":", 1)[0].lower()
                for neg in ("id", "ma_", "stt", "code")
            )
        ]
        if p3:
            return p3[0].split(":", 1)[-1].strip()

        return row_items[0].split(":", 1)[-1].strip() or fallback_label

    def _is_valid_ai_key(self, key: Optional[str]) -> bool:
        # //- kiểm tra xem key có hợp lệ và không phải chuỗi giữ chỗ không
        if not key:
            return False
        clean = key.strip().lower()
        if clean in {"", "dummy", "none"} or len(clean) <= 8:
            return False
        if clean.startswith("your_") or clean.endswith("_here") or "placeholder" in clean or "dummy" in clean:
            return False
        return True

    async def analyze_table_schema_with_ai(self, sample_rows: List[List[str]]) -> dict:
        # //- schema-level ai: phân tích 3-4 dòng đầu tiên nhận diện dòng header và cột thực thể chính
        from core.llm_client import call_chat_completion, has_valid_llm_config

        if not has_valid_llm_config() or len(sample_rows) < 2:
            return {"header_index": 0, "entity_col_index": None}

        sample_preview = "\n".join(
            [f"Dòng {i}: {row}" for i, row in enumerate(sample_rows[:4])]
        )
        prompt = f"""Dưới đây là vài dòng đầu tiên của một bảng dữ liệu (có thể bằng tiếng Anh, tiếng Việt, hoặc ngôn ngữ khác):
{sample_preview}

Hãy phân tích và trả về DUY NHẤT một chuỗi JSON chuẩn:
{{
  "header_index": <chỉ số dòng thực sự chứa tiêu đề các cột, bắt đầu từ 0>,
  "entity_col_index": <chỉ số cột chứa tên thực thể/sản phẩm/dịch vụ/nội dung chính để làm nhãn tìm kiếm, bỏ qua cột số thứ tự stt/id/mã/no>
}}"""

        try:
            res_data = await call_chat_completion(
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=100,
                timeout=8.0,
                caller="knowledge_table_schema",
            )
            text = res_data.get("content", "")
            start = text.find("{")
            end = text.rfind("}") + 1
            if start != -1 and end > start:
                parsed = json.loads(text[start:end])
                raw_col = parsed.get("entity_col_index")
                return {
                    "header_index": int(parsed.get("header_index", 0)),
                    "entity_col_index": int(raw_col) if raw_col is not None else None,
                }
        except Exception as e:
            logger.warning(
                f"[SCHEMA_AI] Lỗi phân tích lược đồ bảng qua AI ({e}), chuyển sang fallback luật tự nhiên."
            )

        return {"header_index": 0, "entity_col_index": None}

    async def _parse_excel_advanced(self, file_bytes: bytes, filename: str) -> str:
        # //- bóc tách excel chuyên sâu: unmerge ô, lọc sheet ẩn, schema-level ai & linearize theo dòng
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
        markdown_sections: List[str] = []

        for sheet_name in wb.sheetnames:
            sheet = wb[sheet_name]

            # //- bỏ qua các sheet bị ẩn của người dùng tránh rò rỉ dữ liệu nội bộ
            if getattr(sheet, "sheet_state", "visible") != "visible":
                logger.info(
                    f"[EXCEL_PARSER] Bỏ qua sheet ẩn '{sheet_name}' trong file '{filename}'."
                )
                continue

            # //- xử lý unmerge và điền bù giá trị của ô góc trên-trái vào toàn bộ vùng bị gộp
            for merge_range in list(sheet.merged_cells.ranges):
                min_col, min_row, max_col, max_row = merge_range.bounds
                top_left_value = sheet.cell(row=min_row, column=min_col).value
                sheet.unmerge_cells(str(merge_range))
                for row in range(min_row, max_row + 1):
                    for col in range(min_col, max_col + 1):
                        sheet.cell(row=row, column=col).value = top_left_value

            rows = list(sheet.iter_rows(values_only=True))
            if not rows:
                continue

            # //- chuẩn bị dữ liệu mẫu để schema-level ai nhận diện
            formatted_sample_rows: List[List[str]] = []
            for r in rows[:4]:
                formatted_sample_rows.append([self._format_cell_value(c) for c in r])

            schema = await self.analyze_table_schema_with_ai(formatted_sample_rows)
            header_idx = schema.get("header_index", 0)
            ai_entity_col = schema.get("entity_col_index")

            # //- nếu schema ai trả về 0 thì kiểm tra thêm dò tìm heuristic dòng header có >= 2 cột
            if header_idx == 0:
                for idx, row in enumerate(rows):
                    non_empty = [
                        self._format_cell_value(c)
                        for c in row
                        if c is not None and self._format_cell_value(c) != ""
                    ]
                    if len(non_empty) >= 2:
                        header_idx = idx
                        break

            headers = [
                self._format_cell_value(c) or f"Cột {i+1}"
                for i, c in enumerate(rows[header_idx])
            ]

            # //- biến từng dòng dữ liệu thành một khối chunk tự chứa độc lập
            for row_idx, row in enumerate(rows[header_idx + 1 :], start=header_idx + 2):
                row_items = []
                for col_idx, val in enumerate(row):
                    val_str = self._format_cell_value(val)
                    if val_str:
                        col_name = (
                            headers[col_idx]
                            if col_idx < len(headers)
                            else f"Cột {col_idx+1}"
                        )
                        row_items.append(f"{col_name}: {val_str}")

                if row_items:
                    # //- ưu tiên lấy giá trị tại cột thực thể mà ai đã phát hiện nếu hợp lệ
                    if (
                        ai_entity_col is not None
                        and 0 <= ai_entity_col < len(row)
                        and self._format_cell_value(row[ai_entity_col])
                    ):
                        label = self._format_cell_value(row[ai_entity_col])
                    else:
                        label = self._extract_best_label(row_items, f"Dòng {row_idx}")
                    chunk_str = f"### [{sheet_name} - {label}]\n" + " | ".join(
                        row_items
                    )
                    markdown_sections.append(chunk_str)

        return "\n\n".join(markdown_sections)

    async def _parse_csv_advanced(self, file_bytes: bytes, filename: str) -> str:
        # //- bóc tách file csv tự động nhận diện bảng mã và ký tự phân cách
        detected = charset_normalizer.detect(file_bytes[:2048])
        encoding = detected.get("encoding") or "utf-8"

        try:
            text = file_bytes.decode(encoding)
        except Exception:
            text = file_bytes.decode("utf-8", errors="replace")

        # //- tự động nhận diện ký tự phân cách bằng sniffer
        sample = text[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
            delimiter = dialect.delimiter
        except Exception:
            delimiter = ","

        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        rows = [row for row in reader if any(cell.strip() for cell in row)]
        if not rows:
            return ""

        # //- schema-level ai nhận diện dòng header và cột thực thể chính
        schema = await self.analyze_table_schema_with_ai(rows[:4])
        header_idx = schema.get("header_index", 0)
        ai_entity_col = schema.get("entity_col_index")

        if header_idx == 0:
            for idx, row in enumerate(rows):
                non_empty = [c.strip() for c in row if c.strip()]
                if len(non_empty) >= 2:
                    header_idx = idx
                    break

        headers = [c.strip() or f"Cột {i+1}" for i, c in enumerate(rows[header_idx])]
        doc_base = os.path.splitext(filename)[0]
        markdown_sections: List[str] = []

        for row_idx, row in enumerate(rows[header_idx + 1 :], start=header_idx + 2):
            row_items = []
            for col_idx, val in enumerate(row):
                val_s = val.strip()
                if val_s:
                    col_name = (
                        headers[col_idx]
                        if col_idx < len(headers)
                        else f"Cột {col_idx+1}"
                    )
                    row_items.append(f"{col_name}: {val_s}")

            if row_items:
                if (
                    ai_entity_col is not None
                    and 0 <= ai_entity_col < len(row)
                    and row[ai_entity_col].strip()
                ):
                    label = row[ai_entity_col].strip()
                else:
                    label = self._extract_best_label(row_items, f"Dòng {row_idx}")
                chunk_str = f"### [{doc_base} - {label}]\n" + " | ".join(row_items)
                markdown_sections.append(chunk_str)

        return "\n\n".join(markdown_sections)

    def _parse_docx_advanced(self, file_bytes: bytes, filename: str) -> str:
        # //- bóc tách word toàn diện theo thứ tự tuyến tính văn bản kết hợp ngăn xếp breadcrumb bảo toàn 100% dữ liệu
        from docx.text.paragraph import Paragraph
        from docx.table import Table

        doc = docx.Document(io.BytesIO(file_bytes))
        sections: List[str] = []
        doc_base = os.path.splitext(filename)[0]

        # //- ngăn xếp breadcrumb đa tầng: level 1 (phần/chương), level 2 (tiểu mục/mục lớn), level 3 (nhóm nhỏ)
        breadcrumbs = {1: doc_base, 2: "", 3: ""}
        current_body: List[str] = []

        def get_current_heading() -> str:
            # //- tổng hợp tiêu đề điều hướng breadcrumb từ các cấp đang kích hoạt
            parts = [breadcrumbs[1]]
            if breadcrumbs[2]:
                parts.append(breadcrumbs[2])
            if breadcrumbs[3]:
                parts.append(breadcrumbs[3])
            return " > ".join(parts)

        # //- regex nhận diện đầu mục danh sách đánh số hoặc điều khoản
        item_prefix_regex = re.compile(
            r"^(\d+[\.\)]|(\d+\.\d+)+|(điều|khoản|mục|câu\s*hỏi|câu|q&a)\s+\d+)[\.\:\s]",
            re.IGNORECASE,
        )

        def commit_section():
            # //- đóng gói khối nội dung tích lũy thành các chunk atomic kèm header breadcrumb hoàn chỉnh
            if not current_body:
                return

            heading = get_current_heading()

            # //- phân rã current_body thành các atomic units (từng mục kiến thức hoặc từng bảng)
            units: List[str] = []
            current_unit: List[str] = []

            for elem in current_body:
                elem_clean = elem.strip()
                if not elem_clean:
                    continue

                is_table = elem_clean.startswith("|")
                is_item = bool(item_prefix_regex.match(elem_clean))

                if is_item:
                    # //- nếu bắt đầu mục mới, đóng gói unit trước đó
                    if current_unit:
                        units.append("\n\n".join(current_unit).strip())
                        current_unit = []
                    current_unit.append(elem_clean)
                elif is_table:
                    # //- bảng biểu luôn tạo thành một chunk độc lập
                    if current_unit:
                        units.append("\n\n".join(current_unit).strip())
                        current_unit = []
                    units.append(elem_clean)
                else:
                    # //- đoạn văn bản bình thường hoặc ghi chú bổ trợ (ví dụ ▸ mốc chuẩn)
                    current_unit.append(elem_clean)

            if current_unit:
                units.append("\n\n".join(current_unit).strip())

            # //- phát sinh chunk độc lập cho từng unit với đầy đủ ngữ cảnh breadcrumb
            for u in units:
                if u:
                    sections.append(f"### [{heading}]\n{u}")

            current_body.clear()

        def detect_heading_level(text: str, p: Paragraph) -> int:
            # //- nhận diện cấp độ tiêu đề cấu trúc thật, loại trừ tuyệt đối các câu nội dung khẳng định
            clean_text = text.strip()
            if not clean_text:
                return 0

            # //- 1. kiểm tra bullet point hoặc ký tự danh sách: luôn là nội dung, không phải heading
            if LIST_BULLET_REGEX.match(clean_text):
                return 0

            # //- 2. kiểm tra danh sách đánh số câu đơn thuần (1., 2., 22.):
            # //- nếu có dấu hai chấm ':' hoặc gạch ngang kèm câu văn dài thì là nội dung kiến thức
            if re.match(r"^\d+\.\s+", clean_text):
                if ":" in clean_text or "–" in clean_text or "-" in clean_text or len(clean_text) > 80:
                    return 0

            # //- 3. kiểm tra style heading chuẩn trong Word
            style_name = (p.style.name or "").lower() if p.style else ""
            if any(kw in style_name for kw in HEADING_STYLE_KEYWORDS):
                if "1" in style_name:
                    return 1
                if "2" in style_name:
                    return 2
                return 3

            # //- 4. kiểm tra phân đoạn cấu trúc lớn: PHẦN, CHƯƠNG, PART, CHAPTER
            if STRUCTURAL_HEADING_REGEX.match(clean_text) and len(clean_text) <= 120:
                m = STRUCTURAL_HEADING_REGEX.match(clean_text)
                prefix = m.group(1).lower()
                if prefix in ("phần", "chương", "part", "chapter"):
                    return 1
                return 2

            # //- 5. kiểm tra phân đoạn I.1, II.3, VII.1 (tiểu mục cấp 2)
            if ROMAN_SUB_HEADING_REGEX.match(clean_text) and len(clean_text) <= 100:
                return 2

            # //- 6. kiểm tra phân đoạn số 1.1, 2.3 (tiểu mục cấp 3)
            if NUMBERED_SUB_HEADING_REGEX.match(clean_text) and len(clean_text) <= 100 and not clean_text.endswith("."):
                return 3

            # //- 7. kiểm tra tiêu đề viết hoa toàn bộ (ALL CAPS) ngắn gọn không kết thúc bằng dấu chấm
            is_all_caps = clean_text.isupper() and len(clean_text) <= 80
            has_bold = any(r.bold for r in p.runs if r.text.strip())
            if is_all_caps and not clean_text.endswith((".", ":", ";")):
                return 2 if breadcrumbs[2] else 1

            # //- 8. kiểm tra tiêu đề in đậm ngắn gọn độc lập (Soft Heading)
            if has_bold and len(clean_text) <= 60 and not clean_text.endswith((".", ":", ";", ",")):
                return 3 if breadcrumbs[2] else 2

            return 0

        # //- duyệt tuần tự tuyến tính 100% theo cấu trúc body của tài liệu word
        for child in doc.element.body:
            tag = child.tag.split("}")[-1]
            if tag == "p":
                p = Paragraph(child, doc)
                text = p.text.strip()
                if not text:
                    continue

                level = detect_heading_level(text, p)
                if level > 0:
                    # //- nếu có nội dung trước đó thì commit chunk
                    if current_body:
                        commit_section()
                    else:
                        # //- nếu 2 heading đi liền nhau: đẩy heading trước vào body để không bao giờ mất chữ
                        prev_h = breadcrumbs[level]
                        if prev_h and prev_h != doc_base and prev_h != text:
                            current_body.append(prev_h)

                    # //- cập nhật ngăn xếp breadcrumb
                    if level == 1:
                        breadcrumbs[1] = text
                        breadcrumbs[2] = ""
                        breadcrumbs[3] = ""
                    elif level == 2:
                        breadcrumbs[2] = text
                        breadcrumbs[3] = ""
                    elif level == 3:
                        breadcrumbs[3] = text
                else:
                    # //- bảo toàn 100% nguyên văn nội dung của đoạn văn
                    current_body.append(text)

            elif tag == "tbl":
                tbl = Table(child, doc)
                if not tbl.rows:
                    continue

                # //- bóc tách bảng toàn diện sang định dạng markdown table chuẩn, bảo toàn 100% các ô
                header_cells = [c.text.strip().replace("\n", " ") for c in tbl.rows[0].cells]
                col_count = len(header_cells)
                table_lines = [
                    "| " + " | ".join(header_cells) + " |",
                    "| " + " | ".join(["---"] * col_count) + " |",
                ]
                for row in tbl.rows[1:]:
                    row_cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                    table_lines.append("| " + " | ".join(row_cells) + " |")

                current_body.append("\n".join(table_lines))

        # //- commit khối nội dung cuối cùng còn lại
        commit_section()
        return "\n\n".join(sections)

    async def parse_stream(
        self, file_stream: io.BytesIO, file_extension: str, filename: str = "document"
    ) -> str:
        # //- bóc tách stream nhị phân bất đồng bộ sang chuỗi markdown có phân đoạn cấu trúc
        ext = file_extension.lower().strip()
        if not ext.startswith("."):
            ext = f".{ext}"

        if ext not in SUPPORTED_EXTENSIONS:
            raise ValueError(
                f"Định dạng file '{ext}' chưa được hỗ trợ. Các định dạng cho phép: {sorted(SUPPORTED_EXTENSIONS)}"
            )

        try:
            file_bytes = file_stream.getvalue()

            # //- 1. bóc tách chuyên sâu cho excel
            if ext in {".xlsx", ".xls"}:
                return await self._parse_excel_advanced(file_bytes, filename)

            # //- 2. bóc tách chuyên sâu cho csv
            if ext == ".csv":
                return await self._parse_csv_advanced(file_bytes, filename)

            # //- 3. bóc tách chuyên sâu cho word docx
            if ext == ".docx":
                return self._parse_docx_advanced(file_bytes, filename)

            # //- 4. xử lý plain text và markdown bằng charset_normalizer chống hỏng font tiếng việt
            if ext in {".txt", ".md"}:
                detected = charset_normalizer.detect(file_bytes[:2048])
                encoding = detected.get("encoding") or "utf-8"
                try:
                    return file_bytes.decode(encoding)
                except Exception:
                    return file_bytes.decode("utf-8", errors="replace")

            # //- 5. sử dụng microsoft markitdown cho pdf, pptx, html
            res = self.md.convert_stream(file_stream, file_extension=ext)
            markdown_content = res.markdown or ""
            return markdown_content.strip()
        except Exception as e:
            logger.error(
                f"[DOCUMENT_PARSER] Lỗi bóc tách tài liệu định dạng '{ext}': {e}"
            )
            raise

    async def parse_bytes(self, file_bytes: bytes, filename: str) -> str:
        # //- chuyển đổi mảng bytes tài liệu bất đồng bộ sang markdown thông qua file stream
        ext = os.path.splitext(filename)[1].lower()
        stream = io.BytesIO(file_bytes)
        return await self.parse_stream(stream, ext, filename=filename)

    def parse_bytes_sync(self, file_bytes: bytes, filename: str) -> str:
        # //- wrapper đồng bộ phục vụ kiểm thử hoặc môi trường không async
        import asyncio

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                # //- nếu đang trong event loop thì dùng task mới hoặc chạy sync thread
                import concurrent.futures

                with concurrent.futures.ThreadPoolExecutor() as executor:
                    return executor.submit(
                        asyncio.run, self.parse_bytes(file_bytes, filename)
                    ).result()
            return loop.run_until_complete(self.parse_bytes(file_bytes, filename))
        except RuntimeError:
            return asyncio.run(self.parse_bytes(file_bytes, filename))
