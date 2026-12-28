"""Local calendar periods shared by the timeline and editable reports."""
from __future__ import annotations

from calendar import monthrange
import datetime as dt


def period_key(day: dt.date, view: str) -> str:
    if view == "day":
        return day.isoformat()
    if view == "week":
        iso = day.isocalendar()
        return f"{iso[0]:04d}-W{iso[1]:02d}"
    if view == "month":
        return f"{day.year:04d}-{day.month:02d}"
    return f"{day.year:04d}"


def period_range(day: dt.date, view: str) -> tuple[dt.date, dt.date]:
    if view == "day":
        return day, day + dt.timedelta(days=1)
    if view == "week":
        start = day - dt.timedelta(days=day.weekday())
        return start, start + dt.timedelta(days=7)
    if view == "month":
        start = day.replace(day=1)
        nxt = (start + dt.timedelta(days=32)).replace(day=1)
        return start, nxt
    return dt.date(day.year, 1, 1), dt.date(day.year + 1, 1, 1)


WEEKDAY_CN = "一二三四五六日"


def period_label(start: dt.date, end: dt.date, view: str) -> str:
    """Readable name for a `[start, end)` period (end is exclusive)."""
    last = end - dt.timedelta(days=1)
    if view == "day":
        return f"{start.month} 月 {start.day} 日 周{WEEKDAY_CN[start.weekday()]}"
    if view == "week":
        same_year = start.year == last.year
        left = f"{start.month}/{start.day}" if same_year else f"{start.year}/{start.month}/{start.day}"
        right = f"{last.month}/{last.day}" if same_year else f"{last.year}/{last.month}/{last.day}"
        return f"{left} – {right}"
    if view == "month":
        return f"{start.year} 年 {start.month} 月"
    return f"{start.year} 年"


def shift(day: dt.date, view: str, steps: int) -> dt.date | None:
    """Keep the selected weekday or day-of-month, even across an ISO year."""
    if view in ("month", "year"):
        year, month = divmod(day.year * 12 + day.month - 1 + steps * (12 if view == "year" else 1), 12)
        if not 1 <= year <= 9998:
            return None
        return dt.date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))
    ordinal = day.toordinal() + steps * (7 if view == "week" else 1)
    if 1 <= ordinal < dt.date(9999, 1, 1).toordinal():
        return dt.date.fromordinal(ordinal)
    return None
