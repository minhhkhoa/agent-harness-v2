---
name: explain-for-lead
description: >-
  Giải thích một Slice, module, tính năng hoặc file code trong repo agent-harness-v2
  theo góc nhìn Tech Lead (hiểu use case, ý tưởng, keyword và ứng dụng cốt lõi trong code
  để định hướng và review công việc do AI thực hiện). CHỈ kích hoạt khi người dùng gọi
  tín hiệu rõ ràng như "explain-for-lead", "giải thích kiểu lead", "giảng slice",
  "ôn slice", hoặc "giảng phần này". KHÔNG kích hoạt cho hỏi đáp nhanh, debug hay viết code.
---

# Giải Thích Theo Góc Nhìn Lead (`explain-for-lead`)

Mục tiêu: giúp người dùng nắm **bức tranh nghiệp vụ, tư duy thiết kế và các thành phần cốt lõi trong source code** để định hướng, phản biện và điều phối AI — không đi lan man vào từng dòng cú pháp.

## Quy tắc bắt buộc

1. **Đọc code thật trước khi giảng:** luôn kiểm tra các file liên quan (và `docs/ROADMAP.md` nếu giảng theo Slice) để nêu đúng tên file, class, hàm, key/cấu trúc dữ liệu đang có trong repo. Không đoán mò.
2. **Không nhảy cóc sang Slice khác:** người dùng yêu cầu Slice/phần nào thì chỉ giải thích đúng phần đó.
3. **Không tự thêm mục Red Flag** trừ khi người dùng hỏi riêng về lỗi/rủi ro cần tránh.
4. **Trình bày thoáng, dễ quét mắt:** dùng tiêu đề rõ ràng, tách đoạn hợp lý, bôi đậm điểm nhấn, gắn link `file://` tới file nguồn; giao tiếp tiếng Việt có dấu, xưng "em" gọi "anh", không dùng cú pháp LaTeX.

## Khung xương sống (linh hoạt, không rập khuôn)

Mở đầu bằng **1 câu "Bức tranh chung"** tóm tắt cả Slice/module đang giải quyết bài toán gì.

Với mỗi phần/module chính, dùng 5 mục sau làm xương sống:

- **Use case:** bài toán thực tế phần này giải quyết là gì?
- **Ý tưởng code:** hướng thiết kế tổng quan (1–2 câu súc tích, không kể lể cú pháp).
- **Giải thích keyword:** giải thích ngắn gọn, dễ hiểu các thuật ngữ kỹ thuật xuất hiện trong phần đó.
- **Ứng dụng cốt lõi trong code:** Trình bày giống "Giải thích keyword" nhưng đi sâu hơn vào chi tiết kỹ thuật, nêu rõ các file, class, hàm, key Redis/schema điển hình và cách chúng phối hợp với nhau trong repo. Cần chỉ rõ file đó nằm ở đâu tính từ đia chỉ gốc `agent-harness-v2\apps\agent-server\` thì cần nói (ví dụ: app\core\http_client.py`)
- **Kết quả đạt được:** sau khi áp dụng giải pháp đó thì hệ thống đạt được lợi ích, đảm bảo hoặc thay đổi cụ thể gì (nêu ngắn gọn, bám sát hành vi thực tế).

## Mở rộng linh hoạt khi cần thiết

Đừng ép mọi phần phải giống hệt nhau một cách máy móc. Khi gặp chủ đề cần làm sáng tỏ hơn, chủ động bổ sung **đúng thứ có ích nhất** trong số sau:

- **Sơ đồ mermaid ngắn:** viết tổng quát, ngắn gọn bằng tiếng Việt theo trình tự từng bước (`1.`, `2.`, `3.`...) → qua tầng nào → làm việc gì → tên file trong ngoặc (vd: `"1. Nhận tin nhắn mới (pipeline.py)"`); tránh nhồi tên hàm/cú pháp code khó đọc. Dùng `flowchart TD`, bọc nhãn có ký tự đặc biệt trong dấu ngoặc kép và tránh thẻ HTML trong nhãn.
- **Liên hệ Slice trước / Slice sau** (mảnh này nối vào đâu, mở đường cho gì).
- **Ví dụ cụ thể** (vd: dữ liệu của `default` vs `loc_01`, hoặc 1 lỗi timeout thực tế) để anh dễ hình dung và giải thích lại cho người khác.
- **Bảng tóm tắt** chỉ khi có từ 3–4 đối tượng trở lên cần so sánh trực diện.
