"""Goal review, explicit model suggestions and atomic accept/ignore decisions."""
import datetime as dt
from typing import Literal

from fastapi import Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user
from ..db import get_db
from ..models import Action, Goal, GoalSnapshot, GoalStatus, User
from ..services import (llm, plan_receipts, planning, priorities as goal_priorities,
                        prompts, review_actions, review_evidence as evidence, reviews, weekly)
from ..services.progress import Progress, comparison_problem, goal_list
from .plan_writes import lock_account
from .tasks import task_rows

router = RouteGroup(prefix="/api/goals", tags=["goal-review"])


async def current_goal(db, user_id, goal_id, day):
    plan = await Progress.load(db, user_id, goal_id=goal_id)
    goals = await plan.goals(db, user_id, day)
    if not goals:
        raise HTTPException(404, "目标不存在")
    return goals[0]


@router.get("/workspace")
async def goal_workspace(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
                         priorities: bool = False) -> dict:
    """Resolve the task tree and progress once per page, including the seven-day comparison."""
    day = dt.date.today()
    plan = await Progress.load(db, user.id)
    goals = await plan.goals(db, user.id, day)
    workspace = {"goals": goals, "tasks": task_rows(plan), "week": await _week(db, user.id, day, goals)}
    if priorities:
        # One local date and one loaded progress tree for the list, history and both calendars.
        workspace.update(date=day.isoformat(),
                         priorities=await goal_priorities.recommend(db, user.id, day, goals),
                         auto_plan_goal_ids=sorted(await planning.authorized_goal_ids(db, user.id)))
    return workspace


class MonthFocus(BaseModel, extra="forbid"):
    month: dt.date
    goal_id: int | None = Field(gt=0, strict=True)
    previous_goal_id: int | None = Field(gt=0, strict=True)
    version: str = Field(min_length=1, max_length=48)


@router.put("/priorities/month")
async def select_month_focus(body: MonthFocus, user: User = Depends(get_current_user),
                             db: AsyncSession = Depends(get_db)) -> dict:
    """One explicit, local preference for this month. No tasks, actions or grants."""
    await lock_account(db, user.id)
    day = dt.date.today()
    if body.month != day.replace(day=1):
        raise HTTPException(409, "月份已变化，请刷新后重新选择。")
    if not (body.goal_id or body.previous_goal_id):
        raise HTTPException(422, "请选择目标。")
    goals = list(await db.scalars(select(Goal).where(
        Goal.user_id == user.id, Goal.status == GoalStatus.active,
        (Goal.priority_month == body.month) | (Goal.id == body.goal_id))))
    previous = next((g for g in goals if g.priority_month == body.month), None)
    if (previous.id if previous else None) != body.previous_goal_id:
        raise HTTPException(409, "本月重点已变化，请刷新后重新选择。")
    chosen = next((g for g in goals if g.id == (body.goal_id or body.previous_goal_id)), None)
    if not chosen:
        raise HTTPException(404, "找不到可用目标。")
    if plan_receipts.version(chosen) != body.version:
        raise HTTPException(409, "目标已变化，请刷新后重新选择。")
    if body.goal_id and (await current_goal(db, user.id, body.goal_id, day))["progress"] >= 1:
        raise HTTPException(409, "该目标已经达标，请重新选择。")
    for goal in goals:
        goal.priority_month = body.month if goal.id == body.goal_id else None
    await db.commit()
    return {"goal_id": body.goal_id, "month": body.month}


