# Bộ tài liệu thuyết trình nội bộ — Agent Harness

> Thư mục này chứa **bài nói của anh (người thuyết trình)** cho team, chia theo từng buổi.
> Mỗi buổi chỉ nói **1 đến 1.5 chủ đề**, cuối buổi **nhá hàng** sang chủ đề tiếp theo.
> Đây là bài giảng về **kiến thức chung** (không phải giới thiệu dự án), dự án chỉ dùng làm **ví dụ minh họa và demo thật**.

---

## 1. Lộ trình các buổi

| Buổi | Chủ đề | Tệp | Trạng thái | Nhá hàng sang |
|---|---|---|---|---|
| 1 | Tool | [buoi-1-tool.md](buoi-1-tool.md) | Đã soạn | RAG |
| 2 | RAG | `buoi-2-rag.md` | Chưa soạn | LangGraph |
| 3 | LangGraph | `buoi-3-langgraph.md` | Chưa soạn | Multi-agent |
| 4 | Multi-agent | `buoi-4-multi-agent.md` | Chưa soạn | (tổng kết) |

**Vì sao thứ tự này:** mỗi chủ đề giải quyết hạn chế của chủ đề trước.
`LLM không hành động được → Tool → thiếu kiến thức riêng → RAG → cần điều phối vòng lặp → LangGraph → một agent ôm quá nhiều việc → Multi-agent`.

---

## 2. Cách làm việc với AI để soạn buổi mới

Khi anh muốn soạn buổi N, hãy đưa cho AI **đủ 3 thứ** và dặn rõ yêu cầu:

1. Đọc [STYLE_GUIDE.md](STYLE_GUIDE.md) để nắm mô típ và quy tắc trình bày.
2. Đọc [buoi-1-tool.md](buoi-1-tool.md) làm **bài mẫu chuẩn** (giọng văn, độ dài, mức chi tiết).
3. Dùng [TEMPLATE_buoi-N.md](TEMPLATE_buoi-N.md) làm khung xương.

**Câu lệnh gợi ý:**

```text
Soạn buổi 2 về RAG theo đúng mô típ trong docs/presentations/STYLE_GUIDE.md,
lấy buoi-1-tool.md làm bài mẫu, dùng TEMPLATE_buoi-N.md làm khung.
Có demo thật trên playground, nhá hàng sang LangGraph ở cuối buổi.
```

AI cần tự làm các việc sau (đã ghi chi tiết trong STYLE_GUIDE):
- Đọc code/dự án để **lấy ví dụ thật** và **thiết kế demo** (nếu cần thì hỏi anh trước khi sửa code).
- Cuối buổi phải **nối mạch** với buổi trước và **nhá hàng** buổi sau.
- Cập nhật bảng lộ trình ở mục 1 của file này.

---

## 3. Bối cảnh người thuyết trình

- Người nghe: team phát triển, đã biết lập trình, **chưa chắc quen với LLM/Agent**.
- Giọng nói: xưng **em**, gọi người nghe là **mọi người / cả team**, thân thiện và dễ hiểu.
- Người thuyết trình tự soạn slide từ bài nói, nên bài nói phải **tự đủ ý**, có ghi chú gợi ý slide.

---

## 4. Danh sách tệp

| Tệp | Vai trò |
|---|---|
| [README.md](README.md) | Mục lục, lộ trình và cách giao việc cho AI |
| [STYLE_GUIDE.md](STYLE_GUIDE.md) | Mô típ, quy tắc viết bài nói (đọc đầu tiên) |
| [TEMPLATE_buoi-N.md](TEMPLATE_buoi-N.md) | Khung xương để điền cho buổi mới |
| [buoi-1-tool.md](buoi-1-tool.md) | Bài mẫu hoàn chỉnh (Tool) |
