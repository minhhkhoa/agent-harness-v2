import io
import re
from typing import List, Optional
import docx
from docx.shared import Pt, Inches, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import parse_xml, OxmlElement
from docx.oxml.ns import nsdecls, qn


def chunks_to_docx(chunks_text: List[str], doc_title: str = "Tài liệu RAG đã chuẩn hóa") -> io.BytesIO:
    #//- chuyển đổi danh sách các chunk markdown đã chuẩn hóa sang file word docx có cấu trúc trực quan
    doc = docx.Document()

    #//- thiết lập lề trang tiêu chuẩn (1 inch = 2.54 cm)
    for section in doc.sections:
        section.top_margin = Inches(1)
        section.bottom_margin = Inches(1)
        section.left_margin = Inches(1)
        section.right_margin = Inches(1)

    #//- tiêu đề chính của tài liệu
    title_p = doc.add_paragraph()
    title_run = title_p.add_run(doc_title)
    title_run.font.name = "Calibri"
    title_run.font.size = Pt(20)
    title_run.font.bold = True
    title_run.font.color.rgb = RGBColor(31, 78, 120)
    title_p.paragraph_format.space_after = Pt(14)
    title_p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER

    last_breadcrumb_parts: List[str] = []

    for chunk in chunks_text:
        chunk_clean = chunk.strip()
        if not chunk_clean:
            continue

        #//- bóc tách header breadcrumb dạng ### [Cấp 1 > Cấp 2 > Cấp 3]
        breadcrumb_str = ""
        body_text = chunk_clean

        if chunk_clean.startswith("### ["):
            header_end = chunk_clean.find("]")
            if header_end != -1:
                breadcrumb_str = chunk_clean[5:header_end].strip()
                body_text = chunk_clean[header_end + 1 :].strip()

        #//- xử lý hiển thị breadcrumb theo cấp bậc tiêu đề không lặp lại
        if breadcrumb_str:
            parts = [p.strip() for p in breadcrumb_str.split(">") if p.strip()]
            #//- so sánh với breadcrumb trước đó để chỉ in phần mới thay đổi
            for lvl_idx, part in enumerate(parts):
                if lvl_idx >= len(last_breadcrumb_parts) or part != last_breadcrumb_parts[lvl_idx]:
                    heading_level = min(lvl_idx + 1, 3)
                    h_p = doc.add_paragraph()
                    h_p.paragraph_format.keep_with_next = True
                    h_p.paragraph_format.space_before = Pt(12 if heading_level == 1 else 8)
                    h_p.paragraph_format.space_after = Pt(4)
                    
                    h_run = h_p.add_run(part)
                    h_run.font.name = "Calibri"
                    h_run.font.bold = True
                    if heading_level == 1:
                        h_run.font.size = Pt(14)
                        h_run.font.color.rgb = RGBColor(31, 78, 120)
                    elif heading_level == 2:
                        h_run.font.size = Pt(12)
                        h_run.font.color.rgb = RGBColor(46, 117, 182)
                    else:
                        h_run.font.size = Pt(11)
                        h_run.font.color.rgb = RGBColor(89, 89, 89)
            last_breadcrumb_parts = parts

        #//- phân tích nội dung thân chunk: có thể là bảng markdown hoặc các đoạn văn
        body_lines = body_text.split("\n")
        table_lines: List[str] = []
        in_table = False

        def flush_table(tbl_lines: List[str]):
            #//- dựng bảng biểu native trong word từ các dòng markdown table
            if not tbl_lines:
                return
            parsed_rows = []
            for tl in tbl_lines:
                tl = tl.strip()
                if not tl:
                    continue
                #//- bỏ qua dòng phân cách header |---|---|
                if re.match(r"^\|(\s*:?-+:?\s*\|)+$", tl):
                    continue
                cells = [c.strip() for c in tl.strip("|").split("|")]
                parsed_rows.append(cells)

            if not parsed_rows:
                return

            max_cols = max(len(r) for r in parsed_rows)
            word_tbl = doc.add_table(rows=len(parsed_rows), cols=max_cols)
            word_tbl.style = "Table Grid"

            for r_idx, row_cells in enumerate(parsed_rows):
                is_header = (r_idx == 0)
                for c_idx, c_val in enumerate(row_cells):
                    if c_idx < max_cols:
                        cell = word_tbl.cell(r_idx, c_idx)
                        cell.text = c_val
                        p = cell.paragraphs[0]
                        p.paragraph_format.space_after = Pt(2)
                        p.paragraph_format.space_before = Pt(2)
                        run = p.runs[0] if p.runs else p.add_run(c_val)
                        run.font.name = "Calibri"
                        run.font.size = Pt(10)
                        if is_header:
                            run.font.bold = True
                            #//- tô màu nền xám nhạt cho hàng tiêu đề
                            shading_elm = parse_xml(r'<w:shd {} w:fill="E7E6E6"/>'.format(nsdecls('w')))
                            cell._tc.get_or_add_tcPr().append(shading_elm)

            #//- thêm khoảng đệm sau bảng
            p_spacer = doc.add_paragraph()
            p_spacer.paragraph_format.space_after = Pt(4)

        for line in body_lines:
            line_str = line.strip()
            if not line_str:
                continue

            if line_str.startswith("|"):
                in_table = True
                table_lines.append(line_str)
            else:
                if in_table:
                    flush_table(table_lines)
                    table_lines = []
                    in_table = False

                #//- xử lý đoạn văn thường hoặc mục kiến thức
                p = doc.add_paragraph()
                p.paragraph_format.space_after = Pt(4)
                p.paragraph_format.line_spacing = 1.15

                #//- kiểm tra nếu là dòng chú thích "▸ Mốc chuẩn"
                if line_str.startswith("▸") or "mốc chuẩn" in line_str.lower():
                    p.paragraph_format.left_indent = Inches(0.25)
                    run = p.add_run(line_str)
                    run.font.name = "Calibri"
                    run.font.size = Pt(10)
                    run.font.italic = True
                    run.font.color.rgb = RGBColor(100, 100, 100)
                else:
                    #//- phân tách số thứ tự/nhãn đầu mục in đậm nếu có
                    item_match = re.match(
                        r"^(\d+[\.\)]|(\d+\.\d+)+|(điều|khoản|mục|câu\s*hỏi|câu|q&a)\s+\d+[\.\:\s][^:]*:)(.*)$",
                        line_str,
                        re.IGNORECASE,
                    )
                    if item_match:
                        prefix = item_match.group(1).strip()
                        remainder = item_match.group(4)
                        run_bold = p.add_run(prefix + " ")
                        run_bold.font.name = "Calibri"
                        run_bold.font.size = Pt(11)
                        run_bold.font.bold = True
                        run_bold.font.color.rgb = RGBColor(31, 78, 120)

                        run_body = p.add_run(remainder.strip())
                        run_body.font.name = "Calibri"
                        run_body.font.size = Pt(11)
                    else:
                        run = p.add_run(line_str)
                        run.font.name = "Calibri"
                        run.font.size = Pt(11)

        if in_table:
            flush_table(table_lines)
            table_lines = []

    bio = io.BytesIO()
    doc.save(bio)
    bio.seek(0)
    return bio



