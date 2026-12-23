#//- tiện ích xử lý văn bản đa ngôn ngữ, tách mệnh đề phủ định và trích entity dùng chung cho intent router
import re
import unicodedata

from app.routing.schemas import LocaleRules

#//- biểu thức chính quy biên dịch sẵn để giữ latency thấp hơn 15ms mỗi câu
#//- chỉ cắt dấu chấm khi theo sau là khoảng trắng hoặc cuối chuỗi để không cắt số thập phân (1.08) hay url
_CLAUSE_SPLIT_RE = re.compile(
    r"[,;\n!?]+|\.(?=\s|$)|\s+(?:nhưng|nhung|mà|ma|tuy nhiên|tuy nhien|còn|con|rồi|roi|và|va|but|however|instead|rather|and|then)\s+",
    re.IGNORECASE,
)
_TOKEN_RE = re.compile(r"[a-zA-Z0-9_À-ỹ]+")
_CAMEL_SPLIT_RE = re.compile(r"([a-z0-9])([A-Z])")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_DATE_RE = re.compile(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?)\b")
_TIME_RE = re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b")
_NUMBER_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*%?")
_ID_CODE_RE = re.compile(r"\b[A-Z]{2,5}[-_]\d{2,}\b|\b#[A-Za-z0-9_-]{3,}\b")

#//- tập stopword tối thiểu mang tính cấu trúc ngôn ngữ chung (không chứa từ khóa nghiệp vụ)
_STOPWORDS = frozenset(
    {
        "la", "va", "cua", "cho", "voi", "thi", "co", "khong", "duoc", "nay", "kia", "do", "toi", "minh", "ban", "em", "anh", "chi",
        "the", "is", "are", "was", "were", "a", "an", "and", "or", "to", "of", "in", "on", "for", "with", "at", "by", "from", "me", "my", "please",
    }
)

