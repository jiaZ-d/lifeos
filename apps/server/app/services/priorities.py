"""Explain a small set of goal priorities without scheduling work or writing snapshots."""
import datetime as dt
from dataclasses import dataclass
from heapq import nsmallest

from sqlalchemy import func, select

from ..models import Action, ActionStatus, Task, WeekFocus
from . import effort
from .periods import period_range
from .progress import Progress

DAY = dt.timedelta(days=1)


@dataclass(frozen=True)
class Window:
    unit: str
    previous: dt.date
    start: dt.date
    stop: dt.date

    @classmethod
    def for_day(cls, today, unit):
        start, stop = period_range(today, unit)
        previous, _ = period_range(start - DAY, unit)
        return cls(unit, previous, start, stop)


def _linked_actions(uid):
    gid = func.coalesce(Task.goal_id, Action.goal_id)
    return select(gid.label("gid")).select_from(Action).outerjoin(
        Task, (Task.id == Action.task_id) & (Task.user_id == uid)
    ).where(Action.user_id == uid, gid.is_not(None))


async def _evidence(db, uid, today, windows, goals):
    """Aggregate both calendars together, keeping completion, plans and effort independent."""
    gid = func.coalesce(Task.goal_id, Action.goal_id)
    owner = (Task.id == Action.task_id) & (Task.user_id == uid)
    facts = {w.unit: {key: {} for key in goals} for w in windows}

    async def collect(query, measures):
        columns = {(w.unit, name): expr for w in windows for name, expr in measures(w).items()}
        rows = await db.execute(query.add_columns(*columns.values()).group_by(gid))
        for key, *values in rows:
            if key in goals:
                for (unit, name), value in zip(columns, values, strict=True):
                    facts[unit][key][name] = value

    actions = _linked_actions(uid)
    await collect(actions.where(
        Action.status == ActionStatus.done, Action.done_at >= min(w.previous for w in windows),
        Action.done_at < today + DAY), lambda w: {
            "current_done": func.count().filter(Action.done_at >= w.start),
            "previous_done": func.count().filter(Action.done_at >= w.previous, Action.done_at < w.start),
        })

    def outstanding(w):
        # An overdue open item is still reusable. Waiting and debt require a decision.
        pending = (Action.status == ActionStatus.open) & (Action.date < w.stop)
        delayed = (Action.status == ActionStatus.debt) | (pending & (Action.postpone_count >= 2))
        previous = (Action.original_date >= w.previous) & (Action.original_date < w.start)
        return {
            "previous_unfinished": func.count().filter(previous),
            "pending": func.count().filter(pending),
            "postponed": func.count().filter(delayed, Action.date < w.stop),
            "debt": func.count().filter(Action.status == ActionStatus.debt, Action.date < w.stop),
            "waiting": func.count().filter(Action.status == ActionStatus.waiting, Action.date < w.stop),
            "debt_id": func.min(Action.id).filter(Action.status == ActionStatus.debt, Action.date < w.stop),
            "waiting_id": func.min(Action.id).filter(Action.status == ActionStatus.waiting, Action.date < w.stop),
        }

    await collect(actions.where(Action.status.in_(
        [ActionStatus.open, ActionStatus.debt, ActionStatus.waiting])), outstanding)
    readings = effort.readings(uid, min(w.start for w in windows), today)
    work = select(gid.label("gid")).select_from(readings).join(
        Action, (Action.id == readings.c.action_id) & (Action.user_id == uid)).outerjoin(Task, owner)
    await collect(work.where(gid.is_not(None)), lambda w: {
        "minutes": func.sum(readings.c.minutes).filter(readings.c.day >= w.start),
    })
    return facts


