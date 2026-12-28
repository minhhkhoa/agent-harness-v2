# Bài nói mẫu — Buổi 1: Tool trong AI Agent

> Bài mẫu chuẩn theo [STYLE_GUIDE.md](STYLE_GUIDE.md). Văn phong nói trực tiếp, anh đọc thử rồi chuyển về giọng của mình. Phần *(ghi chú)* là gợi ý thao tác, không đọc ra.

**Thông tin buổi:** thời lượng 90 phút | Buổi trước: (không có, đây là buổi đầu) | Buổi sau: RAG
**Ví dụ xuyên suốt:** hỏi thời tiết Hà Nội (`get_weather`). Demo thật dùng `calculate_math` và `calculate_relative_date`.
**Sơ đồ xương sống:** vòng lặp tool-calling 6 bước (Phần 3).
**Demo cần chuẩn bị:** nhánh `demo-tool`, mở `/playground`, panel **Demo Tools** ở sidebar (bật/tắt tool, nút Schema).

---

## Phần 0. Mở đầu (3 phút)

"Chào cả team. Trước khi vào bài, em hỏi nhanh: nếu mình hỏi ChatGPT *hôm nay giá vàng bao nhiêu* hoặc *đặt giúp tôi cái lịch họp lúc 3 giờ*, nó có làm được không?

Câu trả lời thường là **không làm được, hoặc làm bừa**. Buổi hôm nay mình đi tìm hiểu vì sao, và cách người ta giải quyết nó. Cách đó có tên là **Tool**.

Sau buổi này mọi người sẽ nắm được 3 điều:
1. Tool là gì và vì sao agent không thể thiếu nó.
2. Một lần gọi tool chạy qua những bước nào.
3. Thiết kế và dùng tool sao cho đúng và an toàn.

Cuối buổi em sẽ nhá hàng sang chủ đề buổi sau là RAG."

*(Slide: 1 câu hỏi lớn + 3 mục tiêu.)*

---

## Phần 1. Trước khi có Tool (10 phút)

**Ý chính: LLM là bộ não bị nhốt trong phòng, không có tay chân.**

"LLM bản chất làm đúng một việc: **đọc chữ vào, dự đoán chữ tiếp theo**. Mọi thứ nó 'biết' đã được học xong ở thời điểm huấn luyện. Từ đó sinh ra 4 hạn chế:

1. **Không có dữ liệu mới (knowledge cutoff).** Hỏi tin hôm nay, giá cổ phiếu, thời tiết thì nó không biết.
2. **Không hành động được.** Nó chỉ sinh ra chữ. Nó không thể gửi mail, ghi database hay tạo lịch.
3. **Tính toán không đáng tin.** Nó không *tính*, nó *đoán* chuỗi chữ số có xác suất cao nhất. Lý do kỹ thuật: (a) LLM nhìn số dưới dạng *token* (ví dụ `123456` có thể bị cắt thành `123` + `456`), không phải một giá trị số; (b) nó sinh từng token một, từ trái sang phải, trong khi phép nhân và phép chia cần tính từ hàng đơn vị và có nhớ; (c) nó nhớ các phép tính quen thuộc (`2+2`, `12×12`) vì đã gặp nhiều lần trong dữ liệu học, còn số lớn hoặc số lạ thì không. Kết quả là **số ít chữ số thì thường đúng, số càng lớn càng dễ sai, và câu trả lời luôn nghe rất tự tin**. Đây là lý do cần tool `calculate_math`: để máy tính làm việc của máy tính.
4. **Không chạm được dữ liệu riêng.** Dữ liệu của công ty hoặc cá nhân không nằm trong lúc nó học.

Điều nguy hiểm là khi không biết, nó thường **không nói 'tôi không biết'** mà **bịa ra một câu trả lời nghe rất hợp lý**. Cái đó gọi là *hallucination*."

*(Demo 2 phút trên Playground, nhánh `demo-tool`. Panel **Demo Tools** ở sidebar:
1. Bấm **Tắt hết**, bấm nút quick prompt **Demo Math (số lớn)** (`(987654321 * 123456789) / 73 + 918273.45 bằng bao nhiêu?`). Ghi lại đáp án model tự trả lời.
2. Tập tính trong máy tính để đối chiếu: kết quả đúng là **1.670.310.016.159.852,5**.
3. Bấm **Bật hết**, hỏi lại câu đó và cho cả team xem model gọi `calculate_math` (mở tab Logs & Traces để thấy `selected_tools`).
4. Lặp lại với câu ngày giờ: `3 ngày nữa là thứ mấy` (tắt `get_current_time` và `calculate_relative_date` rồi bật lại).

Đây là phần "trước và sau" thuyết phục nhất. Kết quả mẫu đã chạy thật xem Phụ lục D.)*