#//- bộ pattern mặc định mang tính cấu trúc ngôn ngữ chung (hỗ trợ vi có/không dấu và en, cho phép override qua LocaleRules)
DEFAULT_LOCALE_RULES = LocaleRules(
    locale="default",
    strip_accents=True,
    negation_patterns=[
        r"\b(?:dung|khong\s+can|khong\s+muon|khong\s+phai|chua\s+can|thoi\s+khong|bo\s+qua|huy\s+bo\s+yeu\s+cau|khong\s+duoc|ngung)\b",
        r"\b(?:don\s*'?\s*t|do\s+not|no\s+need|never|not\s+to|skip|without|instead\s+of|stop)\b",
    ],
    inquiry_patterns=[
        r"\b(?:la\s+gi|nhu\s+the\s+nao|the\s+nao|ra\s+sao|bao\s+nhieu|bao\s+lau|o\s+dau|khi\s+nao|tai\s+sao|vi\s+sao|co\s+duoc\s+khong|co\s+mat\s+phi\s+khong|co\s+the\s+khong|huong\s+dan|chinh\s+sach|quy\s+dinh|quy\s+trinh|dieu\s+kien|thong\s+tin|hoi\s+ve)\b",
        r"\b(?:what|how|why|where|when|who|which|explain|describe|policy|guide|guideline|information|info|details?|rules?|tell\s+me\s+about|can\s+i|is\s+it|does\s+it)\b",
        r"\?\s*$",
    ],
    confirmation_patterns=[
        r"^(?:ok|oke|okay|okey|uk|uh|um|u|vang|da|dong\s+y|xac\s+nhan|chot|lam\s+di|tien\s+hanh|thuc\s+hien\s+di|co\s+chu|dung\s+roi|chinh\s+xac|yes|yep|yeah|sure|confirm|confirmed|approve|approved|proceed|go\s+ahead|do\s+it|no|nope|cancel|reject|huy|khong|thoi|bo\s+di)[\s!.]*$",
    ],
    chitchat_patterns=[
        r"^(?:hi|hello|hey|halo|alo|xin\s+chao|chao|chao\s+buoi\s+(?:sang|chieu|toi)|good\s+(?:morning|afternoon|evening)|cam\s+on|thank\s+you|thanks|tks|tam\s+biet|bye|goodbye|hen\s+gap\s+lai|(?:hom\s+nay\s+)?ban\s+khoe\s+khong|how\s+are\s+you|ban\s+la\s+ai|who\s+are\s+you|ok|oke|okay|da|vang)(?:\s+(?:ban|anh|chi|em|ad|bot|shop|there|everyone|all|team))?(?:\s+(?:rat\s+nhieu|nhieu|lam|qua|so\s+much|very\s+much|a\s+lot))?(?:\s+(?:nhe|nha|a|oi|ne|hen|chu))?[\s!?.,]*$",
    ],
    math_patterns=[
        r"\d+(?:[.,]\d+)?\s*(?:[\+\-\*\/\^%]|x)\s*\d+(?:[.,]\d+)?",
        r"\b(?:tinh\s+toan|tinh\s+tong|tinh\s+hieu|tinh\s+tich|tinh\s+thuong|tinh\s+\d|cong\s+them|tru\s+di|nhan\s+voi|chia\s+cho|phan\s+tram|binh\s+phuong|can\s+bac\s+hai|calculate|compute|sum\s+of|subtract|multiply|divide|percent|percentage|square\s+root)\b",
    ],
    date_patterns=[
        r"\b(?:hom\s+nay|hom\s+qua|ngay\s+mai|ngay\s+kia|tuan\s+nay|tuan\s+sau|tuan\s+truoc|thang\s+nay|thang\s+sau|thang\s+truoc|nam\s+nay|nam\s+sau|bay\s+gio|may\s+gio|thu\s+may|ngay\s+may|bao\s+nhieu\s+ngay|cong\s+them\s+\d+\s+ngay|tru\s+\d+\s+ngay)\b",
        r"\b(?:today|yesterday|tomorrow|next\s+(?:week|month|year)|last\s+(?:week|month|year)|this\s+(?:week|month|year)|what\s+time|what\s+day|what\s+date|current\s+time|current\s+date|days?\s+(?:from\s+now|ago))\b",
    ],
    image_patterns=[
        r"\b(?:hinh\s+anh|buc\s+anh|trong\s+anh|xem\s+(?:hinh\s+)?anh|phan\s+tich\s+(?:\w+\s+){0,3}(?:hinh\s+|buc\s+)?anh|doc\s+anh|kiem\s+tra\s+anh|anh\s+nay|image|picture|photo|screenshot|ocr)\b",
    ],
    knowledge_patterns=[
        r"\b(?:chinh\s+sach|quy\s+dinh|quy\s+trinh|tai\s+lieu|huong\s+dan|bang\s+gia|faq|dieu\s+khoan|policy|policies|document|docs|manual|faq|terms|procedure)\b",
    ],
    action_patterns=[
        r"\b(?:tao|them|moi|cap\s+nhat|sua|chinh\s+sua|doi|xoa|huy|dat|gui|duyet|hoan|thanh\s+toan|kiem\s+tra|tra\s+cuu|tim\s+kiem|lay|xem|mo|dong|bat|tat|khoi\s+dong|xuat)\b",
        r"\b(?:create|add|new|update|edit|modify|change|delete|remove|cancel|book|reserve|send|approve|refund|pay|check|lookup|search|find|get|fetch|list|show|open|close|enable|disable|export)\b",
    ],
)


def get_default_locale_rules(locale: str | None = None) -> LocaleRules:
    #//- trả về bản sao quy tắc ngôn ngữ mặc định, cho phép gắn tên locale đang dùng
    if not locale or not locale.strip():
        return DEFAULT_LOCALE_RULES
    cleaned = locale.strip().lower()
    #//- với locale tiếng anh thuần không cần bỏ dấu unicode
    do_strip = not cleaned.startswith("en")
    return DEFAULT_LOCALE_RULES.model_copy(update={"locale": cleaned, "strip_accents": do_strip})


