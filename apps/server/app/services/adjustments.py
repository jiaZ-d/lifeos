"""Two-day local scheduling. Open work only, explicit dependencies and hard limits."""
from __future__ import annotations

import calendar
import datetime as dt
import hashlib
from collections import defaultdict
from statistics import median

from fastapi import HTTPException
from sqlalchemy import func, select

from ..models import Action, ActionStatus, FocusTimer, Goal, Granularity, Task, User, WeekFocus
from .adaptive import HISTORY_DAYS, MIN_DAYS
from .plan_receipts import version
from .prompts import canonical


def choose(items, capacity, minimum):
    """Find the highest-priority feasible subset, including each selected step's prerequisites.

    One optional predecessor per step gives a forest. In depth-first order, skipping a
    node skips its entire subtree. The DP holds one preference mask per minute value.
    """
    if not items:
        return set()
    by_id = {item["id"]: item for item in items}
    children = defaultdict(list)
    for row in items:
        children[row["after"]].append(row["id"])
    ordered, ends = [], {}
    stack = [(root, False) for root in reversed(children[None])]
    while stack:
        node, exiting = stack.pop()
        if exiting:
            ends[node] = len(ordered)
        else:
            ordered.append(node)
            stack.append((node, True))
            stack.extend((child, False) for child in reversed(children[node]))
    if len(ordered) != len(items):
        raise HTTPException(422, "先后关系形成了循环，请检查每一步的前置待办。")

    fixed = {item["id"] for item in items if item["fixed"]}
    for key in reversed(ordered):
        parent = by_id[key]["after"]
        if key in fixed and parent is not None:
            if parent not in fixed:
                by_id[parent]["fixed"] = "锁定项的前置步骤"
            fixed.add(parent)
    if sum(by_id[k]["minutes"] for k in fixed) > capacity:
        return fixed
    if sum(i["minutes"] for i in items) <= capacity:
        return set(by_id)
    ranks = sorted(items, key=lambda i: (not i["preferred"], i["due"] or "9999-12-31", i["priority"], i["id"]))
    weights = {row["id"]: 1 << (len(items) - j - 1) for j, row in enumerate(ranks)}
    states = defaultdict(dict)
    states[0][0] = 0
    for pos, key in enumerate(ordered):
        cost = by_id[key]["minutes"]
        following = states[pos + 1]
        skip = states[ends[key]]
        for used, score in states.pop(pos, {}).items():
            if key not in fixed and score > skip.get(used, -1):
                skip[used] = score
            if used + cost <= capacity:
                better = score | weights[key]
                if better > following.get(used + cost, -1):
                    following[used + cost] = better
    possibilities = states[len(ordered)]
    # If tomorrow cannot fit, show the smallest shortfall and block confirmation.
    best = max((score for used, score in possibilities.items() if used >= minimum), default=None)
    if best is None:
        best = possibilities[max(possibilities)]
    return {key for key, weight in weights.items() if best & weight}


def constraints(row, task_by_id, goal_by_id):
    due, seen = [], set()
    task = task_by_id.get(row.task_id)
    priority = task.priority if task else 2
    goal = goal_by_id.get(task.goal_id if task else row.goal_id)
    if goal and goal.deadline:
        due.append(goal.deadline.date())
    while task and task.id not in seen:
        seen.add(task.id)
        if task.due_date:
            date = task.due_date.date()
            # Generated monthly stages use the first day as a calendar bucket.
            if task.granularity == Granularity.month and task.parent_task_id and task.order and date.day == 1:
                date = date.replace(day=calendar.monthrange(date.year, date.month)[1])
            due.append(date)
        task = task_by_id.get(task.parent_task_id)
    return (min(due).isoformat() if due else None), priority


async def recent_durations(db, uid, day, actions, tasks):
    """Optional context for the human reader. Never alter the numbers being scheduled."""
    keys = {}
    for action in actions.values():
        task = tasks.get(action.task_id)
        goal = task.goal_id if task else action.goal_id
        if goal:
            keys[action.id] = (goal, action.title)
    if not keys:
        return {}

    rows = await db.execute(select(func.coalesce(Task.goal_id, Action.goal_id), Action.title,
                                   func.date(Action.done_at), Action.actual_minutes)
        .outerjoin(Task, (Task.id == Action.task_id) & (Task.user_id == uid))
        .where(Action.user_id == uid, Action.status == ActionStatus.done, Action.actual_minutes > 0,
               Action.title.in_({title for _, title in keys.values()}),
               Action.done_at >= day - dt.timedelta(days=HISTORY_DAYS), Action.done_at < day))
    sessions = defaultdict(lambda: defaultdict(list))
    for gid, title, date, minutes in rows:
        sessions[gid, title][date].append(minutes)
    durations = {}
    for key, dates in sessions.items():
        if len(dates) < MIN_DAYS:
            continue
        daily = [median(dates[d]) for d in sorted(dates)]
        durations[key] = {"days": len(daily), "typical": median(daily), "recent": daily[-3:]}
    return {aid: durations[key] for aid, key in keys.items() if key in durations}