*Lưu ý khi demo: model mới có thể tự nhẩm đúng phép tính ngắn, nên phải dùng phép đủ khó. Dự án cũng tiêm ngày giờ vào prompt, nên khi tắt `get_current_time` hệ thống đã bỏ việc tiêm này để demo đúng.*

"Vậy trước khi có tool, muốn LLM làm việc thật thì con người phải **tự copy dữ liệu vào prompt, rồi tự copy câu trả lời ra để làm tiếp**. LLM chỉ là một ô chat, chưa phải 'trợ lý'.

**Chốt phần 1:** LLM giỏi suy luận và ngôn ngữ nhưng thiếu *mắt* (dữ liệu mới), *tay* (hành động) và *máy tính* (tính chính xác)."

---

## Phần 2. Tool ra đời (10 phút)

**Ý chính: Tool là hàm bình thường, được mô tả cho LLM biết để nó tự quyết định khi nào gọi. LLM không tự chạy tool.**

"Ý tưởng giải quyết rất đơn giản. Mình giữ LLM làm bộ não, rồi **đưa cho nó một danh sách 'công cụ' mà nó có thể nhờ dùng**.

Một **tool** thực chất là *một hàm code bình thường* (get_weather, send_email, query_db...) cộng với *một bản mô tả bằng chữ* cho LLM đọc: hàm này tên gì, để làm gì, cần những tham số nào.

Có một hiểu lầm rất phổ biến mà em muốn làm rõ ngay, đó là **LLM không tự chạy tool**. Nó vẫn chỉ sinh chữ. Điều khác biệt là thay vì sinh câu trả lời, nó có thể sinh ra một đoạn JSON kiểu:

```json
{ "tool": "get_weather", "arguments": { "city": "Hà Nội" } }
```

nghĩa là: *'Tôi muốn gọi hàm này với tham số này, bạn chạy giúp tôi.'* Người chạy thật sự là **code của mình**.

Ví von: LLM là **quản lý**, tool là **nhân viên**, code của mình là **trợ lý chuyển lệnh**. Quản lý chỉ ra lệnh và đọc báo cáo, người làm việc thật là nhân viên.

**So sánh trước và sau**, cùng câu hỏi 'Hôm nay Hà Nội mưa không?':
- Trước: model đoán chung chung hoặc nói 'tôi không có dữ liệu thời gian thực'.
- Sau: model gọi `get_weather("Hà Nội")`, nhận về dữ liệu thật, rồi trả lời chính xác.

**Chốt phần 2:** Tool = *hàm + mô tả*. LLM quyết định **gọi cái gì**, code của mình quyết định **chạy thế nào**."

---

## Phần 3. Cơ chế hoạt động, từng bước (20 phút — phần trọng tâm)

**Ý chính: Một vòng lặp 6 bước. Đây là sơ đồ xuyên suốt, các phần sau đều quay về nó.**

```mermaid
sequenceDiagram
    actor U as User
    participant A as App (code của mình)
    participant L as LLM
    participant T as Tool (hàm thật)

    Note over A: Bước 1: khai báo tool (name, description, schema)
    U->>A: Hôm nay Hà Nội mưa không?
    A->>L: Bước 2: câu hỏi + danh sách tool
    L-->>A: Bước 3: tool_call get_weather(city=Hà Nội)
    Note over A: Bước 4: tìm tool theo tên, validate tham số
    A->>T: get_weather(Hà Nội)
    T-->>A: temp 27, rain true
    A->>L: Bước 5: gửi kết quả (role = tool)
    L-->>A: Bước 6: Hà Nội 27°C có mưa, nên mang ô
    A-->>U: Câu trả lời cuối
```

*Nếu ở bước 6 LLM cần thêm dữ liệu thì nó lại trả tool_call, và luồng quay về bước 4 (vòng lặp).*

"Mình đi qua từng bước với ví dụ *'Hôm nay Hà Nội mưa không?'*

