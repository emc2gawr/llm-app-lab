"""`lab.core.schedule`：RRULE 子集解析、人话描述、下一次触发时间。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from lab.core.schedule import describe, next_occurrence, parse


def test_daily_rule_defaults_to_nine_in_the_morning() -> None:
    spec = parse("RRULE:FREQ=DAILY")

    assert spec.freq == "daily"
    assert (spec.hour, spec.minute, spec.interval) == (9, 0, 1)


def test_rule_fields_are_read_case_insensitively() -> None:
    spec = parse("rrule:freq=daily;byhour=7;byminute=5;interval=2")

    assert (spec.hour, spec.minute, spec.interval) == (7, 5, 2)


def test_hourly_rule_reads_minute_and_interval() -> None:
    spec = parse("RRULE:FREQ=HOURLY;BYMINUTE=10;INTERVAL=3")

    assert spec.freq == "hourly"
    assert (spec.minute, spec.interval) == (10, 3)


def test_count_and_until_are_parsed() -> None:
    spec = parse("RRULE:FREQ=DAILY;COUNT=5;UNTIL=2026-12-10T00:00:00Z")

    assert spec.count == 5
    assert spec.until == datetime(2026, 12, 10, tzinfo=UTC)


@pytest.mark.parametrize(
    "text",
    [
        "RRULE:FREQ=WEEKLY",
        "RRULE:FREQ=HOURLY;BYHOUR=9",
        "RRULE:FREQ=DAILY;BYHOUR=24",
        "RRULE:FREQ=DAILY;BYMINUTE=60",
        "RRULE:FREQ=DAILY;INTERVAL=0",
        "RRULE:FREQ=DAILY;COUNT=0",
        "RRULE:FREQ=DAILY;BOGUS=1",
        "RRULE:FREQ=DAILY;UNTIL=不是时间",
    ],
)
def test_invalid_rules_are_rejected(text: str) -> None:
    with pytest.raises(ValueError, match="日程不合法"):
        parse(text)


def test_description_is_human_readable() -> None:
    assert describe(parse("RRULE:FREQ=DAILY;BYHOUR=9")) == "每 1 天 09:00"
    assert describe(parse("RRULE:FREQ=HOURLY;BYMINUTE=5;COUNT=3")) == "每 1 小时的第 5 分，共 3 次"


def test_next_daily_occurrence_keeps_the_local_wall_clock() -> None:
    spec = parse("RRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0")
    after = datetime(2026, 12, 3, 6, 0, tzinfo=UTC)

    nxt = next_occurrence(spec, after=after)

    assert nxt is not None and nxt > after
    local = nxt.astimezone()
    assert (local.hour, local.minute) == (9, 0)


def test_next_hourly_occurrence_lands_on_the_configured_minute() -> None:
    spec = parse("RRULE:FREQ=HOURLY;BYMINUTE=5")
    after = datetime(2026, 12, 3, 6, 7, tzinfo=UTC)

    nxt = next_occurrence(spec, after=after)

    assert nxt is not None and nxt > after
    assert nxt.astimezone().minute == 5


def test_next_daily_occurrence_respects_the_day_interval() -> None:
    spec = parse("RRULE:FREQ=DAILY;BYHOUR=9;INTERVAL=3")
    after = datetime(2026, 12, 3, 6, 0, tzinfo=UTC)

    first = next_occurrence(spec, after=after)
    assert first is not None
    second = next_occurrence(spec, after=first)

    assert second is not None
    assert second - first == timedelta(days=3)


def test_finished_rules_have_no_next_occurrence() -> None:
    after = datetime(2026, 12, 3, 6, 0, tzinfo=UTC)
    counted = parse("RRULE:FREQ=DAILY;COUNT=1")
    object.__setattr__(counted, "occurrences", 1)
    expired = parse("RRULE:FREQ=DAILY;UNTIL=2026-12-01T00:00:00Z")

    assert next_occurrence(counted, after=after) is None
    assert next_occurrence(expired, after=after) is None
