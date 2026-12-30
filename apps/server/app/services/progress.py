"""One progress calculation for goal pages, task cards, MCP and reviews."""
import datetime as dt
import hashlib
import json
from collections import defaultdict

from sqlalchemy import func, or_, select

from ..models import Action, ActionStatus, Goal, GoalStatus, Task, TaskStatus


def comparison_problem(before, after):
    """Missing older plans cannot acquire a new task tree retroactively."""
    if any(before.get(k) != after.get(k) for k in ("tracking", "unit", "target", "deadline")):
        return "目标口径或截止日已变化"
    if before.get("start_date") and after.get("start_date") and before["start_date"] != after["start_date"]:
        return "目标起始日已变化"
    if after.get("tracking") == "plan":
        if (before.get("task_count") != after.get("task_count") or
                (not after.get("task_count") and before.get("direct_total") != after.get("direct_total"))):
            return "参与计算的任务或待办数量已变化"
        if before.get("plan_version") != after.get("plan_version"):
            if not before.get("plan_version") or not after.get("plan_version"):
                return "旧快照缺少任务版本"
            return "参与计算的任务或待办已替换"
    return None


def expected_percent(start, deadline, day, tracking):
    if tracking == "habit":
        return round((day.weekday() + 1) * 100 / 7, 1)
    if not deadline:
        return None
    if day >= deadline:
        return 100.0
    return round(100 * max(0, (day - start).days) / (deadline - start).days, 1)


class Progress:
    def __init__(self, tasks, counts, goal_id=None):
        self.goal_id = goal_id
        self.tasks = {t.id: t for t in tasks}
        self.children = defaultdict(list)
        self.roots = defaultdict(list)
        self.task_counts = {}
        self.sessions = {}
        self.direct = {}
        self.days = defaultdict(set)
        self.rates = {}
        for task in tasks:
            if task.parent_task_id:
                self.children[task.parent_task_id].append(task)
            else:
                self.roots[task.goal_id].append(task)
        for task_id, goal_id, session, done, total in counts:
            if task_id and session:
                self.sessions[task_id] = done
            elif task_id:
                self.task_counts[task_id] = (done, total)
            elif goal_id:
                self.direct[goal_id] = (done, total)

    @classmethod
    async def load(cls, db, user_id, *, goal_id=None):
        tree = select(Task).where(Task.user_id == user_id)
        linked = or_(Action.task_id.is_not(None), Action.goal_id.is_not(None))
        if goal_id is not None:
            # A single review needs only this tree, including its contributing leaves.
            tree = tree.where(Task.goal_id == goal_id)
            linked = or_(Action.task_id.in_(tree.with_only_columns(Task.id)),
                         (Action.task_id.is_(None) & (Action.goal_id == goal_id)))
        tasks = (await db.scalars(tree.order_by(Task.priority, Task.order, Task.id))).all()
        counts = await db.execute(select(
            Action.task_id, Action.goal_id, Action.session_only,
            func.count().filter(Action.status == ActionStatus.done), func.count()
        ).where(Action.user_id == user_id, Action.status != ActionStatus.given_up, linked)
          .group_by(Action.task_id, Action.goal_id, Action.session_only))
        return cls(tasks, counts, goal_id)

    def task(self, t):
        if t.id not in self.rates:
            children = self.children[t.id]
            done, total = self.task_counts.get(t.id, (0, 0))
            if t.status == TaskStatus.done:
                rate = 1.0
            elif children:
                rate = sum(self.task(k)[0] for k in children) / len(children)
            elif t.needs_confirmation:
                # The user reopened a completed checklist. Its history is still valid,
                # but checking every old item cannot automatically close it again.
                rate = 0.0
            else:
                rate = done / total if total else 0
            started = t.status == TaskStatus.doing or rate > 0 or self.sessions.get(t.id, 0) > 0 or any(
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

    async def plan_versions(self, db, uid, goal_ids):
        """Capture the work defining progress, independently of database IDs and completion state."""
        if not goal_ids:
            return {}

        def digest(values):
            raw = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
            return hashlib.sha256(raw.encode()).hexdigest()

        def stamp(created):
            return created.replace(tzinfo=None).isoformat(timespec="microseconds")

        # Restore assigns new primary keys. Stable creation times and labels also
        # distinguish a deleted and re-created item occupying its predecessor's ID.
        branches = {t.id: digest([stamp(t.created_at), t.granularity.value, t.title])
                    for t in self.tasks.values() if t.goal_id in goal_ids}
        parts = defaultdict(list)
        for tid, value in branches.items():
            task = self.tasks[tid]
            parts[task.goal_id].append(digest(["task", branches.get(task.parent_task_id), value]))
        leaves = {tid for tid in branches if not self.children[tid] and tid in self.task_counts}
        direct = {gid for gid in goal_ids if not self.roots[gid] and gid in self.direct}
        if leaves or direct:
            rows = await db.execute(select(Action.task_id, Action.goal_id, Action.title, Action.created_at).where(
                Action.user_id == uid, Action.status != ActionStatus.given_up, Action.session_only.is_(False),
                or_(Action.task_id.in_(leaves), (Action.task_id.is_(None) & Action.goal_id.in_(direct)))))
            for tid, gid, title, created in rows:
                owner = self.tasks[tid].goal_id if tid else gid
                parts[owner].append(digest(["action", branches.get(tid), stamp(created), title]))
        return {gid: digest(sorted(parts[gid])) for gid in goal_ids}

    async def goals(self, db, user_id, day, *, versions=True):
        query = select(Goal).where(Goal.user_id == user_id)
        if self.goal_id is not None:
            query = query.where(Goal.id == self.goal_id)
        goals = (await db.scalars(query.order_by(Goal.created_at.desc()))).all()
        if any(g.tracking == "habit" for g in goals):
            monday = day - dt.timedelta(days=day.weekday())
            daily = select(Action.task_id, Action.goal_id, func.substr(Action.done_at, 1, 10)).where(
                Action.user_id == user_id, Action.status == ActionStatus.done,
                Action.done_at >= monday, Action.done_at < day + dt.timedelta(days=1))
            if self.goal_id is not None:
                daily = daily.where(or_(Action.task_id.in_(self.tasks.keys()),
                                        (Action.task_id.is_(None) & (Action.goal_id == self.goal_id))))
            dates = await db.execute(daily)
            for task_id, goal_id, date in dates:
                owner = self.tasks[task_id].goal_id if task_id in self.tasks else goal_id
                self.days[owner].add(date)
        sizes = defaultdict(int)
        for task in self.tasks.values():
            sizes[task.goal_id] += 1
        stamps = await self.plan_versions(db, user_id, {g.id for g in goals if g.tracking == "plan"}) if versions else {}
        return [{**self.describe(g, sizes[g.id], day), "plan_version": stamps.get(g.id)} for g in goals]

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
            "version": g.updated_at.replace(tzinfo=None).isoformat(timespec="microseconds"),
            "dimension": g.dimension, "start_date": start.isoformat(), "status": g.status.value,
            "deadline": deadline.isoformat() if deadline else None, "tracking": g.tracking,
            "priority_month": g.priority_month.isoformat() if g.priority_month == day.replace(day=1) else None,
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