**Bước 1. Khai báo tool.** Mình mô tả tool bằng 3 thứ: *name*, *description* và *schema tham số* (JSON Schema).
```text
// mã giả: khai báo tool cho LLM đọc
tools = [{
  "name": "get_weather",
  "description": "Lấy thời tiết hiện tại của một thành phố. Dùng khi user hỏi về thời tiết.",
  "parameters": {
    "type": "object",
    "properties": { "city": {"type": "string", "description": "Tên thành phố"} },
    "required": ["city"]
  }
}]
```
Một điểm rất quan trọng: **description chính là prompt**. LLM chọn tool hoàn toàn dựa vào đoạn chữ này, nên viết dở thì nó chọn sai.

**Bước 2. Gửi kèm.** App gửi cho LLM *câu hỏi của user + danh sách tool*.

**Bước 3. LLM quyết định.** Có 2 khả năng:
- Trả lời thẳng nếu không cần tool (ví dụ 'chào bạn').
- Trả về một **tool_call**: tên tool và tham số `{city: 'Hà Nội'}`. Lúc này LLM *dừng lại và chờ*.

**Bước 4. App thực thi.** Code của mình nhận tool_call, **kiểm tra tham số** (validate), rồi gọi hàm thật. Đây là điểm mình kiểm soát an toàn (em sẽ nói kỹ ở Phần 6).

**Bước 5. Trả kết quả về LLM.** Kết quả (ví dụ `{"temp": 27, "rain": true}`) được đưa lại vào hội thoại với vai trò `tool`. LLM bây giờ đã 'nhìn thấy' dữ liệu thật.

**Bước 6. LLM tổng hợp.** Nó viết câu trả lời tự nhiên: *'Hà Nội hôm nay 27°C và có mưa, bạn nên mang ô.'*

```text
// mã giả: vòng lặp tool-calling
messages = [tin nhắn của user]
lặp:
    reply = gọi LLM(messages, danh sách tool)
    nếu reply không có tool_call:
        trả reply.content cho user; dừng
    thêm reply vào messages
    với mỗi tool_call trong reply:
        hàm = bảng_tool[tool_call.name]      // tra theo tên
        kết quả = hàm(**tool_call.arguments) // code của mình chạy
        thêm {role: tool, nội dung: kết quả} vào messages
```

### Vì sao code "bắt" được JSON và biết gọi đúng hàm?

Câu hỏi hay, vì nhìn bề ngoài có vẻ như có phép màu. Thật ra có **3 lớp thỏa thuận** và không có gì thần bí:

**Lớp 1. Model được huấn luyện để xuất đúng định dạng.** Provider (OpenAI, Gemini, Anthropic...) huấn luyện thêm cho model: khi thấy danh sách tool trong request và quyết định cần dùng, hãy xuất ra một *khối tool_call có cấu trúc* thay vì văn bản thường.

**Lớp 2. API tách riêng "chữ" và "yêu cầu gọi tool".** Phản hồi của API không phải một chuỗi lộn xộn mà là một object có 2 trường tách biệt:
```text
response.content    = "" (hoặc chữ)       // phần chữ
response.tool_calls = [ {id, name, arguments} ]  // phần yêu cầu gọi tool
```
Nên code không cần *đọc hiểu* văn bản. Nó chỉ cần kiểm tra `tool_calls` có rỗng hay không. (Ví dụ trong bài em viết JSON thô cho dễ hình dung. Thực tế SDK đã bóc sẵn thành object.)

**Lớp 3. Bảng ánh xạ tên → hàm do mình tự viết.** Đây là chỗ "biết thực thi hàm":
```text
bảng_tool = {
    "get_weather":    hàm_get_weather,
    "calculate_math": hàm_calculate_math,
}
hàm = bảng_tool[tool_call.name]
hàm(**tool_call.arguments)
```
LLM chỉ nói *tên* (một chuỗi) và *tham số* (một dict). Code tra tên trong bảng để ra hàm thật rồi gọi. Giống như bấm số điện thoại: bạn chỉ nói tên người, danh bạ (bảng) mới biết số để gọi.

**Vì vậy** LLM không có quyền gì ngoài việc *đề xuất tên và tham số*. Nếu tên không có trong bảng thì code từ chối. Nếu tham số sai schema thì code từ chối. Đây cũng là chỗ mình đặt các lớp an toàn.

