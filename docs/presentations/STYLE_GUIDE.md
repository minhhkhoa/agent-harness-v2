# STYLE GUIDE — Mô típ viết bài thuyết trình

> Quy tắc để mọi buổi (Tool, RAG, LangGraph, Multi-agent) có **cùng một mạch, cùng một phong cách**.
> Bài mẫu chuẩn: [buoi-1-tool.md](buoi-1-tool.md).

---

## 1. Mục tiêu cốt lõi

**Truyền được nhiều thông tin nhất có thể cho người nghe**, nhưng vẫn dễ hiểu, dễ nhớ.
Mọi quyết định trình bày đều phải phục vụ mục tiêu này.

---

## 2. Mô típ giải thích (xương sống của mọi buổi)

Mỗi chủ đề đi theo đúng chuỗi sau. Đây là **mạch bắt buộc**:

```text
Trước khi có X (vấn đề)
   → X ra đời (giải pháp, ý tưởng cốt lõi)
   → X hoạt động thế nào (cơ chế, từng bước)
   → Các dạng / thành phần của X
   → Thiết kế X tốt (nguyên tắc, kinh nghiệm)
   → Rủi ro và an toàn khi dùng X
   → Tổng kết + nhá hàng chủ đề kế tiếp (nêu vấn đề X chưa giải quyết được)
```

| Phần | Câu hỏi phải trả lời | Thời lượng gợi ý (buổi 90 phút) |
|---|---|---|
| 0. Mở đầu | Hôm nay học gì, vì sao quan tâm? | 3 |
| 1. Trước khi có X | Chưa có X thì đau ở đâu? | 10 |
| 2. X ra đời | X là gì, ý tưởng cốt lõi? | 10 |
| 3. Cơ chế (không cắt) | X chạy từng bước ra sao? | 20 |
| 4. Các dạng của X | Có những loại nào, khi nào dùng loại nào? | 8 |
| 5. Thiết kế X tốt (không cắt) | Làm sao dùng X đúng cách? | 10 |
| 6. Rủi ro và an toàn | Dùng sai thì hỏng gì, bảo vệ thế nào? | 8 |
| 7. Tổng kết + nhá hàng | Nhớ gì, và vấn đề kế tiếp là gì? | 5 |
| Hỏi đáp | | 16 |

**Phần 3 và Phần 5 là lõi, không được cắt.** Khi thiếu giờ thì rút Phần 4 và Phần 6.

---

## 3. Quy tắc xuyên suốt

1. **Mỗi phần có 3 thành phần cố định:**
   - Dòng **Ý chính** (một câu) ở đầu phần.
   - Phần **nói** (đặt trong dấu ngoặc kép, giọng nói tự nhiên).
   - Dòng **Chốt phần N** (một câu) ở cuối phần, để người lỡ nhịp bắt lại được.
2. **Một ví dụ xuyên suốt cho cả buổi.** Không đổi ví dụ giữa chừng.
3. **Một sơ đồ xương sống cho cả buổi** (vẽ bằng mermaid). Các phần sau chỉ chỉ vào vị trí trên sơ đồ này.
4. **Có ví von đời thường** cho khái niệm khó (vd: LLM là quản lý, tool là nhân viên).
5. **Có "trước và sau"**: luôn cho thấy cùng một câu hỏi khi chưa có X và khi đã có X.
6. **Có demo thật** trên dự án (xem mục 5) để chứng minh, không chỉ nói lý thuyết.
7. **Trả lời "vì sao" trước "như thế nào".** Người nghe cần biết lý do tồn tại trước khi học cách làm.
8. **Nêu hiểu lầm phổ biến** và gỡ ngay (vd: "LLM không tự chạy tool").
9. **Cuối buổi phải nhá hàng** bằng một tình huống cụ thể mà chủ đề hôm nay **không giải quyết được**, để dẫn sang buổi sau.
10. **Đầu buổi (từ buổi 2)** phải có 1 đoạn **nhắc lại buổi trước** (1 đến 2 câu) rồi mới vào bài.

