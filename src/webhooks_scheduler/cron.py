"""A small 5-field cron expression parser (minute hour day-of-month month
day-of-week), evaluated in UTC.

Supports `*`, lists (`1,15`), ranges (`1-5`), steps (`*/10`, `1-30/2`) and
three-letter month/day aliases. Day-of-week 0 and 7 both mean Sunday.
When both day-of-month and day-of-week are restricted, a day matches if
either matches (standard Vixie cron behaviour).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

_MONTH_ALIASES = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_DOW_ALIASES = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}
_SEARCH_STEPS = 400_000


def _value(token: str, aliases: dict[str, int] | None) -> int:
    tok = token.strip().lower()
    if aliases and tok in aliases:
        return aliases[tok]
    try:
        return int(tok)
    except ValueError as exc:
        raise ValueError(f"invalid cron value: {token!r}") from exc


def _parse_field(
    spec: str, lo: int, hi: int, aliases: dict[str, int] | None = None
) -> tuple[set[int], bool]:
    spec = spec.strip()
    if not spec:
        raise ValueError("empty cron field")
    restricted = spec != "*"
    values: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"empty item in cron field {spec!r}")
        step = 1
        base = part
        if "/" in part:
            base, step_text = part.split("/", 1)
            try:
                step = int(step_text)
            except ValueError as exc:
                raise ValueError(f"invalid step in {part!r}") from exc
            if step <= 0:
                raise ValueError(f"step must be positive in {part!r}")
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a, b = base.split("-", 1)
            start, end = _value(a, aliases), _value(b, aliases)
        else:
            start = end = _value(base, aliases)
        if start < lo or end > hi or start > end:
            raise ValueError(f"cron value out of range [{lo}, {hi}]: {part!r}")
        values.update(range(start, end + 1, step))
    return values, restricted


class CronExpr:
    """A parsed cron expression in UTC."""

    __slots__ = (
        "_dom_restricted",
        "_dow_restricted",
        "days_of_month",
        "days_of_week",
        "expression",
        "hours",
        "minutes",
        "months",
    )

    def __init__(
        self,
        expression: str,
        minutes: set[int],
        hours: set[int],
        days_of_month: set[int],
        months: set[int],
        days_of_week: set[int],
        dom_restricted: bool,
        dow_restricted: bool,
    ) -> None:
        self.expression = expression
        self.minutes = minutes
        self.hours = hours
        self.days_of_month = days_of_month
        self.months = months
        self.days_of_week = days_of_week
        self._dom_restricted = dom_restricted
        self._dow_restricted = dow_restricted

    @classmethod
    def parse(cls, expression: str) -> CronExpr:
        fields = expression.strip().split()
        if len(fields) != 5:
            raise ValueError(
                f"cron expression must have 5 fields, got {len(fields)}: {expression!r}"
            )
        minutes, _ = _parse_field(fields[0], 0, 59)
        hours, _ = _parse_field(fields[1], 0, 23)
        dom, dom_restricted = _parse_field(fields[2], 1, 31)
        months, _ = _parse_field(fields[3], 1, 12, _MONTH_ALIASES)
        dow_raw, dow_restricted = _parse_field(fields[4], 0, 7, _DOW_ALIASES)
        dows = {0 if v == 7 else v for v in dow_raw}
        return cls(expression, minutes, hours, dom, months, dows, dom_restricted, dow_restricted)

    @staticmethod
    def _cron_dow(dt: datetime) -> int:
        # Python: Mon=0..Sun=6. Cron: Sun=0, Mon=1..Sat=6.
        return (dt.weekday() + 1) % 7

    def _day_matches(self, dt: datetime) -> bool:
        dom_ok = dt.day in self.days_of_month
        dow_ok = self._cron_dow(dt) in self.days_of_week
        if self._dom_restricted and self._dow_restricted:
            return dom_ok or dow_ok
        if self._dom_restricted:
            return dom_ok
        if self._dow_restricted:
            return dow_ok
        return True

    def matches(self, dt: datetime) -> bool:
        return (
            dt.minute in self.minutes
            and dt.hour in self.hours
            and dt.month in self.months
            and self._day_matches(dt)
        )

    def next_after(self, after: datetime) -> datetime:
        """First matching minute strictly after `after` (UTC)."""
        dt = after.astimezone(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
        for _ in range(_SEARCH_STEPS):
            if dt.month not in self.months:
                if dt.month == 12:
                    dt = dt.replace(year=dt.year + 1, month=1, day=1, hour=0, minute=0)
                else:
                    dt = dt.replace(month=dt.month + 1, day=1, hour=0, minute=0)
                continue
            if not self._day_matches(dt):
                dt = (dt + timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if dt.hour not in self.hours:
                dt = (dt + timedelta(hours=1)).replace(minute=0)
                continue
            if dt.minute not in self.minutes:
                dt = dt + timedelta(minutes=1)
                continue
            return dt
        raise ValueError(f"cron expression has no match in search window: {self.expression!r}")


def parse_cron(expression: str) -> CronExpr:
    return CronExpr.parse(expression)
