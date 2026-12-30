"""Local weekly planning. Previews never reserve time or write actions."""
import datetime as dt
from collections import defaultdict

from sqlalchemy import func, select, union_all, update

from ..models import Action, ActionStatus, User, WeekFocus, WeekStep
from . import effort, planning, review_evidence, reviews
from .adaptive import History
from .progress import Progress


class PlanConflict(ValueError):
    pass


def next_monday(today):
    return today + dt.timedelta(days=7 - today.weekday())


async def preview(db, uid, today, adaptive=True):
    start = next_monday(today)
    end = start + dt.timedelta(days=6)
    limit = await db.scalar(select(User.daily_budget).where(User.id == uid))
    load = await planning.recommended_load(db, uid, today)
    plan = await Progress.load(db, uid)
    goals = {g["id"]: g for g in await plan.goals(db, uid, today) if g["status"] == "active"}
    evidence = await History.load(db, uid, today)
    flat = await evidence.flat_goals(db, uid, goals, today)
    history = await reviews.recent_observations(db, uid, goals, today)

    days = {start + dt.timedelta(days=i): {"count": 0, "used": 0} for i in range(7)}
    for day, info in days.items():
        info["capacity"] = evidence.weekday(day.weekday(), load["count"] or 1) if adaptive else {
            "count": load["count"] or 1, "minutes": None, "days": 0, "recorded": 0}
    reserved, occupied, delayed = set(), set(), defaultdict(list)
    unresolved = set()
    existing = []
    # Two disjoint ranges can use the owner/status and owner/date indexes.
    # A finished item only consumes capacity if its date is in the preview.
    fields = (Action.id, Action.date, Action.status, Action.task_id, Action.goal_id, Action.title,
              Action.minutes, Action.reserve_date, Action.reserve_minutes, Action.postpone_count)
    pending = select(*fields).where(Action.user_id == uid,
                                    Action.status.in_([ActionStatus.open, ActionStatus.debt, ActionStatus.waiting]))
    finished = select(*fields).where(Action.user_id == uid, Action.status == ActionStatus.done,
                                     Action.date.between(start, end))
    active = await db.execute(union_all(pending, finished))
    # ORDER BY date on the union makes SQLite scan years of completed work to
    # produce date order. Sort only the pending and next-week rows instead.
    for a in sorted(active, key=lambda row: (row.date, row.id)):
        task = plan.tasks.get(a.task_id)
        gid = task.goal_id if task else a.goal_id
        if a.status in (ActionStatus.open, ActionStatus.debt, ActionStatus.waiting):
            unresolved.add(gid)
        if a.reserve_date in days and a.status == ActionStatus.open:
            days[a.reserve_date]["count"] += 1
            days[a.reserve_date]["used"] += a.reserve_minutes
            reserved.add(gid)
            existing.append({"date": a.reserve_date, "title": "续做 · " + a.title, "minutes": a.reserve_minutes,
                             "goal": goals.get(gid, {}).get("title")})
        if a.status == ActionStatus.waiting:
            if a.task_id:
                occupied.add(a.task_id)
            continue
        if a.status in (ActionStatus.open, ActionStatus.debt):
            if a.task_id:
                occupied.add(a.task_id)
            if a.postpone_count >= 2 and gid in goals:
                delayed[gid].append({"title": a.title, "times": a.postpone_count})
        if a.date in days and a.status in (ActionStatus.open, ActionStatus.done):
            days[a.date]["count"] += 1
            days[a.date]["used"] += a.minutes
            reserved.add(gid)
            existing.append({"date": a.date, "title": a.title, "minutes": a.minutes,
                             "goal": goals.get(gid, {}).get("title")})

    choices = {}
    for task in planning.ranked_tasks(plan, goals):
        if task.goal_id in goals and task.id not in occupied:
            choices.setdefault(task.goal_id, task)
    risks, options = [], []
    for gid, goal in goals.items():
        stagnant = reviews.stalled(goal, history[gid])
        if stagnant or delayed[gid] or gid in flat:
            risks.append({"goal_id": gid, "goal": goal["title"], "stalled": stagnant,
                          "effort": flat.get(gid), "postponed": delayed[gid]})
        if gid in reserved or (goal["column"] == "done" and goal["tracking"] != "habit"):
            continue
        task = choices.get(gid)
        if goal["tracking"] == "plan" and goal["task_count"] and not task:
            continue
        base = planning.session_minutes(task) if task else 15
        minutes, calibration = evidence.duration(gid, base) if adaptive else (base, None)
        if task:
            title = "推进：" + task.title
        elif goal["tracking"] == "plan":
            # Keep editable minutes out of the title so later changes cannot contradict it.
            title = f"为「{goal['title']}」列出并执行下一步"
        else:
            title = reviews.local_step({**goal, "next_task": None})
        gap = goal["gap"] or 0
        # Don't carry a month-specific preference across a calendar boundary.
        priority_month = goal.get("priority_month") == end.replace(day=1).isoformat()
        reason = ("已有未处理的待办，请先核对" if gid in unresolved else
                  "延续本月重点" if priority_month else
                  "连续 7 天停滞" if stagnant else "多次顺延" if delayed[gid] else
                  f"落后 {-gap:g} 个百分点" if gap < 0 else "维持每周习惯" if goal["tracking"] == "habit"
                  else "推进下一步")
        options.append({"goal_id": gid, "goal": goal["title"], "task_id": task.id if task else None,
                        "title": title[:256], "minutes": minutes, "reason": reason, "calibration": calibration,
                        "priority": (gid in unresolved, not priority_month, not stagnant, not delayed[gid],
                                     gap, goal["deadline"] or "9999", gid)})

    # Reserve space in this preview only. A light day is preferred to bunching everything on Monday.
    suggestions = []
    allocations = {date: info.copy() for date, info in days.items()}
    for item in sorted(options, key=lambda row: row["priority"]):
        fits = [date for date, info in allocations.items()
                if info["count"] < info["capacity"]["count"]
                and (limit is None or info["used"] + item["minutes"] <= limit)]
        if not fits:
            continue

        def preference(day):
            info = allocations[day]
            typical = info["capacity"]["minutes"]
            over = max(0, info["used"] + item["minutes"] - typical) if typical is not None else 0
            return over, info["count"], typical is None, info["used"], day

        date = min(fits, key=preference)
        allocations[date]["count"] += 1
        allocations[date]["used"] += item["minutes"]
        item.pop("priority")
        # Preselect in priority order before sorting the visible proposal into calendar order.
        preselected = len(suggestions) < 2 and item["goal_id"] not in unresolved
        suggestions.append({**item, "date": date, "preselected": preselected})
    return {"adaptive": adaptive, "start": start, "end": end, "limit": limit, "load": load,
            "days": [{"date": date, **info} for date, info in days.items()],
            "existing": existing, "risks": risks, "skipped": len(options) - len(suggestions),
            "suggestions": sorted(suggestions, key=lambda item: item["date"])}