@router.get("/review-week")
async def review_week(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    return await _week(db, user.id, dt.date.today())


async def _week(db, uid, day, goals=None):
    """Compare with exactly seven days ago. Sparse history is never extrapolated."""
    start = day - dt.timedelta(days=7)
    rows = (await db.execute(select(GoalSnapshot, Action.status).outerjoin(
        Action, (Action.id == GoalSnapshot.action_id) & (Action.user_id == uid)
    ).where(GoalSnapshot.user_id == uid, GoalSnapshot.day.between(start, day)))).all()
    if rows and goals is None:
        goals = await goal_list(db, uid)
    current = {g["id"]: g for g in goals} if rows else {}
    summary = {}
    for row, status in rows:
        group = summary.setdefault(row.goal_id, {"baseline": None, "observations": [],
                                                  "accepted": 0, "ignored": 0, "done": 0})
        if row.day < day:
            group["observations"].append(row.actual)
            problem = comparison_problem(row.plan, current.get(row.goal_id, {}))
            if problem:
                group["observations_changed"] = True
                if row.day == start:
                    group["comparison_gap"] = problem
        if row.day == start:
            group["baseline"] = row.actual
        elif row.decision in ("accepted", "ignored"):
            group[row.decision] += 1
            if row.decision == "accepted" and status == "done":
                group["done"] += 1
    return summary


class WeekItem(BaseModel):
    suggested_date: dt.date | None = None
    suggested_minutes: int | None = Field(default=None, ge=1, le=240, strict=True)
    goal_id: int
    task_id: int | None = None
    date: dt.date
    title: str = Field(min_length=1, max_length=256, pattern=r"\S")
    minutes: int = Field(ge=1, le=240, strict=True)


class WeekSelection(BaseModel):
    adaptive: bool = True
    start: dt.date
    items: list[WeekItem] = Field(min_length=1, max_length=35)


@router.get("/weekly-patterns")
async def week_patterns(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    return await weekly.patterns(db, user.id, dt.date.today())


@router.get("/weekly-results")
async def week_results(weeks_ago: int = Query(1, ge=0, le=52), week_start: dt.date | None = None,
                       user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    today = dt.date.today()
    if week_start is not None:
        weeks_ago = (today - week_start).days // 7
        if week_start.weekday() != 0 or not 0 <= weeks_ago <= 52:
            raise HTTPException(422, "请选本周或前 52 周内的周一。")
    return await weekly.retrospective(db, user.id, today, weeks_ago)


@router.get("/next-week")
async def next_week(adaptive: bool = True, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    return await weekly.preview(db, user.id, dt.date.today(), adaptive)


@router.post("/next-week")
async def confirm_week(body: WeekSelection, user: User = Depends(get_current_user),
                       db: AsyncSession = Depends(get_db)):
    try:
        return await weekly.confirm(db, user.id, dt.date.today(), body.start, body.items, body.adaptive)
    except weekly.PlanConflict as exc:
        raise HTTPException(409, str(exc)) from exc


class ReviewEntry(BaseModel):
    id: int = Field(gt=0, strict=True)
    version: str = Field(min_length=1, max_length=48)


class ReviewScope(BaseModel):
    revision: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")
    entries: list[ReviewEntry] = Field(default_factory=list, max_length=5)


@router.post("/{goal_id}/review")
async def review(goal_id: int, response: Response, ai: bool = False, body: ReviewScope | None = None,
                 user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    day = dt.date.today()
    response.headers["Cache-Control"] = "no-store"
    goal = await current_goal(db, user.id, goal_id, day)
    history_query = select(GoalSnapshot, Action.status, Action.done_at, Action.date).outerjoin(
        Action, (Action.id == GoalSnapshot.action_id) & (Action.user_id == user.id)
    ).where(GoalSnapshot.user_id == user.id, GoalSnapshot.goal_id == goal_id,
            GoalSnapshot.day.between(day - dt.timedelta(days=29), day))
    records = (await db.execute(history_query.order_by(GoalSnapshot.day))).all()
    # Refresh a changed observation without repeatedly taking SQLite's writer
    # lock when a person is reading, comparing or revisiting the same plan.
    last = records[-1][0] if records and records[-1][0].day == day else None
    if goal["status"] in ("active", "done") and not reviews.matches(last, goal):
        await reviews.capture(db, user.id, [goal], day)
        await db.commit()
        latest = await db.execute(history_query.where(GoalSnapshot.day == day).execution_options(populate_existing=True))
        if last:
            records.pop()
        records.extend(latest.all())
    rows = [(r, status, done) for r, status, done, _ in records]
    scheduled = {r.action_id: date for r, _, _, date in records if r.action_id}
    history = [{"day": row.day.isoformat(), "actual": row.actual, "expected": row.expected,
                "deadline": row.plan.get("deadline"), "decision": row.decision, "suggestion": row.suggestion,
                "action_status": status.value if status else None} for row, status, _ in rows]
    week = [row.actual for row, _, _ in rows if day - dt.timedelta(days=7) <= row.day < day
            and not comparison_problem(row.plan, goal)]
    stagnant = reviews.stalled(goal, week)
    decision = history[-1]["decision"] if history and history[-1]["day"] == day.isoformat() else None
    suggestion = reviews.local_step(goal)
    source = "local"
    proof = await evidence.collect(db, user.id, goal, day, rows)
    habit_done = goal["tracking"] == "habit" and any(a["day"] == day.isoformat() for a in proof["examples"])
    if habit_done:
        suggestion = f"为下一次「{goal['title']}」打卡做准备"[:256]
    choices = None
    if not decision and goal["status"] == "active" and goal["progress"] < 1:
        choices = await review_actions.options(db, user.id, goal, day)
    selected = []
    cited = []
    cached = False
    if ai and choices:
        if body and body.revision and body.revision != choices["revision"]:
            raise HTTPException(409, "目标、今日安排或预算已变化，请重新加载后核对。")
        selected = evidence.chosen(proof["entries"], body.entries if body else [])
        facts = {**reviews.plan_fields(goal, for_model=True), "gap": goal["gap"], "next_task": goal["next_task"],
                 "execution": proof["facts"],
                 "history": [{"day": row.day.isoformat(), "actual": row.actual, "expected": row.expected}
                             for row, _, _ in rows[-8:] if not comparison_problem(row.plan, goal)]}
        system = prompts.GOAL_STEP
        options = {"day": day.isoformat()}
        if selected:
            facts["records"] = evidence.for_model(selected)
            options["references"] = [e["ref"] for e in facts["records"]]
            system = prompts.GOAL_STEP_RECORDS
        if habit_done:
            system += prompts.HABIT_PREPARATION

        async def verify_scope():
            proof["entries"] = await evidence.sources(db, user.id, goal_id)
            if selected:
                evidence.chosen(proof["entries"], body.entries)

        try:
            checks = {"verify_scope": verify_scope} if selected else {}
            data = await llm.generate_json("goal_next_step", system, prompts.canonical(facts), options, db, **checks)
            if isinstance(data.get("action"), str) and data["action"].strip():
                suggestion = data["action"].strip()[:256]
                source = "ai"
                cached = bool(data.get("_cached"))
                cited = evidence.cited(selected, data.get("references"))
        except llm.LLMUnavailable:
            pass
        # Include cache hits and local fallbacks in the final visibility check.
        await verify_scope()
    # The join is already scoped to this account. A deleted action has no status.
    action_id = rows[-1][0].action_id if decision == "accepted" and rows[-1][1] is not None else None
    return {"goal": goal, "day": day, "action_id": action_id,
            "choices": choices,
            "monitoring": review_actions.monitoring(rows, scheduled, day), "habit_done": habit_done,
            "follow_up": reviews.follow_up(rows, day), "history": history, "stagnant": stagnant,
            "suggestion": suggestion, "source": source, "decision": decision, "evidence": proof,
            "cached": cached, "selected_ids": [e["id"] for e in selected], "cited_ids": cited}


class Decision(BaseModel):
    day: dt.date
    decision: Literal["accepted", "ignored"]
    title: str = Field(default="", max_length=256)
    minutes: int = Field(default=15, ge=0, le=240)
    task_id: int | None = None
    source: Literal["local", "ai", "unknown"] = "unknown"
    revision: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")


class LinkDecision(BaseModel):
    day: dt.date
    action_id: int = Field(gt=0, le=2**63 - 1, strict=True)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


@router.post("/{goal_id}/review/link")
async def link(goal_id: int, body: LinkDecision, user: User = Depends(get_current_user),
               db: AsyncSession = Depends(get_db)):
    # A separate endpoint also fails closed against a server predating reuse.
    return await _decide(db, user.id, goal_id, body)


@router.post("/{goal_id}/review/decision")
async def decide(goal_id: int, body: Decision, user: User = Depends(get_current_user),
                 db: AsyncSession = Depends(get_db)):
    return await _decide(db, user.id, goal_id, body)


async def _decide(db, uid, goal_id, body: Decision | LinkDecision):
    if body.day != dt.date.today():
        raise HTTPException(409, "日期已切换，请重新打开复盘")
    reuse = isinstance(body, LinkDecision)
    decision = "accepted" if reuse else body.decision
    source = "existing" if reuse else body.source
    title = "" if reuse else body.title.strip()
    if not reuse and decision == "accepted" and not title:
        raise HTTPException(422, "请填写待办标题")
    # Claim before reading the current plan. A conflict rolls back the claim,
    # including simultaneous attempts to link and create for the same day.
    where = (GoalSnapshot.user_id == uid, GoalSnapshot.goal_id == goal_id, GoalSnapshot.day == body.day)
    claimed = await db.execute(update(GoalSnapshot).where(*where, GoalSnapshot.decision.is_(None))
                               .values(decision=decision))
    if not claimed.rowcount:
        raise HTTPException(409, "今日建议已处理或已失效，请重新打开复盘")
    goal = await current_goal(db, uid, goal_id, body.day)
    if (goal["status"] != "active" or goal["progress"] >= 1
            or (not reuse and goal["next_task_id"] != body.task_id)):
        raise HTTPException(409, "计划已变化，请重新打开复盘")
    choices = await review_actions.options(db, uid, goal, body.day)
    if body.revision and body.revision != choices["revision"]:
        raise HTTPException(409, "目标、今日安排或预算已变化，请重新加载后核对。")
    context = reviews.decision_context(goal, source)
    action_id = None
    if reuse:
        candidate = next((a for a in choices["existing"] if a["id"] == body.action_id), None)
        if not candidate:
            raise HTTPException(409, "这条待办已不在可选范围，请重新加载。")
        action_id, title = candidate["id"], candidate["title"]
    elif decision == "accepted":
        remaining = choices["budget"]["remaining"]
        if remaining is not None and body.minutes > remaining:
            raise HTTPException(409, f"今日预算还剩 {remaining} 分钟，请调整时长或沿用已有待办。")
        if await review_actions.duplicate(db, uid, goal_id, body.day, title):
            raise HTTPException(409, "今天已有同名待办，请沿用已有待办或修改标题。")
        action = Action(user_id=uid, task_id=body.task_id, goal_id=None if body.task_id else goal_id,
                        title=title, date=body.day, minutes=body.minutes)
        db.add(action)
        await db.flush()
        action_id = action.id
        if goal["tracking"] == "plan":
            updated = await current_goal(db, uid, goal_id, body.day)
            context["after_add"] = reviews.decision_context(updated, source)
            await reviews.capture(db, uid, [updated], body.day)
    await db.execute(update(GoalSnapshot).where(*where).values(
        action_id=action_id, suggestion=title, decision_context=context
    ))
    await db.commit()
    return {"decision": decision, "action_id": action_id}