---

## 4. Quy tắc định dạng

- Ngôn ngữ: **tiếng Việt có dấu**. Giữ nguyên từ chuyên ngành tiếng Anh (tool, prompt, token, schema...).
- Ngôi xưng: **em** nói với **mọi người / cả team**.
- **Không dùng LaTeX** cho công thức hoặc mũi tên. Dùng ký tự Unicode `→` hoặc `->`.
- **Sơ đồ dùng mermaid** (`sequenceDiagram`, `flowchart`). Không vẽ bằng ký tự thô nếu mermaid làm được.
- **Code minh họa dùng mã giả** (khối ```` ```text ````), không dùng Python thật, trừ khi đang trích code của dự án.
- Chú thích trong mã giả viết bằng tiếng Việt có dấu, chữ thường, dạng `// ...`.
- Ghi chú thao tác (không đọc ra) đặt trong *(ngoặc đơn, in nghiêng)*, ví dụ `*(Slide: ...)*`, `*(Demo 2 phút: ...)*`.
- Bảng dùng cho so sánh các dạng, câu hỏi dự kiến, chia thời gian.
- Câu ngắn, ý rõ. Mỗi đoạn nói không quá khoảng 5 câu.

---

## 5. Quy tắc về demo

- Mỗi buổi có **ít nhất một demo "trước và sau"** chạy thật trên Playground của dự án (`/playground`).
- Demo phải **tái lập được**: ghi rõ câu lệnh nhập, thao tác bật/tắt, và kết quả mong đợi.
- Nên có sẵn **kết quả mẫu đã chạy thật** (trace id, đáp án) để lỡ demo trực tiếp lỗi thì vẫn có số liệu dự phòng.
- Nếu cần tính năng demo mới thì AI **phải hỏi anh trước khi sửa code**, và làm trên nhánh riêng (xem mục 6 về nhánh `demo-tool`).
- Chọn ví dụ demo sao cho **sự khác biệt lộ rõ** (vd: phép tính số lớn để LLM tính sai, ngày giờ để LLM bịa mốc cũ).

---

## 6. Ghi chú kỹ thuật cho AI

- Tuân thủ [AGENTS.md](../../AGENTS.md) và quy tắc cá nhân của anh: gọi người dùng là **anh**, xưng **em**, trả lời **ngắn gọn**.
- Không tự commit. Khi anh yêu cầu nội dung commit thì viết tiếng Việt có dấu, không chứa dấu ngoặc kép.
- Khi lấy ví dụ từ dự án, **đọc code thật** trước (không đoán). Ghi đường dẫn tệp khi cần.
- Hiểu lầm cần tránh khi demo: model hiện đại có thể **tự nhẩm tính đúng số vừa**, và dự án **tiêm ngày giờ vào prompt**. Muốn demo "không có tool" thì phải dùng phép tính đủ khó và tắt cả việc tiêm giờ (đã xử lý ở nhánh `demo-tool`).
- Nhánh demo bật/tắt tool: `demo-tool`. Tính năng: `metadata.disabled_tools` trong `ChatRequest`, panel **Demo Tools** trên Playground.

---

## 7. Danh sách kiểm tra trước khi giao bài

- [ ] Có đủ 8 phần (0 đến 7) và phụ lục (câu hỏi dự kiến, chia thời gian, lý do cấu trúc)?
- [ ] Mỗi phần có **Ý chính** và **Chốt phần**?
- [ ] Có một ví dụ và một sơ đồ mermaid xuyên suốt?
- [ ] Có "trước và sau" và demo thật có thể tái lập?
- [ ] Có ví von đời thường cho khái niệm khó?
- [ ] Có gỡ hiểu lầm phổ biến?
- [ ] Có nhắc lại buổi trước (từ buổi 2) và nhá hàng buổi sau?
- [ ] Không dùng LaTeX, mã giả có chú thích tiếng Việt `// ...`?
- [ ] Đã cập nhật bảng lộ trình trong [README.md](README.md)?