async def confirm(db, uid, today, start, items, adaptive=True):
    if start != next_monday(today):
        raise PlanConflict("周次已变化，请重新生成下周计划")
    # Serialize confirmations and concurrent additions before rechecking all selections.
    await db.execute(update(User).where(User.id == uid).values(daily_budget=User.daily_budget))
    plan = await preview(db, uid, today, adaptive)
    offered = {s["goal_id"]: s for s in plan["suggestions"]}
    used = {d["date"]: d["used"] for d in plan["days"]}
    pending = []
    for item in items:
        option = offered.pop(item.goal_id, None)
        if not option or option["task_id"] != item.task_id:
            raise PlanConflict("计划已变化或已有安排，请重新生成后核对")
        if item.date not in used:
            raise PlanConflict("请选择下周一至周日的日期")
        used[item.date] += item.minutes
        if plan["limit"] is not None and used[item.date] > plan["limit"]:
            raise PlanConflict(f"{item.date:%m-%d} 超出每日预算，请调整时间")
        calibration = option["calibration"]
        base = calibration["base"] if calibration else option["minutes"]
        if item.suggested_minutes is not None and item.suggested_minutes != option["minutes"]:
            raise PlanConflict("建议时长已变化，请重新生成后核对")
        if item.suggested_date is not None and item.suggested_date != option["date"]:
            raise PlanConflict("建议日期已变化，请重新生成后核对")
        pending.append(Action(user_id=uid, task_id=item.task_id, session_only=item.task_id is not None,
                              week_start=start, week_base_minutes=base, week_suggested_minutes=option["minutes"],
                              week_suggested_date=item.suggested_date,
                              goal_id=None if item.task_id else item.goal_id,
                              title=item.title.strip(), minutes=item.minutes, date=item.date))
    db.add_all(pending)
    await db.commit()
    return {"created": [a.id for a in pending]}


def _comparable(suggested, accepted):
    return suggested is not None and accepted is not None


def _changed(suggested, accepted):
    return _comparable(suggested, accepted) and suggested != accepted


