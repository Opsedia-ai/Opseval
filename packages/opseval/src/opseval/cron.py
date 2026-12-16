# SPDX-License-Identifier: Apache-2.0
"""Five-field cron expressions for schedules (ADR-0064), in-house and dependency-free.

``minute hour day-of-month month day-of-week``, each ``*``, a number, a range ``a-b``, a list
``a,b`` or a step ``*/n`` / ``a-b/n``. Day of week is 0-6 from Sunday (7 is Sunday too). As in
classic cron, when both day fields are restricted a day matching either one matches.

Times are worked out in the schedule's time zone and returned in UTC. Anything else (names
like ``MON``, ``@daily``, a sixth field) is refused when the schedule is saved, never guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

FIELDS = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day of month", 1, 31),
    ("month", 1, 12),
    ("day of week", 0, 7),
)
SEARCH_DAYS = 366 * 5
"""How far a slot is looked for: past it (``0 0 30 2 *``) the expression never fires, which is
refused when it is saved."""


class CronError(ValueError):
    """An expression Opseval will not guess at."""


@dataclass(frozen=True)
class Cron:
    expression: str
    minutes: tuple[int, ...]
    hours: tuple[int, ...]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    days_restricted: bool
    weekdays_restricted: bool

    def day_matches(self, day: date) -> bool:
        if day.month not in self.months:
            return False
        dom = day.day in self.days
        dow = (day.isoweekday() % 7) in self.weekdays
        if self.days_restricted and self.weekdays_restricted:
            return dom or dow
        return dom and dow


def _field(text: str, name: str, low: int, high: int) -> tuple[set[int], bool]:
    values: set[int] = set()
    for part in text.split(","):
        if not part:
            raise CronError(f"{name}: an empty item")
        base, _, step_text = part.partition("/")
        step = 1
        if step_text:
            if not step_text.isdigit() or int(step_text) == 0:
                raise CronError(f"{name}: step {step_text!r} is not a positive number")
            step = int(step_text)
        if base == "*":
            start, end = low, high
        elif "-" in base:
            a, _, b = base.partition("-")
            if not (a.isdigit() and b.isdigit()):
                raise CronError(f"{name}: {base!r} is not a range of numbers")
            start, end = int(a), int(b)
            if start > end:
                raise CronError(f"{name}: range {base!r} runs backwards")
        elif base.isdigit():
            start = int(base)
            end = high if step_text else start
        else:
            raise CronError(f"{name}: {base!r} is not a number, a range or *")
        if start < low or end > high:
            raise CronError(f"{name}: {part!r} is outside {low}-{high}")
        values.update(range(start, end + 1, step))
    return values, text != "*"


def parse(expression: str) -> Cron:
    parts = expression.split()
    if len(parts) != 5:
        raise CronError(
            f"a schedule needs five fields (minute hour day-of-month month day-of-week), "
            f"got {len(parts)}"
        )
    parsed = [
        _field(p, name, low, high) for p, (name, low, high) in zip(parts, FIELDS, strict=True)
    ]
    weekdays = {0 if d == 7 else d for d in parsed[4][0]}
    cron = Cron(
        expression=" ".join(parts),
        minutes=tuple(sorted(parsed[0][0])),
        hours=tuple(sorted(parsed[1][0])),
        days=frozenset(parsed[2][0]),
        months=frozenset(parsed[3][0]),
        weekdays=frozenset(weekdays),
        days_restricted=parsed[2][1],
        weekdays_restricted=parsed[4][1],
    )
    if next_after(cron, datetime(2000, 1, 1, tzinfo=UTC), "UTC") is None:
        raise CronError(f"{expression!r} never fires")
    return cron


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise CronError(f"unknown time zone {name!r}") from exc


def _at(day: date, hour: int, minute: int, tz: ZoneInfo) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz).astimezone(UTC)


def next_after(cron: Cron, after: datetime, tz_name: str) -> datetime | None:
    """The first slot strictly after ``after`` (UTC), or ``None`` within the search window."""
    tz = zone(tz_name)
    local = after.astimezone(tz)
    day = local.date()
    for _ in range(SEARCH_DAYS):
        if cron.day_matches(day):
            for hour in cron.hours:
                for minute in cron.minutes:
                    slot = _at(day, hour, minute, tz)
                    if slot > after:
                        return slot
        day += timedelta(days=1)
    return None


def latest_between(cron: Cron, after: datetime, until: datetime, tz_name: str) -> datetime | None:
    """The latest slot in ``(after, until]``: after an outage, a missed schedule runs once,
    not once per slot it missed (ADR-0064)."""
    if until <= after:
        return None
    tz = zone(tz_name)
    day = until.astimezone(tz).date()
    first = after.astimezone(tz).date() - timedelta(days=1)
    while day >= first:
        if cron.day_matches(day):
            for hour in reversed(cron.hours):
                for minute in reversed(cron.minutes):
                    slot = _at(day, hour, minute, tz)
                    if after < slot <= until:
                        return slot
        day -= timedelta(days=1)
    return None


__all__ = ["Cron", "CronError", "latest_between", "next_after", "parse", "zone"]