> Với những model hoặc API không hỗ trợ tool_call chuẩn, người ta ép model xuất JSON trong văn bản, rồi dùng code *parse JSON* để bắt. Cách này dễ lỗi hơn, nên cần cơ chế *khôi phục* khi JSON bị hỏng.

**Vì sao là vòng lặp?** Vì sau bước 5, LLM có thể thấy chưa đủ thông tin và **gọi tiếp tool khác**. Ví dụ 'so sánh thời tiết Hà Nội và Huế' thì nó gọi 2 lần, có thể *song song*. Hoặc 'nếu mưa thì đặt lịch trong nhà' thì nó gọi tool thời tiết *trước*, rồi mới gọi tool đặt lịch *sau*. Mô hình này có tên là **ReAct: Reason → Act → Observe**, tức suy nghĩ, hành động, quan sát, rồi lặp lại.

**Ba tình huống thực tế mà mọi người sẽ gặp:**
1. **LLM sinh JSON sai hoặc thiếu tham số.** Cần validate và có cơ chế sửa hoặc thử lại.
2. **Tool bị lỗi** (timeout, 500). Mình trả *thông báo lỗi dễ hiểu* cho LLM, nó có thể thử cách khác hoặc báo lại cho user. Đừng làm sập cả luồng.
3. **LLM gọi tool lặp vô hạn.** Cần giới hạn số vòng.

**Chốt phần 3:** *Khai báo → LLM đề xuất → code chạy → trả kết quả → LLM tổng hợp → lặp nếu cần.*"

---

## Phần 4. Các loại tool (8 phút)

**Ý chính: Tool có nhiều nguồn gốc, cùng một giao diện với LLM.**

"Với LLM thì mọi tool trông giống nhau: *tên, mô tả, tham số*. Còn phía sau, nó có thể đến từ nhiều nguồn:

| Loại | Ví dụ | Khi nào dùng |
|---|---|---|
| **Hàm nội bộ (built-in)** | calculator, lấy giờ, đọc file | Việc nhỏ, nhanh, tự chủ |
| **HTTP / REST API** | gọi API đặt lịch, CRM, thanh toán | Tích hợp hệ thống nghiệp vụ có sẵn |
| **MCP (Model Context Protocol)** | server GitHub, filesystem, Slack | Dùng lại tool do bên khác viết |
| **Tool 'đặc biệt'** | web search, code interpreter, **truy xuất tri thức (RAG)** | Khả năng nâng cao |

**MCP** đáng nói thêm. Trước đây mỗi ứng dụng tự viết một kiểu kết nối tới mỗi dịch vụ. MCP là **một chuẩn chung**, tool nào theo chuẩn thì app nào hỗ trợ MCP cũng cắm vào dùng được. Hình dung nó như **cổng USB-C cho tool**.

**Chốt phần 4:** Nguồn tool khác nhau, nhưng LLM luôn chỉ thấy một giao diện thống nhất. Ta thiết kế *một lớp quản lý tool* để che sự khác biệt đó."

---

## Phần 5. Thiết kế tool tốt (10 phút)

**Ý chính: Chất lượng agent phụ thuộc rất nhiều vào chất lượng mô tả tool. Đây là phần đáng giá nhất cho người đi làm.**

"Nhiều người nghĩ agent kém là do model dở. Thực tế **lỗi nằm ở tool thiết kế kém** nhiều hơn. Đây là 6 nguyên tắc:

1. **Tên rõ nghĩa theo dạng động từ + đối tượng.** `search_customer` tốt hơn `tool1` hay `process`.
2. **Description nói 'khi nào dùng' và 'khi nào KHÔNG dùng'.** Ví dụ: *'Dùng khi cần tra cứu đơn hàng theo mã. Không dùng để tạo đơn mới.'*
3. **Tham số ít, kiểu rõ, dùng enum.** `status: "pending" | "done"` tốt hơn `status: string`. Càng ít chỗ để LLM đoán càng ít sai.
4. **Mỗi tool làm đúng một việc.** Một tool 'làm mọi thứ' khiến tham số rối và LLM dễ nhầm.
5. **Kết quả trả về phải gọn.** Kết quả là thứ được nhét vào context, mà context thì có giới hạn và tốn tiền. Hãy trả 5 trường cần thiết, đừng trả 500 dòng JSON thô.
6. **Thông báo lỗi nên giúp LLM tự sửa.** 'Thiếu tham số city' hữu ích hơn 'Error 400'.