async def patterns(db, uid, today):
    """Four complete local weeks in a fixed number of reads, only when requested."""
    stop = today - dt.timedelta(days=today.weekday())
    first = stop - dt.timedelta(weeks=4)
    weeks = {first + dt.timedelta(weeks=i): {
        "start": first + dt.timedelta(weeks=i), "outcome": "unset", "steps": 0, "completed_steps": 0,
        "planned": 0, "on_time": 0, "moved": 0, "choices": 0, "changed": 0, "minutes": None,
    } for i in range(4)}
    selections = defaultdict(set)
    rows = await db.execute(select(
        WeekFocus.week_start, WeekFocus.finished_at, WeekFocus.action_id, WeekStep.action_id
    ).outerjoin(WeekStep, (WeekStep.focus_id == WeekFocus.id) & (WeekStep.user_id == uid)).where(
        WeekFocus.user_id == uid, WeekFocus.week_start.in_(list(weeks))))
    for start, finished, latest, linked in rows:
        weeks[start]["outcome"] = "delivered" if finished else "pending"
        # Old snapshots only recorded the most recent selection.
        selections[start].update(aid for aid in (latest, linked) if aid is not None)
    selected = set().union(*selections.values())
    finished = {}
    if selected:
        finished = dict((await db.execute(select(Action.id, Action.done_at).where(
            Action.user_id == uid, Action.id.in_(selected), Action.status == ActionStatus.done,
            Action.done_at.is_not(None)))).all())
    for start, ids in selections.items():
        weeks[start]["steps"] = len(ids)
        weeks[start]["completed_steps"] = sum(
            aid in finished and 0 <= (finished[aid].date() - start).days < 7 for aid in ids)

    changed_weeks = defaultdict(set)
    plans = await db.execute(select(Action.week_start, Action.week_suggested_date, Action.original_date,
                                    Action.date, Action.status, Action.done_at).where(
        Action.user_id == uid, Action.week_start.in_(list(weeks))))
    for start, proposed, accepted, current, status, completed in plans:
        info = weeks[start]
        info["planned"] += 1
        info["on_time"] += int(status == ActionStatus.done and completed is not None
                               and completed.date() < start + dt.timedelta(days=7))
        info["moved"] += _changed(accepted, current)
        info["choices"] += _comparable(proposed, accepted)
        if _changed(proposed, accepted):
            info["changed"] += 1
            changed_weeks[proposed.weekday()].add(start)

    work = effort.readings(uid, first, stop - dt.timedelta(days=1))
    for day, minutes in await db.execute(select(work.c.day, func.sum(work.c.minutes)).group_by(work.c.day)):
        info = weeks[day - dt.timedelta(days=day.weekday())]
        info["minutes"] = (info["minutes"] or 0) + minutes
    repeated = [{"weekday": day, "weeks": len(dates)} for day, dates in sorted(changed_weeks.items())
                if len(dates) >= 2]
    return {"weeks": list(weeks.values()), "repeated": repeated}


async def retrospective(db, uid, today, weeks_ago):
    """Only confirmed plans are attributable. Keep rescheduled actions in their first week."""
    start = today - dt.timedelta(days=today.weekday(), weeks=weeks_ago)
    end = start + dt.timedelta(days=6)
    rows = await db.scalars(select(Action).where(
        Action.user_id == uid, Action.week_start == start).order_by(Action.original_date, Action.id))
    items = []
    errors = {"base": 0, "suggested": 0, "confirmed": 0}
    samples = 0
    for action in rows:
        done = action.status == ActionStatus.done
        finished = action.done_at.date() if done and action.done_at else None
        if finished:
            result = "done" if finished <= end else "late"
        elif done:
            result = "unknown"
        elif action.status == ActionStatus.waiting:
            result = "waiting"
        elif action.status == ActionStatus.given_up:
            result = "given_up"
        else:
            result = "unfinished"
        estimates = {"base": action.week_base_minutes, "suggested": action.week_suggested_minutes,
                     "confirmed": action.original_minutes}
        if finished and action.actual_minutes and all(estimates.values()):
            samples += 1
            for key, value in estimates.items():
                errors[key] += abs(value - action.actual_minutes)
        items.append({"id": action.id, "title": action.title, "original_date": action.original_date,
                      "suggested_date": action.week_suggested_date, "rollovers": action.rollover_count,
                      "date": action.date, "finished": finished, "result": result,
                      "actual_minutes": action.actual_minutes if finished else None,
                      "recorded_minutes": action.recorded_minutes, **estimates})
    from .workspace import describe_intention
    # The aggregate yields one row even on a quiet week. Joining the optional
    # focus to it keeps the recorded effort independent of plan membership.
    readings = effort.readings(uid, start, min(end, today))
    totals = select(func.sum(readings.c.minutes).label("minutes")).subquery()
    minutes, focus = (await db.execute(select(totals.c.minutes, WeekFocus).select_from(totals).outerjoin(
        WeekFocus, (WeekFocus.user_id == uid) & (WeekFocus.week_start == start)
    ))).one()
    intention = await describe_intention(db, uid, start, focus, review=True)
    if intention:
        intention["work"] = await review_evidence.week_work(db, uid, intention, start, today)
    following = None
    if weeks_ago == 0:
        monday = next_monday(today)
        sunday = monday + dt.timedelta(days=6)
        limit, used = await planning.day_loads(db, uid, monday, sunday)
        following = {"start": monday, "end": sunday, "limit": limit,
                     "days": [{"date": date, "used": minutes} for date, minutes in used.items()]}
    return {"start": start, "end": end, "intention": intention, "weeks_ago": weeks_ago,
            "effort_minutes": minutes, "next_week": following,
            "items": items, "total": len(items),
            "completed": sum(i["result"] == "done" for i in items),
            "moved": sum(i["original_date"] is not None and i["date"] != i["original_date"] for i in items),
            "choices": sum(_comparable(i["suggested_date"], i["original_date"]) for i in items),
            "changed": sum(_changed(i["suggested_date"], i["original_date"]) for i in items),
            "samples": samples, "mae": {k: round(v / samples, 1) if samples else None for k, v in errors.items()}}
