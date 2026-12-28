# Bài nói mẫu — Buổi N: <CHỦ ĐỀ>

> Khung xương theo [STYLE_GUIDE.md](STYLE_GUIDE.md). Thay các chỗ `<...>` và xóa các dòng hướng dẫn trước khi giao.
> Bài mẫu hoàn chỉnh: [buoi-1-tool.md](buoi-1-tool.md).

**Thông tin buổi:** thời lượng 90 phút | Buổi trước: `<chủ đề trước>` | Buổi sau: `<chủ đề sau>`
**Ví dụ xuyên suốt:** `<một tình huống duy nhất, vd: hỏi thời tiết, tra đơn hàng>`
**Sơ đồ xương sống:** `<mermaid nào, nằm ở Phần 3>`

---

## Phần 0. Mở đầu (3 phút)

*(Từ buổi 2: nhắc lại buổi trước trong 1 đến 2 câu, nêu vấn đề buổi trước để lại.)*

"<Câu hỏi gợi mở dẫn vào chủ đề.>

Sau buổi này mọi người sẽ nắm được 3 điều:
1. <Mục tiêu 1>
2. <Mục tiêu 2>
3. <Mục tiêu 3>

Cuối buổi em sẽ nhá hàng sang `<chủ đề sau>`."

*(Slide: 1 câu hỏi lớn + 3 mục tiêu.)*

---

## Phần 1. Trước khi có `<X>` (10 phút)

**Ý chính:** `<một câu: chưa có X thì đau ở đâu>`

"<Liệt kê 3 đến 4 hạn chế cụ thể. Mỗi hạn chế một đoạn ngắn, có lý do kỹ thuật.>"

*(Demo `<n>` phút: `<kịch bản "trước": tắt X, nhập câu lệnh gì, kết quả mong đợi>`.)*

**Chốt phần 1:** `<một câu>`

---

## Phần 2. `<X>` ra đời (10 phút)

**Ý chính:** `<X là gì, ý tưởng cốt lõi>`

"<Định nghĩa bằng lời đơn giản.>

**Hiểu lầm phổ biến:** `<nêu và gỡ ngay>`

**Ví von:** `<so sánh đời thường>`

**So sánh trước và sau:** cùng câu hỏi, khi chưa có X và khi đã có X."

**Chốt phần 2:** `<một câu>`

---

## Phần 3. Cơ chế hoạt động, từng bước (20 phút, phần trọng tâm)

**Ý chính:** `<X chạy theo chuỗi bước nào, sơ đồ xương sống của buổi>`

```mermaid
<sơ đồ sequenceDiagram hoặc flowchart, đánh số bước 1..n>
```

"<Đi qua từng bước với ví dụ xuyên suốt. Mỗi bước: làm gì, vì sao, ai làm.>"

```text
// mã giả của cơ chế chính
<...>
```

*(Mục "Vì sao hệ thống làm được điều đó?": giải thích phần dễ gây thắc mắc, như bài Tool giải thích vì sao code bắt được tool_call.)*

*(Mục "Tình huống thực tế hay gặp": 3 lỗi/tình huống và cách xử lý.)*

*(Demo `<n>` phút: `<kịch bản "sau": bật X, cùng câu lệnh, so kết quả>`.)*

**Chốt phần 3:** `<chuỗi bước tóm tắt trong một dòng>`

---

## Phần 4. Các dạng của `<X>` (8 phút)

**Ý chính:** `<nguồn gốc khác nhau nhưng giao diện thống nhất>`

| Loại | Ví dụ | Khi nào dùng |
|---|---|---|
| `<...>` | `<...>` | `<...>` |

**Chốt phần 4:** `<một câu>`

---

## Phần 5. Thiết kế `<X>` tốt (10 phút, không cắt)

**Ý chính:** `<chất lượng phụ thuộc vào đâu>`

"<5 đến 6 nguyên tắc đánh số, mỗi nguyên tắc có ví dụ tốt/xấu.>"

**Chốt phần 5:** `<một câu>`

---

## Phần 6. Rủi ro và an toàn (8 phút)

**Ý chính:** `<dùng X thì phải kiểm soát điều gì>`

"<4 đến 6 lớp bảo vệ, đánh số.>"

**Chốt phần 6:** `<một câu>`

---

## Phần 7. Tổng kết và nhá hàng `<chủ đề sau>` (5 phút)

"Tóm lại buổi hôm nay có 3 ý:
1. <...>
2. <...>
3. <...>

Bây giờ em đặt một tình huống mà `<X>` **chưa giải quyết được**: `<mô tả cụ thể, có số liệu nếu được>`.
- `<vấn đề 1>`
- `<vấn đề 2>`
- `<vấn đề 3>`

Vậy nếu mình `<gợi ý hướng giải quyết>` thì sao? Đó chính là **`<chủ đề sau>`**, nội dung buổi sau.

Cảm ơn mọi người, mình qua phần hỏi đáp."

---

## Phụ lục A. Câu hỏi dự kiến và gợi ý trả lời

| Câu hỏi | Gợi ý trả lời |
|---|---|
| `<...>` | `<...>` |

## Phụ lục B. Chia thời gian

| Phần | 90 phút | 60 phút |
|---|---|---|
| 0. Mở đầu | 3 | 2 |
| 1. Trước khi có X | 10 | 7 |
| 2. X ra đời | 10 | 7 |
| 3. Cơ chế (không cắt) | 20 | 18 |
| 4. Các dạng | 8 | 4 |
| 5. Thiết kế (không cắt) | 10 | 9 |
| 6. An toàn | 8 | 5 |
| 7. Tổng kết, nhá hàng | 5 | 3 |
| Hỏi đáp | 16 | 5 |

## Phụ lục C. Vì sao bài nói này truyền được nhiều thông tin

- `<liệt kê 4 đến 5 lý do cấu trúc, theo mẫu ở buoi-1-tool.md>`

## Phụ lục D. Dữ liệu demo dự phòng

*(Ghi kết quả demo đã chạy thật: trace id, câu hỏi, đáp án, để dùng khi demo trực tiếp bị lỗi.)*
