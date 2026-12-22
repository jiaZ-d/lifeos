"""One progress calculation for goal pages, task cards, MCP and reviews."""
import datetime as dt
from collections import defaultdict

from sqlalchemy import func, or_, select

from ..models import Action, ActionStatus, Goal, GoalStatus, Task, TaskStatus


def expected_percent(start, deadline, day, tracking):
    if tracking == "habit":
        return round((day.weekday() + 1) * 100 / 7, 1)
    if not deadline:
        return None
    if day >= deadline:
        return 100.0
    return round(100 * max(0, (day - start).days) / (deadline - start).days, 1)


class Progress:
    def __init__(self, tasks, counts):
        self.tasks = {t.id: t for t in tasks}
        self.children = defaultdict(list)
        self.roots = defaultdict(list)
        self.task_counts = {}
        self.direct = {}
        self.days = defaultdict(set)
        self.rates = {}
        for task in tasks:
            if task.parent_task_id:
                self.children[task.parent_task_id].append(task)
            else:
                self.roots[task.goal_id].append(task)
        for task_id, goal_id, done, total in counts:
            if task_id:
                self.task_counts[task_id] = (done, total)
            elif goal_id:
                self.direct[goal_id] = (done, total)

    @classmethod
    async def load(cls, db, user_id):
        tasks = (await db.scalars(select(Task).where(Task.user_id == user_id)
                                  .order_by(Task.priority, Task.order, Task.id))).all()
        counts = await db.execute(select(
            Action.task_id, Action.goal_id, func.count().filter(Action.status == ActionStatus.done), func.count()
        ).where(Action.user_id == user_id, Action.status != ActionStatus.given_up,
                or_(Action.task_id.is_not(None), Action.goal_id.is_not(None)))
          .group_by(Action.task_id, Action.goal_id))
        return cls(tasks, counts)

    def task(self, t):
        if t.id not in self.rates:
            children = self.children[t.id]
            done, total = self.task_counts.get(t.id, (0, 0))
            if t.status == TaskStatus.done:
                rate = 1.0
            elif children:
                rate = sum(self.task(k)[0] for k in children) / len(children)
            else:
                rate = done / total if total else 0
            started = t.status == TaskStatus.doing or rate > 0 or any(
                self.task(k)[1] != TaskStatus.backlog for k in children)
            status = TaskStatus.done if rate == 1 else TaskStatus.doing if started else TaskStatus.backlog
            self.rates[t.id] = (rate, status)
        return self.rates[t.id]

    def unfinished_leaves(self, tasks):
        """Only incomplete branches can contribute to a review or plan."""
        for task in tasks:
            if self.task(task)[1] == TaskStatus.done:
                continue
            if self.children[task.id]:
                yield from self.unfinished_leaves(self.children[task.id])
            else:
                yield task

    def actionable_tasks(self, goals):
        for goal_id, roots in self.roots.items():
            if goal_id is not None:
                goal = goals.get(goal_id)
                if not goal or goal["status"] != "active" or goal["column"] == "done":
                    continue
            yield from self.unfinished_leaves(roots)

    async def goals(self, db, user_id, day):
        goals = (await db.scalars(select(Goal).where(Goal.user_id == user_id)
                                  .order_by(Goal.created_at.desc()))).all()
        if any(g.tracking == "habit" for g in goals):
            monday = day - dt.timedelta(days=day.weekday())
            dates = await db.execute(select(Action.task_id, Action.goal_id, func.substr(Action.done_at, 1, 10)).where(
                Action.user_id == user_id, Action.status == ActionStatus.done,
                Action.done_at >= monday, Action.done_at < day + dt.timedelta(days=1)))
            for task_id, goal_id, date in dates:
                owner = self.tasks[task_id].goal_id if task_id in self.tasks else goal_id
                self.days[owner].add(date)
        sizes = defaultdict(int)
        for task in self.tasks.values():
            sizes[task.goal_id] += 1
        return [self.describe(g, sizes[g.id], day) for g in goals]

    def describe(self, g, size, day):
        roots = self.roots[g.id]
        done, total = self.direct.get(g.id, (0, 0))
        value = len(self.days[g.id]) if g.tracking == "habit" else g.current_value
        if g.status == GoalStatus.done:
            rate = 1.0
        elif g.tracking != "plan":
            rate = min(1.0, value / g.target)
        elif roots:
            rate = sum(self.task(t)[0] for t in roots) / len(roots)
        else:
            rate = done / total if total else 0.0
        started = rate > 0 or any(self.task(t)[1] == TaskStatus.doing for t in roots)
        deadline = g.deadline.date() if isinstance(g.deadline, dt.datetime) else g.deadline
        start = g.created_at.date()
        expected = expected_percent(start, deadline, day, g.tracking)
        actual = round(rate * 100, 1)
        leaf = next(self.unfinished_leaves(roots), None)
        return {
            "id": g.id, "title": g.title, "description": g.description, "category": g.category,
            "dimension": g.dimension, "start_date": start.isoformat(), "status": g.status.value,
            "deadline": deadline.isoformat() if deadline else None, "tracking": g.tracking,
            "current_value": value, "target": g.target, "unit": g.unit,
            "task_count": size, "direct_done": done, "direct_total": total,
            "progress": round(rate, 3), "expected": expected,
            "gap": None if expected is None else round(actual - expected, 1),
            "column": "done" if rate == 1 else "doing" if started else "backlog",
            "next_task_id": leaf.id if leaf else None, "next_task": leaf.title if leaf else None,
        }


async def goal_list(db, user_id):
    progress = await Progress.load(db, user_id)
    return await progress.goals(db, user_id, dt.date.today())