async def _link_existing(db, uid, today, picks, focus):
    """Fetch only the best open step per selected goal, plus a user-selected focus step."""
    if not picks:
        return
    gid = func.coalesce(Task.goal_id, Action.goal_id)
    nearest = func.row_number().over(partition_by=gid, order_by=(Action.date != today, Action.date, Action.id))
    # Compare the cutoff after ranking. Filtering date < stop here makes SQLite
    # walk years of completed items instead of using the owner/status index.
    ranked = _linked_actions(uid).add_columns(Action.id, Action.date, nearest.label("position")).where(
        gid.in_({item["goal_id"] for _, item in picks}), Action.status == ActionStatus.open).subquery()
    chosen = focus.action_id if focus and not focus.finished_at else None
    rows = await db.execute(select(ranked, Action.title).join(Action, Action.id == ranked.c.id).where(
        (ranked.c.position == 1) | (ranked.c.id == chosen)))
    # The two windows can share a goal, but only the weekly pick honors the chosen step.
    for row in rows:
        for w, item in picks:
            if row.gid != item["goal_id"] or row.date >= w.stop:
                continue
            if (w.unit == "week" and row.id == chosen) or (row.position == 1 and not item["pending_action_id"]):
                item.update(pending_action_id=row.id, pending_title=row.title)


def _priority(goal, stats, w, today, focus, month_key):
    """Earlier bands win. Never compare a partial period's volume with a full one."""
    week = w.unit == "week"
    deadline = dt.date.fromisoformat(goal["deadline"]) if goal["deadline"] else dt.date.max
    # Habit progress and its expected pace reset on Monday, not on the first of the month.
    gap = goal["gap"] if week or goal["tracking"] != "habit" else None
    due = deadline < w.stop
    delayed = stats.get("postponed", 0)
    carried = stats.get("previous_unfinished", 0)
    pending = stats.get("pending", 0)
    done = stats.get("current_done", 0)
    last = stats.get("previous_done", 0)
    unit = "周" if week else "月"
    selected = goal.get("priority_month") == month_key
    weekly_focus = week and focus and focus.goal_id == goal["id"]
    if not week and selected:
        return 0, "你已选为本月重点"
    if weekly_focus and not focus.finished_at:
        return 0, "你已选为本周重点"
    if due:
        left = (deadline - today).days
        if left < 0:
            return 1, f"已过截止日 {-left} 天"
        return 2, f"还有 {left} 天截止" if left else "今天截止"
    if weekly_focus:
        # A delivered outcome is a reason to review, not to increase the workload.
        return 14, "本周成果已交付"
    if selected:
        return 3, "延续本月重点"
    if gap is not None and gap < 0 and not week:
        return 3, f"整体进度落后 {-gap:g} 个百分点"
    if stats.get("debt"):
        return 4, f"{stats['debt']} 项待办仍待决定"
    if delayed:
        return 4, f"{delayed} 项待办已多次顺延"
    if carried:
        return 5, f"上{unit}原计划中仍有 {carried} 项未完成"
    if week and pending:
        return 6, f"本周可继续已有的 {pending} 项待办"
    if gap is not None and gap < 0:
        return 7, f"进度落后 {-gap:g} 个百分点"
    if done:
        return 8, f"本{unit}已完成 {done} 项"
    if stats.get("minutes"):
        return 9, f"本{unit}已记录 {stats['minutes']} 分钟投入"
    if last:
        return 10, f"上{unit}完成了 {last} 项，可延续已有进展"
    if pending:
        return 11, f"本月已有 {pending} 项待办"
    if goal["deadline"]:
        return 12, f"{goal['deadline']} 截止"
    return 13, "目标仍在进行，先确认优先级"


