"""定时任务的日程：RRULE 子集解析与下次触发时间。

只支持本项目用得到的子集：FREQ=HOURLY/DAILY、BYHOUR、BYMINUTE、INTERVAL、COUNT、UNTIL；
不支持的部分直接报错，不静默近似成别的语义。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, Literal

#: 只这两种频率：小时级适合高频巡检，天级适合日报类任务。
FREQ_HOURLY: Final[Literal["hourly"]] = "hourly"
FREQ_DAILY: Final[Literal["daily"]] = "daily"

#: 间隔上限一周：再大就不该用「定时」，而该用一次性的调度。
MAX_INTERVAL: Final[int] = 24 * 7

#: 条数上限：防止手滑写成天文数字。
MAX_COUNT: Final[int] = 1_000

#: DAILY 没写 BYHOUR 时的默认触发小时（本机时区）。
DEFAULT_HOUR: Final[int] = 9


@dataclass(frozen=True, slots=True)
class ScheduleSpec:
    """解析后的日程。`occurrences` 是已触发次数，由存储层维护。"""

    freq: Literal["hourly", "daily"]
    hour: int | None
    minute: int
    interval: int = 1
    count: int | None = None
    until: datetime | None = None
    occurrences: int = 0


def _fail(reason: str) -> ValueError:
    return ValueError(f"日程不合法：{reason}")


def _int_field(key: str, raw: str, low: int, high: int) -> int:
    try:
        value = int(raw)
    except ValueError:
        raise _fail(f"{key} 不是整数") from None
    if not low <= value <= high:
        raise _fail(f"{key} 超出范围 {low}..{high}")
    return value


def _until_field(raw: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise _fail("UNTIL 不是 ISO 8601 时间") from None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse(text: str) -> ScheduleSpec:
    """解析 `RRULE:...` 文本；键大小写不敏感，未列出的键拒绝。"""
    body = text.strip()
    if body.upper().startswith("RRULE:"):
        body = body[6:]
    fields: dict[str, str] = {}
    for part in body.split(";"):
        part = part.strip()
        if not part:
            continue
        key, sep, value = part.partition("=")
        if not sep or not key.strip() or not value.strip():
            raise _fail(f"片段 {part!r} 不是 KEY=VALUE")
        fields[key.strip().upper()] = value.strip()

    unknown = set(fields) - {"FREQ", "BYHOUR", "BYMINUTE", "INTERVAL", "COUNT", "UNTIL"}
    if unknown:
        raise _fail(f"不支持的键 {', '.join(sorted(unknown))}")

    freq_raw = fields.get("FREQ", "").upper()
    if freq_raw not in ("HOURLY", "DAILY"):
        raise _fail("FREQ 只能是 HOURLY 或 DAILY")
    freq: Literal["hourly", "daily"] = FREQ_HOURLY if freq_raw == "HOURLY" else FREQ_DAILY

    hour: int | None = None
    if "BYHOUR" in fields:
        if freq != FREQ_DAILY:
            raise _fail("HOURLY 不支持 BYHOUR")
        hour = _int_field("BYHOUR", fields["BYHOUR"], 0, 23)
    elif freq == FREQ_DAILY:
        hour = DEFAULT_HOUR

    minute = _int_field("BYMINUTE", fields["BYMINUTE"], 0, 59) if "BYMINUTE" in fields else 0
    interval = (
        _int_field("INTERVAL", fields["INTERVAL"], 1, MAX_INTERVAL) if "INTERVAL" in fields else 1
    )
    count = _int_field("COUNT", fields["COUNT"], 1, MAX_COUNT) if "COUNT" in fields else None
    until = _until_field(fields["UNTIL"]) if "UNTIL" in fields else None
    return ScheduleSpec(
        freq=freq, hour=hour, minute=minute, interval=interval, count=count, until=until
    )


def describe(spec: ScheduleSpec) -> str:
    """一句话人话描述，给控制台列表用。"""
    if spec.freq == FREQ_HOURLY:
        base = f"每 {spec.interval} 小时的第 {spec.minute} 分"
    else:
        base = f"每 {spec.interval} 天 {spec.hour:02d}:{spec.minute:02d}"
    if spec.count is not None:
        base += f"，共 {spec.count} 次"
    if spec.until is not None:
        base += f"，截止 {spec.until.astimezone():%Y-%m-%d %H:%M}"
    return base


def next_occurrence(spec: ScheduleSpec, *, after: datetime) -> datetime | None:
    """`after` 之后的下一次触发（UTC）；用完次数或超过截止时间返回 None。

    按本机时区解释 BYHOUR/BYMINUTE，再换算回 UTC 存储。
    """
    if after.tzinfo is None:
        raise ValueError("after 必须是带时区的时间")
    local = after.astimezone().replace(second=0, microsecond=0)
    if spec.freq == FREQ_HOURLY:
        candidate = local.replace(minute=spec.minute)
        if candidate <= local:
            candidate += timedelta(hours=spec.interval)
    else:
        hour = spec.hour if spec.hour is not None else DEFAULT_HOUR
        candidate = local.replace(hour=hour, minute=spec.minute)
        if candidate <= local:
            candidate += timedelta(days=spec.interval)

    moment = candidate.astimezone(UTC)
    if spec.count is not None and spec.occurrences >= spec.count:
        return None
    if spec.until is not None and moment > spec.until:
        return None
    return moment
