"""Health baseline estimation from record fields (design §3.2 input #4)."""
from __future__ import annotations

import datetime as dt
import statistics

from ..models import Entry, EntryCategory


def _num(extra: dict | None, *keys: str) -> float | None:
    if not extra:
        return None
    for k in keys:
        v = extra.get(k)
        if isinstance(v, (int, float)):
            return float(v)
    return None


def estimate_health(entries: list[Entry], days: int = 90) -> dict:
    """Summarize authorized observations in the local-date window."""
    today = dt.date.today()
    cutoff = today - dt.timedelta(days=days - 1)
    entries = [
        e for e in entries if cutoff <= e.created_at.date() <= today
        and e.primary_category in (EntryCategory.exercise, EntryCategory.routine, EntryCategory.diet)
    ]

    exercise_minutes = 0.0
    high_intensity = 0
    sleep_hours: list[float] = []
    diet_scores: list[float] = []
    for e in entries:
        extra = e.extra_json or {}
        if e.primary_category == EntryCategory.exercise:
            m = _num(extra, "minutes", "duration", "时长")
            exercise_minutes += m if m is not None else 0.0
            if str(extra.get("intensity", extra.get("强度", ""))) in ("high", "高"):
                high_intensity += 1
        elif e.primary_category == EntryCategory.routine:
            s = _num(extra, "sleep_hours", "睡眠时长", "sleep")
            if s is not None:
                sleep_hours.append(s)
        elif e.primary_category == EntryCategory.diet:
            d = _num(extra, "health", "健康度")
            if d is not None:
                diet_scores.append(d)

    n = max(1, days / 7)
    weekly_exercise = exercise_minutes / n  # minutes per week over window
    avg_sleep = statistics.mean(sleep_hours) if sleep_hours else None
    avg_diet = statistics.mean(diet_scores) if diet_scores else None

    score = 5.0
    score += min(3.0, weekly_exercise / 45)          # up to +3: >=135min/week
    score -= min(1.5, abs(avg_sleep - 7.5) * 1.5) if avg_sleep else 0.0
    score += (avg_diet - 3) * 0.8 if avg_diet is not None else 0.0
    score += 0.3 if high_intensity >= 4 else 0.0
    score = max(1.0, min(10.0, round(score, 1)))

    return {
        "score": score if entries else None,
        "window_days": days,
        "observed_days": len({e.created_at.date() for e in entries}),
        "weekly_exercise_minutes": round(weekly_exercise),
        "avg_sleep_hours": round(avg_sleep, 1) if avg_sleep else None,
        "avg_diet_health": round(avg_diet, 1) if avg_diet is not None else None,
        "sample_size": len(entries),
    }