def strip_accents(text: str) -> str:
    #//- bỏ dấu unicode cho ngôn ngữ có dấu (vd: tiếng việt) để tăng độ ổn định của regex và bm25
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFD", text)
    without_marks = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return without_marks.replace("đ", "d").replace("Đ", "D")


def normalize_text(text: str, *, do_strip_accents: bool = False) -> str:
    #//- chuẩn hóa chữ thường, gộp khoảng trắng thừa và tùy chọn bỏ dấu theo locale
    cleaned = " ".join((text or "").strip().lower().split())
    if do_strip_accents:
        cleaned = strip_accents(cleaned)
    return cleaned


def strip_non_math_entities(text: str) -> str:
    #//- loại url, email, ngày, giờ và mã id trước khi match biểu thức toán để tránh 25/12 bị nhầm thành phép chia
    if not text:
        return ""
    cleaned = _URL_RE.sub(" ", text)
    cleaned = _EMAIL_RE.sub(" ", cleaned)
    cleaned = _DATE_RE.sub(" ", cleaned)
    cleaned = _TIME_RE.sub(" ", cleaned)
    cleaned = _ID_CODE_RE.sub(" ", cleaned)
    return cleaned


def tokenize(text: str, *, do_strip_accents: bool = False) -> list[str]:
    #//- tách từ (hỗ trợ cả snake_case và camelCase), loại stopword và token quá ngắn phục vụ bm25 và vocab
    raw_text = _CAMEL_SPLIT_RE.sub(r"\1_\2", text or "")
    normalized = normalize_text(raw_text, do_strip_accents=do_strip_accents)
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(normalized):
        parts = [part for part in raw.split("_") if len(part) >= 2 and part not in _STOPWORDS]
        tokens.extend(parts)
    return tokens


def split_clauses_with_negation(text: str, rules: LocaleRules) -> tuple[list[str], list[str]]:
    #//- tách câu thành hai danh sách: (active_clauses, negated_clauses) để vừa lọc text vừa phạt tool bị phủ định
    raw_clauses = [seg.strip() for seg in _CLAUSE_SPLIT_RE.split(text or "") if seg and seg.strip()]
    if not raw_clauses:
        return [], []

    neg_compiled = [re.compile(pat, re.IGNORECASE) for pat in rules.negation_patterns]
    active: list[str] = []
    negated: list[str] = []
    for clause in raw_clauses:
        normalized = normalize_text(clause, do_strip_accents=rules.strip_accents)
        if any(pat.search(normalized) for pat in neg_compiled):
            negated.append(clause)
            continue
        active.append(clause)
    return active, negated


def extract_active_clauses(text: str, rules: LocaleRules) -> list[str]:
    #//- tách câu thành các mệnh đề và loại bỏ mệnh đề phủ định nếu còn mệnh đề hiệu lực khác
    active, _ = split_clauses_with_negation(text, rules)
    return active


def detect_generic_entity(text: str) -> list[str]:
    #//- phát hiện các thực thể kỹ thuật chung (url, email, ngày, giờ, số, mã id) không phụ thuộc tên miền
    if not text:
        return []
    entities: list[str] = []
    for url in _URL_RE.findall(text):
        entities.append(f"url:{url}")
    for email in _EMAIL_RE.findall(text):
        entities.append(f"email:{email}")
    for date_val in _DATE_RE.findall(text):
        entities.append(f"date:{date_val}")
    for time_val in _TIME_RE.findall(text):
        entities.append(f"time:{time_val}")
    for code_val in _ID_CODE_RE.findall(text):
        entities.append(f"id:{code_val}")
    #//- chỉ gắn entity số khi không trùng với url/date/time đã tách quá dài
    cleaned_no_url = _URL_RE.sub(" ", text)
    if _NUMBER_RE.search(cleaned_no_url):
        entities.append("has_number")

    #//- khử trùng lặp giữ nguyên thứ tự xuất hiện
    seen: set[str] = set()
    unique: list[str] = []
    for item in entities:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique
