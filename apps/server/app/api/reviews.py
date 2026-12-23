"""Goal review, explicit model suggestions and atomic accept/ignore decisions."""
import datetime as dt
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import get_current_user
from ..db import get_db
from ..models import Action, GoalSnapshot, User
from ..services import llm, reviews, weekly
from ..services.progress import goal_list

router = APIRouter(prefix="/api/goals", tags=["goal-review"])


async def current_goal(db, user_id, goal_id):
    goal = next((g for g in await goal_list(db, user_id) if g["id"] == goal_id), None)
    if not goal:
        raise HTTPException(404, "目标不存在")
    return goal


@router.get("/review-week")
async def review_week(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Compare with exactly seven days ago. Sparse history is never extrapolated."""
    day = dt.date.today()
    start = day - dt.timedelta(days=7)
    rows = (await db.execute(select(GoalSnapshot, Action.status).outerjoin(
        Action, (Action.id == GoalSnapshot.action_id) & (Action.user_id == user.id)
    ).where(GoalSnapshot.user_id == user.id, GoalSnapshot.day.between(start, day)))).all()
    summary = {}
    for row, status in rows:
        group = summary.setdefault(row.goal_id, {"baseline": None, "observations": [],
                                                  "accepted": 0, "ignored": 0, "done": 0})
        if row.day < day:
            group["observations"].append(row.actual)
        if row.day == start:
            group["baseline"] = row.actual
        elif row.decision in ("accepted", "ignored"):
            group[row.decision] += 1
            if row.decision == "accepted" and status == "done":
                group["done"] += 1
    return summary


class WeekItem(BaseModel):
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


@router.get("/weekly-results")
async def week_results(weeks_ago: int = Query(1, ge=0, le=52), user: User = Depends(get_current_user),
                       db: AsyncSession = Depends(get_db)):
    return await weekly.retrospective(db, user.id, dt.date.today(), weeks_ago)


@router.get("/next-week")
async def next_week(adaptive: bool = True, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await weekly.preview(db, user.id, dt.date.today(), adaptive)


@router.post("/next-week")
async def confirm_week(body: WeekSelection, user: User = Depends(get_current_user),
                       db: AsyncSession = Depends(get_db)):
    try:
        return await weekly.confirm(db, user.id, dt.date.today(), body.start, body.items, body.adaptive)
    except weekly.PlanConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/{goal_id}/review")
async def review(goal_id: int, ai: bool = False, user: User = Depends(get_current_user),
                 db: AsyncSession = Depends(get_db)):
    day = dt.date.today()
    goal = await current_goal(db, user.id, goal_id)
    await reviews.capture(db, user.id, [goal], day)
    await db.commit()
    rows = (await db.execute(select(GoalSnapshot, Action.status, Action.done_at).outerjoin(
        Action, (Action.id == GoalSnapshot.action_id) & (Action.user_id == user.id)
    ).where(GoalSnapshot.user_id == user.id, GoalSnapshot.goal_id == goal_id,
            GoalSnapshot.day.between(day - dt.timedelta(days=29), day))
      .order_by(GoalSnapshot.day))).all()
    history = [{"day": row.day.isoformat(), "actual": row.actual, "expected": row.expected,
                "deadline": row.plan["deadline"], "decision": row.decision, "suggestion": row.suggestion,
                "action_status": status.value if status else None} for row, status, _ in rows]
    previous = [r for r in history if r["day"] < day.isoformat()]
    week = [r for r in previous if r["day"] >= (day - dt.timedelta(days=7)).isoformat()]
    stagnant = reviews.stalled(goal, [r["actual"] for r in week])
    decision = history[-1]["decision"] if history and history[-1]["day"] == day.isoformat() else None
    suggestion = reviews.local_step(goal)
    source = "local"
    if ai and not decision and goal["status"] == "active" and goal["progress"] < 1:
        facts = {**reviews.plan_fields(goal), "gap": goal["gap"], "next_task": goal["next_task"],
                 "history": [{k: row[k] for k in ("day", "actual", "expected")} for row in history[-8:]]}
        try:
            data = await llm.generate_json(
                "goal_next_step", '基于目标进展建议今天能完成的一步，具体可验证。只输出 JSON {"action":"待办标题，60字内"}。',
                json.dumps(facts, ensure_ascii=False), {"day": day.isoformat()}, db)
            if isinstance(data.get("action"), str) and data["action"].strip():
                suggestion = data["action"].strip()[:256]
                source = "ai"
        except llm.LLMUnavailable:
            pass
    return {"goal": goal, "day": day, "follow_up": reviews.follow_up(rows, day), "history": history, "stagnant": stagnant,
            "suggestion": suggestion, "source": source, "decision": decision}


class Decision(BaseModel):
    day: dt.date
    decision: Literal["accepted", "ignored"]
    title: str = Field(default="", max_length=256)
    minutes: int = Field(default=15, ge=0, le=240)
    task_id: int | None = None
    source: Literal["local", "ai", "unknown"] = "unknown"


@router.post("/{goal_id}/review/decision")
async def decide(goal_id: int, body: Decision, user: User = Depends(get_current_user),
                 db: AsyncSession = Depends(get_db)):
    if body.day != dt.date.today():
        raise HTTPException(409, "日期已切换，请重新打开复盘")
    title = body.title.strip()
    if body.decision == "accepted" and not title:
        raise HTTPException(422, "请填写待办标题")
    # Claim before creating the action. A concurrent second click cannot add another one.
    where = (GoalSnapshot.user_id == user.id, GoalSnapshot.goal_id == goal_id, GoalSnapshot.day == body.day)
    claimed = await db.execute(update(GoalSnapshot).where(*where, GoalSnapshot.decision.is_(None))
                               .values(decision=body.decision, suggestion=title))
    if not claimed.rowcount:
        raise HTTPException(409, "今日建议已处理或已失效，请重新打开复盘")
    goal = await current_goal(db, user.id, goal_id)
    if goal["status"] != "active" or goal["progress"] >= 1 or goal["next_task_id"] != body.task_id:
        raise HTTPException(409, "计划已变化，请重新打开复盘")
    action_id = None
    if body.decision == "accepted":
        action = Action(user_id=user.id, task_id=body.task_id, goal_id=None if body.task_id else goal_id,
                        title=title, date=body.day, minutes=body.minutes)
        db.add(action)
        await db.flush()
        action_id = action.id
    await db.execute(update(GoalSnapshot).where(*where).values(
        action_id=action_id, decision_context=reviews.decision_context(goal, body.source)
    ))
    await db.commit()
    return {"decision": body.decision, "action_id": action_id}