async def preview(db, uid, day, options, *, show_history=False):
    tomorrow = day + dt.timedelta(days=1)
    limit = await db.scalar(select(User.daily_budget).where(User.id == uid))
    rows = (await db.scalars(select(Action).where(Action.user_id == uid, Action.date.in_([day, tomorrow]),
                              Action.status.in_([ActionStatus.open, ActionStatus.done])).order_by(Action.id))).all()
    actions = {a.id: a for a in rows if a.date == day and a.status == ActionStatus.open}
    done = sum(a.minutes for a in rows if a.date == day and a.status == ActionStatus.done)
    booked = [a for a in rows if a.date == tomorrow]
    reserved = sum(a.minutes for a in booked)
    reserved += sum(a.reserve_minutes or 0 for a in actions.values() if a.reserve_date == tomorrow)
    locked = set(options["locked"])
    preferred = set(options["preferred"])
    after = {edge["id"]: edge["after"] for edge in options["dependencies"]}
    if len(after) != len(options["dependencies"]):
        raise HTTPException(422, "每个待办只能选一个前置步骤。")
    if (locked | preferred | set(after) | set(after.values())) - actions.keys():
        raise HTTPException(409, "待办已更新，请刷新后重新计算。")
    tasks = {t.id: t for t in await db.scalars(select(Task).where(Task.user_id == uid))}
    goal_ids = {a.goal_id for a in actions.values()} | {tasks[a.task_id].goal_id for a in actions.values()
                                                        if a.task_id in tasks}
    goals = {g.id: g for g in await db.scalars(select(Goal).where(
        Goal.user_id == uid, Goal.id.in_(goal_ids - {None})))}
    focus = await db.scalar(select(WeekFocus.action_id).where(WeekFocus.user_id == uid, WeekFocus.focus_date == day))
    timer = await db.scalar(select(FocusTimer.action_id).where(FocusTimer.user_id == uid))
    items = []
    for a in actions.values():
        due, priority = constraints(a, tasks, goals)
        fixed = ("已分两天安排" if a.reserve_date else "今日重点" if a.id == focus else
                 "正在计时或计时已暂停" if a.id == timer else
                 "已到截止日" if due and due <= day.isoformat() else "重复待办" if a.recurrence else
                 "未估时，留在今天" if not a.minutes else "手动锁定" if a.id in locked else None)
        items.append({"id": a.id, "position": len(items), "title": a.title, "minutes": a.minutes, "version": version(a),
                      "due": due, "priority": priority, "preferred": a.id in preferred,
                      "fixed": fixed, "after": after.get(a.id)})
    remaining, next_limit = options["remaining"], options["tomorrow_limit"]
    if limit is not None:
        if not options.get("override_today"):
            remaining = min(remaining, max(0, limit - done))
        next_limit = limit if next_limit is None else min(limit, next_limit)
    total = sum(item["minutes"] for item in items)
    minimum = total - max(0, next_limit - reserved) if next_limit is not None else 0
    keep = choose(items, remaining, minimum)
    moving = []
    for item in items:
        moved = item["id"] not in keep
        item["move"] = moved
        item["reason"] = (item["fixed"] or ("前置步骤也顺延" if item["after"] and item["after"] not in keep else
                          "今天的时间不够" if moved else "优先保留" if item["preferred"] else
                          "临近截止日" if item["due"] == tomorrow.isoformat() else "可在剩余时间内完成"))
        if moved:
            moving.append(actions[item["id"]])
    shifted = sum(a.minutes for a in moving)
    today_after, tomorrow_after = total - shifted, reserved + shifted
    conflicts = []
    if today_after > remaining:
        conflicts.append(f"今天必须保留的待办还差 {today_after - remaining} 分钟，请缩短时长或检查锁定项。")
    if moving and next_limit is None:
        conflicts.append("请填写明天一共可用的分钟数，再确认调整。")
    elif moving and tomorrow_after > next_limit:
        conflicts.append(f"明天还差 {tomorrow_after - next_limit} 分钟，无法容纳这些安排。")
    # A split is an alternative to moving whole items. No other dates change.
    # It must fit BOTH days and preserve explicit locks, deadlines and dependencies.
    splits = []
    excess = total - remaining
    if excess > 0 and next_limit is not None and reserved + excess <= next_limit and not after:
        for item in items:
            a = actions[item["id"]]
            if (a.id in locked or a.id == timer or a.reserve_date or a.recurrence or a.minutes <= excess
                    or (item["due"] and item["due"] <= day.isoformat())):
                continue
            splits.append({"id": a.id, "title": a.title, "first": a.minutes - excess,
                           "later": excess, "tomorrow_after": reserved + excess})
            if len(splits) == 3:
                break
    result = {"day": day.isoformat(), "tomorrow": tomorrow.isoformat(), "items": items,
              "splits": splits, "daily_limit": limit, "completed_plan": done,
              "remaining": remaining, "tomorrow_limit": next_limit, "today_before": total,
              "today_after": today_after, "tomorrow_before": reserved, "tomorrow_after": tomorrow_after,
              "untimed": sum(not a.minutes for a in [*actions.values(), *booked]), "conflicts": conflicts,
              "can_confirm": bool(moving) and not conflicts, "shifted": shifted}
    stamps = [(a.id, a.created_at.isoformat(), version(a)) for a in rows]
    fingerprint = hashlib.sha256(canonical([stamps, result]).encode()).hexdigest()
    if show_history:
        durations = await recent_durations(db, uid, day, actions, tasks)
        for item in items:
            item["history"] = durations.get(item["id"])
    return result, moving, fingerprint
