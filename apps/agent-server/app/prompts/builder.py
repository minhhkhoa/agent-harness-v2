#//- xây dựng system prompt động bằng jinja2 kèm channel persona và múi giờ việt nam
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, select_autoescape
from pydantic import BaseModel, Field

from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata

VIETNAM_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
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
    tenant_id: str = "default"
    channel: str = "api"
    channel_persona_override: str | None = None
    extra_instructions: list[str] = Field(default_factory=list)
    now: datetime | None = None


def _format_vietnam_time(now: datetime | None) -> str:
    #//- chuyển thời điểm sang múi giờ việt nam và định dạng dễ hiểu cho llm
    current = now if now is not None else datetime.now(tz=VIETNAM_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=VIETNAM_TZ)
    else:
        current = current.astimezone(VIETNAM_TZ)
    weekday = _WEEKDAY_VI[current.weekday()]
    return f"{weekday}, {current.strftime('%d/%m/%Y %H:%M:%S')} (UTC+7)"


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
    def __init__(self, templates_dir: Path | None = None, template_name: str = "base_agent.jinja2") -> None:
        #//- khởi tạo môi trường jinja2 trỏ tới thư mục template mặc định hoặc custom khi test
        resolved_dir = templates_dir if templates_dir is not None else TEMPLATES_DIR
        self._env = Environment(
            loader=FileSystemLoader(str(resolved_dir)),
            autoescape=select_autoescape(default=False, disabled_extensions=("jinja2", "j2", "txt")),
            trim_blocks=False,
            lstrip_blocks=False,
        )
        self._template_name = template_name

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
        rendered = template.render(
            agent_name=data.agent_name.strip(),
            agent_description=data.agent_description.strip(),
            system_prompt=data.system_prompt.strip(),
            project_code=data.project_code.strip(),
            tenant_id=(data.tenant_id or "default").strip() or "default",
            channel=channel,
            channel_instruction=self.resolve_channel_persona(channel, data.channel_persona_override),
            current_time=_format_vietnam_time(data.now),
            extra_instructions=[item.strip() for item in data.extra_instructions if item and item.strip()],
        )
        return _collapse_blank_lines(rendered)

    def from_agent_and_context(
        self,
        agent: AgentMetadata,
        context: ExecutionContext,
        extra_instructions: list[str] | None = None,
        now: datetime | None = None,
    ) -> str:
        #//- tạo prompt trực tiếp từ metadata agent trong redis và execution context của request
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
                now=now,
            )
        )
