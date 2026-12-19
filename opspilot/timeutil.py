"""时间解析工具：只接受带时区的 ISO 8601 时间，统一转换为 UTC。"""

from __future__ import annotations

from datetime import datetime, timezone


def parse_iso8601(value: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("时间必须是非空字符串")
    text = value.strip()
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise ValueError("时间必须带时区（例如以 Z 结尾）")
    return dt.astimezone(timezone.utc)


def format_iso8601(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("时间必须带时区")
    utc = dt.astimezone(timezone.utc)
    if utc.microsecond:
        return utc.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return utc.isoformat(timespec="seconds").replace("+00:00", "Z")
