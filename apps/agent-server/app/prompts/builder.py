#//- xây dựng system prompt động bằng jinja2 kèm channel persona và múi giờ cấu hình động
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jinja2 import Environment, FileSystemLoader, select_autoescape
from pydantic import BaseModel, Field

from app.core.context import ExecutionContext
from app.core.enums import DEFAULT_TENANT_ID
from app.core.schemas import AgentMetadata

DEFAULT_TIMEZONE_FALLBACK = "UTC"
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

#//- định nghĩa hướng dẫn phong cách chung theo kênh, không gắn domain nghiệp vụ cụ thể
DEFAULT_CHANNEL_PERSONAS: dict[str, str] = {
    "web": "Trả lời rõ ràng, có cấu trúc dễ đọc, dùng đoạn ngắn hoặc gạch đầu dòng khi cần.",
    "app": "Trả lời ngắn gọn, súc tích, dễ theo dõi trên màn hình di động.",
    "api": "Trả lời chính xác, trực diện, tuân thủ đúng định dạng dữ liệu được yêu cầu.",
    "voice": (
        "Trả lời tự nhiên như văn nói qua điện thoại để đọc TTS: mỗi lượt chỉ 1–3 câu ngắn, "
        "tối đa 3 lựa chọn; cấm markdown, emoji, bảng biểu và URL. "
        "Đọc giá tiền, giờ giấc bằng từ ngữ tự nhiên và đọc số điện thoại theo cụm 3–4 số. "
        "Không nói câu chờ tra cứu; nếu nghe chưa rõ hãy nhờ khách nhắc lại ngắn gọn."
    ),
}

_WEEKDAY_VI: dict[int, str] = {
    0: "Thứ Hai",
    1: "Thứ Ba",
    2: "Thứ Tư",
    3: "Thứ Năm",
    4: "Thứ Sáu",
    5: "Thứ Bảy",
    6: "Chủ Nhật",
}


class PromptBuildInput(BaseModel):
    #//- dữ liệu đầu vào chuẩn để render template system prompt
    agent_name: str = Field(..., min_length=1)
    agent_description: str = ""
    system_prompt: str = ""
    project_code: str = Field(..., min_length=1)
    tenant_id: str = DEFAULT_TENANT_ID
    channel: str = "api"
    channel_persona_override: str | None = None
    extra_instructions: list[str] = Field(default_factory=list)
    timezone: str | None = None


def _resolve_timezone(tz_name: str | None, fallback: str = DEFAULT_TIMEZONE_FALLBACK) -> tuple[str, ZoneInfo]:
    #//- chuẩn hóa múi giờ iana; ưu tiên giá trị truyền vào, sau đó tới default env và cuối cùng là utc
    for candidate in (tz_name, fallback, DEFAULT_TIMEZONE_FALLBACK):
        cleaned = (candidate or "").strip()
        if not cleaned:
            continue
        try:
            return cleaned, ZoneInfo(cleaned)
        except ZoneInfoNotFoundError:
            continue
    return DEFAULT_TIMEZONE_FALLBACK, ZoneInfo(DEFAULT_TIMEZONE_FALLBACK)


def _format_utc_offset(dt: datetime) -> str:
    #//- tính chuỗi offset utc động theo múi giờ thực tế (vd: UTC+7, UTC-4, UTC+0)
    offset = dt.utcoffset()
    if offset is None:
        return "UTC+0"
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    abs_minutes = abs(total_minutes)
    hours, minutes = divmod(abs_minutes, 60)
    if minutes:
        return f"UTC{sign}{hours}:{minutes:02d}"
    return f"UTC{sign}{hours}"


def _format_localized_time(now: datetime | None, tz: ZoneInfo) -> str:
    #//- chuyển thời điểm sang múi giờ mục tiêu và định dạng kèm offset utc động
    current = now if now is not None else datetime.now(tz=tz)
    if current.tzinfo is None:
        current = current.replace(tzinfo=tz)
    else:
        current = current.astimezone(tz)
    weekday = _WEEKDAY_VI[current.weekday()]
    return f"{weekday}, {current.strftime('%d/%m/%Y %H:%M:%S')} ({_format_utc_offset(current)})"


def _collapse_blank_lines(text: str) -> str:
    #//- gộp các dòng trống liên tiếp và cắt khoảng trắng thừa ở hai đầu prompt
    lines = [line.rstrip() for line in text.splitlines()]
    collapsed: list[str] = []
    previous_blank = False
    for line in lines:
        is_blank = not line.strip()
        if is_blank and previous_blank:
            continue
        collapsed.append("" if is_blank else line)
        previous_blank = is_blank
    return "\n".join(collapsed).strip()


class PromptBuilder:
    #//- bộ render system prompt từ template jinja2 dùng chung cho toàn bộ execution pipeline
    def __init__(
        self,
        templates_dir: Path | None = None,
        template_name: str = "base_agent.jinja2",
        default_timezone: str = DEFAULT_TIMEZONE_FALLBACK,
    ) -> None:
        #//- khởi tạo môi trường jinja2 và múi giờ mặc định lấy từ cấu hình môi trường
        resolved_dir = templates_dir if templates_dir is not None else TEMPLATES_DIR
        self._env = Environment(
            loader=FileSystemLoader(str(resolved_dir)),
            autoescape=select_autoescape(default=False, disabled_extensions=("jinja2", "j2", "txt")),
            trim_blocks=False,
            lstrip_blocks=False,
        )
        self._template_name = template_name
        self._default_timezone, _ = _resolve_timezone(default_timezone)

    def resolve_channel_persona(self, channel: str, override: str | None = None) -> str:
        #//- ưu tiên persona override từ metadata agent, nếu không có thì tra map mặc định theo kênh
        if override is not None and override.strip():
            return override.strip()
        normalized = (channel or "api").strip().lower()
        return DEFAULT_CHANNEL_PERSONAS.get(normalized, DEFAULT_CHANNEL_PERSONAS["api"])

    def build(self, data: PromptBuildInput) -> str:
        #//- render template với đầy đủ ngữ cảnh vận hành và làm gọn dòng trống
        template = self._env.get_template(self._template_name)
        channel = (data.channel or "api").strip().lower() or "api"
        tz_name, tz_info = _resolve_timezone(data.timezone, fallback=self._default_timezone)
        rendered = template.render(
            agent_name=data.agent_name.strip(),
            agent_description=data.agent_description.strip(),
            system_prompt=data.system_prompt.strip(),
            project_code=data.project_code.strip(),
            tenant_id=(data.tenant_id or DEFAULT_TENANT_ID).strip() or DEFAULT_TENANT_ID,
            channel=channel,
            channel_instruction=self.resolve_channel_persona(channel, data.channel_persona_override),
            timezone=tz_name,
            extra_instructions=[item.strip() for item in data.extra_instructions if item and item.strip()],
        )
        return _collapse_blank_lines(rendered)

    def build_runtime_time_message(
        self,
        timezone: str | None = None,
        now: datetime | None = None,
    ) -> str:
        #//- tạo thông điệp thời gian thực tách riêng để đặt cuối lịch sử, bảo vệ prefix cache
        tz_name, tz_info = _resolve_timezone(timezone, fallback=self._default_timezone)
        localized = _format_localized_time(now, tz_info)
        return (
            f"<current_time>\n"
            f"Thời gian hiện tại ({tz_name}): {localized}. "
            f"Mọi phép tính ngày giờ tương đối (hôm nay, ngày mai, tuần tới...) "
            f"bắt buộc căn cứ vào mốc này.\n"
            f"</current_time>"
        )

    def from_agent_and_context(
        self,
        agent: AgentMetadata,
        context: ExecutionContext,
        extra_instructions: list[str] | None = None,
    ) -> str:
        #//- tạo prompt tĩnh trực tiếp từ metadata agent trong redis và execution context của request
        channel_personas = agent.metadata.get("channel_personas")
        override: str | None = None
        if isinstance(channel_personas, dict):
            raw_persona = channel_personas.get(context.channel)
            if isinstance(raw_persona, str) and raw_persona.strip():
                override = raw_persona.strip()

        return self.build(
            PromptBuildInput(
                agent_name=agent.name,
                agent_description=agent.description,
                system_prompt=agent.system_prompt,
                project_code=context.project_code,
                tenant_id=context.tenant_id,
                channel=context.channel,
                channel_persona_override=override,
                extra_instructions=extra_instructions or [],
                timezone=context.timezone,
            )
        )