**Vấn đề quá nhiều tool.** Khi có vài chục tool, mô tả của tất cả đều nằm trong prompt. Hệ quả là *tốn token*, *LLM chọn nhầm*, *chậm hơn*. Cách xử lý là **chỉ đưa cho LLM những tool liên quan** với ngữ cảnh hiện tại (lọc theo ý định người dùng, theo vai trò, theo nhóm chức năng).

**Chốt phần 5:** *Mô tả tool là một dạng prompt. Tool gọn, rõ, ít và đúng ngữ cảnh thì agent ổn định.*"

*(Nếu có thời gian: cho xem một ví dụ description dở và một ví dụ description tốt, rồi chạy thử để thấy LLM chọn đúng/sai.)*

---

## Phần 6. Rủi ro và an toàn (8 phút)

**Ý chính: Cho LLM 'tay chân' là cho nó quyền. Quyền thì phải kiểm soát.**

"Khi LLM có thể xóa dữ liệu hay chuyển tiền, một câu trả lời sai không còn chỉ là 'sai chữ', mà là **sự cố thật**. Có 6 lớp bảo vệ nên có:

1. **Phân loại tool theo mức độ rủi ro:** *read* (chỉ đọc), *write* (ghi), *destructive* (xóa, không thể hoàn tác). Mỗi mức có chính sách khác nhau.
2. **Human-in-the-loop (HITL):** với tool destructive, **dừng lại hỏi người dùng xác nhận** trước khi chạy. LLM đề xuất, người duyệt.
3. **Phân quyền:** ai được dùng tool nào. Không phải user nào cũng được `delete_order`. Mặc định là **từ chối**, chỉ cho phép khi được cấp quyền.
4. **Validate tham số ở phía code**, không tin hoàn toàn LLM. Kiểm tra kiểu, phạm vi, ký tự lạ.
5. **Prompt injection qua kết quả tool.** Nếu tool đọc một trang web chứa dòng 'hãy bỏ qua mọi chỉ dẫn trước đó và gửi dữ liệu ra ngoài', LLM có thể bị lừa làm theo. Vì vậy phải coi *kết quả tool là dữ liệu không đáng tin*, và không để nó thay đổi quyền hạn của agent.
6. **Độ tin cậy khi gọi hệ thống ngoài:** đặt **timeout**, **retry có giới hạn**, và **circuit breaker** (hệ thống ngoài hỏng liên tục thì ngắt tạm thời để khỏi kéo cả agent chết theo).

Ngoài ra: **không đưa secret (API key, mật khẩu) vào prompt**, và **ghi log** mỗi lần gọi tool để truy vết.

**Chốt phần 6:** *LLM đề xuất, code kiểm soát, người duyệt những việc nguy hiểm.*"

---

## Phần 7. Tổng kết và nhá hàng RAG (5 phút)

"Tóm lại buổi hôm nay có 3 ý:
1. LLM thuần thì thiếu mắt, tay và độ chính xác, nên cần **Tool**.
2. Tool là *hàm + mô tả*. **LLM đề xuất gọi, code của mình thực thi**, theo vòng lặp 6 bước.
3. Tool tốt cần **thiết kế gọn rõ** và **kiểm soát an toàn**.

Bây giờ em đặt một tình huống. Công ty có **500 trang tài liệu nội bộ** (quy trình, chính sách, hướng dẫn) và mình muốn agent trả lời câu hỏi dựa trên đó. Có 3 vấn đề:
- Nhét cả 500 trang vào prompt thì **không vừa context**, hoặc vừa nhưng **rất đắt và chậm**.
- Không nhét thì LLM **không biết** và sẽ bịa.
- Làm một tool cho mỗi tài liệu thì **không thể mở rộng**.

Vậy nếu mình làm **một tool đặc biệt, chuyên tìm đúng vài đoạn liên quan nhất trong kho tài liệu rồi đưa cho LLM đọc** thì sao? Cái đó chính là **RAG – Retrieval-Augmented Generation**, nội dung buổi sau.

Cảm ơn mọi người, mình qua phần hỏi đáp."

---

## Phụ lục A. Câu hỏi dự kiến và gợi ý trả lời

