"""Account-scoped evidence for suggested durations, weekday capacity and goal checks."""
import datetime as dt
import math
from collections import defaultdict
from statistics import median

from sqlalchemy import func, select

from ..models import Action, ActionStatus, GoalSnapshot, Task
from .progress import comparison_problem

HISTORY_DAYS = 56
MIN_DAYS = 3


class History:
    def __init__(self):
        self.sessions = defaultdict(list)
        self.days = defaultdict(list)
        self.effort = defaultdict(lambda: [0] * 4)

    @classmethod
    async def load(cls, db, uid, today):
        history = cls()
        rows = await db.execute(select(
            func.coalesce(Task.goal_id, Action.goal_id), func.date(Action.done_at),
            Action.original_minutes, Action.actual_minutes,
        ).outerjoin(Task, (Task.id == Action.task_id) & (Task.user_id == uid)).where(
            Action.user_id == uid, Action.status == ActionStatus.done,
            Action.done_at >= today - dt.timedelta(days=HISTORY_DAYS), Action.done_at < today))
        for gid, day, original, actual in rows:
            day = dt.date.fromisoformat(day)
            history.days[day].append(actual)
            if not gid or not actual:
                continue
            if original and original > 0:
                history.sessions[gid].append((day, original, actual))
            week = ((today - day).days - 1) // 7
            if week < 4:
                history.effort[gid][week] += actual
        return history

    def duration(self, gid, base):
        # Give each observed day equal weight, even if many check-ins occurred on one day.
        samples = defaultdict(list)
        for day, original, actual in self.sessions.get(gid, ()):
            if base / 2 <= original <= base * 2:
                samples[day].append(actual)
        if len(samples) < MIN_DAYS:
            return base, None
        typical = round(median(median(times) for times in samples.values()))
        minutes = max(math.ceil(base / 2), min(typical, base * 2, 240))
        return minutes, {"base": base, "days": len(samples), "typical": typical}

    def weekday(self, weekday, fallback):
        days = [times for day, times in self.days.items() if day.weekday() == weekday]
        complete = [sum(times) for times in days if None not in times]
        count = (min(5, math.floor(median(map(len, days)))) if len(days) >= MIN_DAYS else fallback)
        minutes = min(1440, round(median(complete))) if len(complete) >= MIN_DAYS else None
        return {"count": count, "minutes": minutes, "days": len(days), "recorded": len(complete)}

    async def flat_goals(self, db, uid, goals, today):
        """Prompt a review, never label the goal unproductive or modify its schedule."""
        eligible = {gid for gid, weeks in self.effort.items()
                    if sum(weeks) >= 120 and sum(n > 0 for n in weeks) >= 3 and gid in goals
                    and goals[gid]["status"] == "active" and goals[gid]["tracking"] != "habit"
                    and goals[gid]["progress"] < 1}
        if not eligible:
            return {}
        dates = [today - dt.timedelta(days=7 * n) for n in range(1, 5)]
        rows = await db.execute(select(GoalSnapshot.goal_id, GoalSnapshot.actual, GoalSnapshot.plan).where(
            GoalSnapshot.user_id == uid, GoalSnapshot.goal_id.in_(eligible), GoalSnapshot.day.in_(dates)))
        observations = defaultdict(list)
        for gid, actual, plan in rows:
            goal = goals[gid]
            if (plan.get("status") == "active" and plan.get("task_count") == goal["task_count"]
                    and not comparison_problem(plan, goal)):
                observations[gid].append(actual)
        result = {}
        for gid, values in observations.items():
            values.append(round(goals[gid]["progress"] * 100, 1))
            if len(values) == 5 and max(values) - min(values) < 1:
                result[gid] = {"minutes": sum(self.effort[gid]), "weeks": sum(n > 0 for n in self.effort[gid])}
        return result
