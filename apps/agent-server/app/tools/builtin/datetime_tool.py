#//- công cụ lấy thời gian hiện tại và tính ngày tương đối theo múi giờ động
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.config import get_settings
from app.core.context import ExecutionContext


def _resolve_timezone(requested_tz: str | None, ctx: ExecutionContext) -> tuple[str, ZoneInfo]:
    #//- ưu tiên timezone từ tham số tool -> ExecutionContext -> DEFAULT_TIMEZONE -> UTC
    settings = get_settings()
    candidates = [
        requested_tz,
        ctx.timezone,
        settings.default_timezone,
        "UTC",
    ]
    for candidate in candidates:
        tz_name = (candidate or "").strip()
        if not tz_name:
            continue
        try:
            return tz_name, ZoneInfo(tz_name)
        except ZoneInfoNotFoundError:
            if candidate is requested_tz:
                raise ValueError(f"múi giờ không hợp lệ: {tz_name}")
            continue
    return "UTC", ZoneInfo("UTC")


def get_current_time(ctx: ExecutionContext, timezone_name: str | None = None) -> dict[str, Any]:
    #//- trả về thời gian hiện tại chuẩn iso kèm ngày và thứ theo múi giờ động
    tz_label, tz_info = _resolve_timezone(timezone_name, ctx)
    now = datetime.now(tz_info)
    return {
        "timezone": tz_label,
        "iso": now.isoformat(),
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H:%M:%S"),
        "weekday": now.strftime("%A"),
    }


def calculate_relative_date(
    ctx: ExecutionContext,
    days_offset: int = 0,
    weeks_offset: int = 0,
    hours_offset: int = 0,
    base_date: str | None = None,
    timezone_name: str | None = None,
) -> dict[str, Any]:
    #//- tính ngày/giờ tương đối từ ngày gốc (hoặc hiện tại) theo múi giờ động
    tz_label, tz_info = _resolve_timezone(timezone_name, ctx)
    if base_date and base_date.strip():
        raw = base_date.strip()
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError(f"base_date không đúng định dạng ISO: {raw}") from exc
        anchor = parsed.replace(tzinfo=tz_info) if parsed.tzinfo is None else parsed.astimezone(tz_info)
    else:
        anchor = datetime.now(tz_info)

    target = anchor + timedelta(days=int(days_offset), weeks=int(weeks_offset), hours=int(hours_offset))
    return {
        "timezone": tz_label,
        "base_iso": anchor.isoformat(),
        "target_iso": target.isoformat(),
        "target_date": target.strftime("%Y-%m-%d"),
        "target_time": target.strftime("%H:%M:%S"),
        "weekday": target.strftime("%A"),
    }