def _adjustment(goal, stats, w, today, focus, month_key):
    weekly_focus = w.unit == "week" and focus and focus.goal_id == goal["id"]
    if weekly_focus and focus.finished_at:
        if goal["deadline"] and goal["deadline"] < w.stop.isoformat():
            return "本周成果已交付，只需核对目标是否按期达标。"
        return "回看已交付的成果，暂不追加本周安排。"
    if stats.get("debt"):
        return "先处理待决定事项，核对顺延原因后再决定是否保留。"
    if stats.get("waiting"):
        return "有待办还在等待，先核对依赖和下次查看日期。"
    if goal["deadline"] and goal["deadline"] < today.isoformat():
        return "先重新确认交付范围和截止日。"
    if goal["deadline"] == today.isoformat():
        return "今天只核对必须交付的部分，确认是否已经达标。"
    if stats.get("postponed"):
        return "先排查顺延原因，缩小本期承诺或取消不再需要的事项。"
    if stats.get("previous_unfinished"):
        return "核对上期未完事项，只延续仍有价值的部分。"
    if weekly_focus:
        if stats.get("current_done"):
            return "已有完成记录，核对本周成果是否可以确认交付。"
        if stats.get("pending"):
            return "沿用已有待办，完成后核对本周成果。"
        return "先核对本周要交付的结果，明确怎样算完成。"
    if goal["tracking"] == "habit":
        if w.unit == "month":
            return "按周核对打卡天数，保持可持续的频率。"
        left = int(goal["target"] - goal["current_value"])
        if left > (w.stop - today).days:
            return "剩余天数不足以达标，复盘阻碍并调整下周频率。"
        return f"本周还需打卡 {left} 天，同一天只计一次。"
    if stats.get("current_done") and goal["tracking"] == "numeric":
        return "核对完成事项带来的实际增量，更新累计值。"
    if stats.get("pending"):
        return "优先沿用已有待办，完成一项后再评估。"
    if stats.get("minutes") and not stats.get("current_done"):
        return "已记录投入，核对目前可以验收的成果。"
    if stats.get("current_done"):
        return "回看已完成的成果，再决定是否继续投入。"
    if goal.get("task_count"):
        return "从已有计划中选一项尚未完成的任务，核对交付标准。"
    if goal.get("priority_month") == month_key:
        return "确认本周能为本月重点交付什么。" if w.unit == "week" else "明确本月最重要的交付成果和验收标准。"
    if goal["deadline"] and goal["deadline"] < w.stop.isoformat():
        return "先确认交付范围，给截止前的验收留出时间。"
    return ""


async def recommend(db, uid, today, goals=None):
    """Reuse workspace progress when supplied. The standalone path skips plan fingerprints."""
    if goals is None:
        plan = await Progress.load(db, uid)
        goals = await plan.goals(db, uid, today, versions=False)
    active = {g["id"]: g for g in goals if g["status"] == "active" and g["progress"] < 1}
    month, week = (Window.for_day(today, unit) for unit in ("month", "week"))
    windows = (month, week)
    result = {w.unit: {"start": w.start.isoformat(), "end": (w.stop - DAY).isoformat(),
                       "previous_start": w.previous.isoformat(), "previous_end": (w.start - DAY).isoformat(),
                       "eligible_count": len(active), "items": []} for w in windows}
    focus = (await db.execute(select(WeekFocus.goal_id, WeekFocus.action_id, WeekFocus.outcome, WeekFocus.finished_at)
                              .where(WeekFocus.user_id == uid, WeekFocus.week_start == week.start))).first()
    result["week"]["focus"] = ({"goal_id": focus.goal_id, "outcome": focus.outcome,
                                 "finished": focus.finished_at is not None} if focus else None)
    if not active:
        return result
    # A week crossing the first of the month follows today's selection.
    month_key = month.start.isoformat()
    facts = await _evidence(db, uid, today, windows, active)
    picks = []
    for w in windows:
        def order(gid):
            goal = active[gid]
            band, _ = _priority(goal, facts[w.unit][gid], w, today, focus, month_key)
            gap = min(0, goal["gap"] or 0) if band in (3, 7) else 0
            return band, gap, goal["deadline"] or "9999-12-31", gid

        for rank, gid in enumerate(nsmallest(3 if w.unit == "month" else 2, active, key=order), 1):
            goal, stats = active[gid], facts[w.unit][gid]
            _, reason = _priority(goal, stats, w, today, focus, month_key)
            evidence = {key: stats.get(key, 0) for key in (
                "current_done", "previous_done", "previous_unfinished", "pending", "postponed")}
            evidence.update(minutes=stats.get("minutes"), progress=round(goal["progress"] * 100, 1),
                            gap=goal["gap"], deadline=goal["deadline"])
            item = {"goal_id": gid, "title": goal["title"], "rank": rank, "reason": reason,
                    "adjustment": _adjustment(goal, stats, w, today, focus, month_key), "evidence": evidence,
                    "pending_action_id": None, "pending_title": None,
                    "debt_action_id": stats.get("debt_id"), "waiting_action_id": stats.get("waiting_id")}
            result[w.unit]["items"].append(item)
            if stats.get("pending"):
                picks.append((w, item))
    await _link_existing(db, uid, today, picks, focus)
    return result