def chunks_to_raw_hash_docx(chunks_text: List[str], doc_title: str = "Tài liệu RAG Chunked") -> io.BytesIO:
    #//- chuyển đổi các chunk sang file word docx giữ nguyên tiền tố ### ở đầu mỗi khối để nạp hệ thống khác
    doc = docx.Document()

    for section in doc.sections:
        section.top_margin = Inches(1)
        section.bottom_margin = Inches(1)
        section.left_margin = Inches(1)
        section.right_margin = Inches(1)

    title_p = doc.add_paragraph()
    title_run = title_p.add_run(doc_title)
    title_run.font.name = "Calibri"
    title_run.font.size = Pt(18)
    title_run.font.bold = True
    title_run.font.color.rgb = RGBColor(31, 78, 120)
    title_p.paragraph_format.space_after = Pt(14)
    title_p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER

    for chunk in chunks_text:
        chunk_clean = chunk.strip()
        if not chunk_clean:
            continue

        lines = chunk_clean.split("\n")
        header_line = ""
        body_lines = []

        if lines and lines[0].strip().startswith("###"):
            header_line = lines[0].strip()
            body_lines = lines[1:]
        else:
            body_lines = lines

        if header_line:
            h_p = doc.add_paragraph()
            h_p.paragraph_format.keep_with_next = True
            h_p.paragraph_format.space_before = Pt(10)
            h_p.paragraph_format.space_after = Pt(3)
            h_run = h_p.add_run(header_line)
            h_run.font.name = "Calibri"
            h_run.font.size = Pt(12)
            h_run.font.bold = True
            h_run.font.color.rgb = RGBColor(31, 78, 120)

        table_lines: List[str] = []
        in_table = False

        def flush_table(tbl_lines: List[str]):
            if not tbl_lines:
                return
            parsed_rows = []
            for tl in tbl_lines:
                tl = tl.strip()
                if not tl or re.match(r"^\|(\s*:?-+:?\s*\|)+$", tl):
                    continue
                cells = [c.strip() for c in tl.strip("|").split("|")]
                parsed_rows.append(cells)

            if not parsed_rows:
                return

            max_cols = max(len(r) for r in parsed_rows)
            word_tbl = doc.add_table(rows=len(parsed_rows), cols=max_cols)
            word_tbl.style = "Table Grid"

            for r_idx, row_cells in enumerate(parsed_rows):
                is_header = (r_idx == 0)
                for c_idx, c_val in enumerate(row_cells):
                    if c_idx < max_cols:
                        cell = word_tbl.cell(r_idx, c_idx)
                        cell.text = c_val
                        p = cell.paragraphs[0]
                        p.paragraph_format.space_after = Pt(2)
                        p.paragraph_format.space_before = Pt(2)
                        run = p.runs[0] if p.runs else p.add_run(c_val)
                        run.font.name = "Calibri"
                        run.font.size = Pt(10)
                        if is_header:
                            run.font.bold = True
                            shading_elm = parse_xml(r'<w:shd {} w:fill="E7E6E6"/>'.format(nsdecls('w')))
                            cell._tc.get_or_add_tcPr().append(shading_elm)

            p_spacer = doc.add_paragraph()
            p_spacer.paragraph_format.space_after = Pt(4)

        for line in body_lines:
            line_str = line.strip()
            if not line_str:
                continue

            if line_str.startswith("|"):
                in_table = True
                table_lines.append(line_str)
            else:
                if in_table:
                    flush_table(table_lines)
                    table_lines = []
                    in_table = False

                p = doc.add_paragraph()
                p.paragraph_format.space_after = Pt(3)
                p.paragraph_format.line_spacing = 1.15

                if line_str.startswith("▸") or "mốc chuẩn" in line_str.lower():
                    p.paragraph_format.left_indent = Inches(0.25)
                    run = p.add_run(line_str)
                    run.font.name = "Calibri"
                    run.font.size = Pt(10)
                    run.font.italic = True
                    run.font.color.rgb = RGBColor(100, 100, 100)
                else:
                    item_match = re.match(
                        r"^(\d+[\.\)]|(\d+\.\d+)+|(điều|khoản|mục|câu\s*hỏi|câu|q&a)\s+\d+[\.\:\s][^:]*:)(.*)$",
                        line_str,
                        re.IGNORECASE,
                    )
                    if item_match:
                        prefix = item_match.group(1).strip()
                        remainder = item_match.group(4)
                        run_bold = p.add_run(prefix + " ")
                        run_bold.font.name = "Calibri"
                        run_bold.font.size = Pt(11)
                        run_bold.font.bold = True
                        run_bold.font.color.rgb = RGBColor(31, 78, 120)

                        run_body = p.add_run(remainder.strip())
                        run_body.font.name = "Calibri"
                        run_body.font.size = Pt(11)
                    else:
                        run = p.add_run(line_str)
                        run.font.name = "Calibri"
                        run.font.size = Pt(11)

        if in_table:
            flush_table(table_lines)
            table_lines = []

    bio = io.BytesIO()
    doc.save(bio)
    bio.seek(0)
    return bio