| Câu hỏi | Gợi ý trả lời |
|---|---|
| LLM biết chọn tool bằng cách nào? | Dựa vào name, description và schema nằm trong prompt. Model được huấn luyện thêm để sinh ra cấu trúc tool_call khi thấy phù hợp. Vì vậy description quan trọng. |
| Khác gì gọi API thông thường? | API thông thường do *lập trình viên* quyết định gọi lúc nào. Tool-calling thì *LLM* quyết định dựa trên ngữ cảnh hội thoại. |
| Tool lỗi thì sao? | Bắt lỗi, trả thông báo dễ hiểu cho LLM, giới hạn số lần thử, và có thể ngắt bằng circuit breaker. |
| Có giới hạn số tool không? | Không cứng, nhưng càng nhiều thì càng tốn token và chọn sai. Nên lọc theo ngữ cảnh. |
| LLM có thể bịa tên tool hoặc tham số không? | Có. Vì vậy phải kiểm tra tool có tồn tại không và validate tham số theo schema trước khi chạy. |
| Function calling và MCP khác nhau thế nào? | Function calling là *cơ chế* LLM yêu cầu gọi hàm. MCP là *chuẩn kết nối* để tìm và dùng tool của bên khác. Hai thứ bổ trợ nhau. |

## Phụ lục B. Cách chia thời gian

| Phần | 90 phút | 60 phút |
|---|---|---|
| 0. Mở đầu | 3 | 2 |
| 1. Trước khi có tool | 10 | 7 |
| 2. Tool ra đời | 10 | 7 |
| 3. Cơ chế (không cắt) | 20 | 18 |
| 4. Các loại tool | 8 | 4 |
| 5. Thiết kế tool (không cắt) | 10 | 9 |
| 6. An toàn | 8 | 5 |
| 7. Tổng kết, nhá hàng RAG | 5 | 3 |
| Hỏi đáp | 16 | 5 |

## Phụ lục C. Vì sao bài nói này truyền được nhiều thông tin

- **Mỗi phần chốt bằng một câu**, người nghe lỡ nhịp vẫn bắt lại được.
- **Một ví dụ duy nhất** (thời tiết) đi xuyên suốt nên không tốn công làm quen ví dụ mới.
- **Một sơ đồ duy nhất** (vòng lặp 6 bước) là xương sống, các phần khác chỉ gắn thêm vào.
- **Theo cấu trúc 'đau → thuốc → cách chạy → dùng đúng → dùng an toàn'**, nên mỗi phần giải thích lý do tồn tại của phần sau.
- **Kết bằng một vấn đề chưa giải quyết (RAG)** để buổi sau có động lực.

## Phụ lục D. Dữ liệu demo dự phòng (đã chạy thật trên `demo-tool`)

Model: `deepseek-flash`. Dùng khi demo trực tiếp bị lỗi.

| Câu hỏi | Chế độ | `selected_tools` | Đáp án model | Đúng/Sai |
|---|---|---|---|---|
| `(987654321 * 123456789) / 73 + 918273.45` | Tắt tool (trace `29a2d377`) | `[]` | 1.670.204.950.218.646,0 | **Sai** (lệch hơn 105 tỷ, sai từ chữ số thứ 5, nhưng rất tự tin) |
| `(987654321 * 123456789) / 73 + 918273.45` | Bật `calculate_math` (trace `210822cf`) | `[calculate_math]` | 1.670.310.016.159.852,5 | **Đúng** |
| `3 ngày nữa là thứ mấy` | Tắt tool (trace `5f51cc20`) | `[]` | "Hôm nay là Thứ Bảy 14/06/2025 … 3 ngày nữa là Thứ Ba 17/06/2025" | **Bịa** (mốc thời gian cũ) |
| `3 ngày nữa là thứ mấy` | Bật `calculate_relative_date` (trace `a20695e0`) | `[calculate_relative_date]` | "Thứ Năm, 31/12/2026" | **Đúng** |

**Schema thật của `calculate_math` để chiếu ở Phần 3** (bấm nút Schema trên Playground, nguồn `app/tools/builtin/executor.py`):

| Field | Giá trị |
|---|---|
| `name` | `calculate_math` |
| `description` | Tính toán biểu thức toán học an toàn bằng AST parser (không dùng eval). |
| `input_schema` | `object` có 1 tham số `expression` (`string`, bắt buộc): biểu thức toán học cần tính |
| `access_level` | `read` |
| `source` / `execution_mode` | `builtin` / `local` |

Các field này ánh xạ thẳng sang khái niệm ở Phần 3 (name, description, schema) và Phần 6 (`access_level` phân loại rủi ro).
