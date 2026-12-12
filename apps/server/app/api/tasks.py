"""Goals / multi-granularity tasks / actions / board / today+debt (M2)."""
from __future__ import annotations

import asyncio
import datetime as dt
from typing import Literal
from weakref import WeakValueDictionary

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import delete as sa_delete
from sqlalchemy import func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..auth import get_current_user
from ..db import get_db
from ..models import (
    Action,
    ActionStatus,
    Goal,
    GoalStatus,
    Granularity,
    Task,
    TaskStatus,
    User,
    utcnow,
)

router = APIRouter(prefix="/api", tags=["goals-tasks-actions"])

POSTPONE_LIMIT = 3  # design P0-6
_plan_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()


# ---------- schemas ----------

class GoalIn(BaseModel):
    title: str = Field(min_length=1, max_length=256)
    description: str | None = None
    category: str | None = None
    dimension: str | None = None
    deadline: dt.date | None = None


class GoalUpdateIn(BaseModel):
    title: str | None = None
    description: str | None = None
    category: str | None = None
    dimension: str | None = None
    deadline: dt.date | None = None
    status: GoalStatus | None = None


class TaskIn(BaseModel):
    goal_id: int | None = None
    parent_task_id: int | None = None
    granularity: Granularity
    title: str = Field(min_length=1, max_length=256)
    priority: int = Field(default=2, ge=1, le=3)
    estimate_hours: float | None = None
    due_date: dt.date | None = None


class TaskUpdateIn(BaseModel):
    title: str | None = None
    priority: int | None = Field(default=None, ge=1, le=3)
    due_date: dt.date | None = None
    status: TaskStatus | None = None
    order: int | None = None


class ActionIn(BaseModel):
    task_id: int | None = None
    goal_id: int | None = None
    title: str = Field(min_length=1, max_length=256)
    minutes: int | None = Field(default=None, ge=0, le=240)  # 0/None = 不限时(如"7点起床")
    date: dt.date = Field(default_factory=lambda: dt.date.today())
    recurrence: Literal["daily", "weekly", "monthly"] | None = None  # 完成后自动生成下一次


class ActionUpdateIn(BaseModel):
    title: str | None = None
    minutes: int | None = Field(default=None, ge=0, le=240)
    date: dt.date | None = None


class ActionOut(BaseModel):
    id: int
    task_id: int | None
    goal_id: int | None
    title: str
    minutes: int
    date: dt.date
    status: str
    done_at: dt.datetime | None
    postpone_count: int
    recurrence: str | None = None


def _action_out(a: Action) -> ActionOut:
    return ActionOut(
        id=a.id, task_id=a.task_id, goal_id=a.goal_id, title=a.title, minutes=a.minutes, date=a.date,
        status=a.status.value, done_at=a.done_at, postpone_count=a.postpone_count,
        recurrence=a.recurrence,
    )


async def _owned(db: AsyncSession, model, id_: int, user: User):
    obj = (
        await db.execute(select(model).where(model.id == id_, model.user_id == user.id))
    ).scalar_one_or_none()
    if obj is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{model.__name__} not found")
    return obj


async def _rollover(db: AsyncSession, user: User) -> int:
    """Lazy rollover (P0-6): yesterday-and-older open actions -> +1 day;
    postpone_count >= 3 -> debt. Returns moved count."""
    today = dt.date.today()
    moved = 0
    overdue = (
        await db.execute(
            select(Action).where(
                Action.user_id == user.id,
                Action.status.in_([ActionStatus.open, ActionStatus.debt]),
                Action.date < today,
            )
        )
    ).scalars().all()
    for a in overdue:
        if a.status == ActionStatus.debt:
            continue
        a.postpone_count += 1
        a.date = today
        if a.postpone_count >= POSTPONE_LIMIT:
            a.status = ActionStatus.debt
        moved += 1
    if moved:
        await db.commit()
    return moved


# ---------- goals ----------

def _goal_deadline(goal: Goal) -> str | None:
    """The column is a DateTime, but a deadline is a date: never leak `T00:00:00`."""
    if goal.deadline is None:
        return None
    value = goal.deadline.date() if isinstance(goal.deadline, dt.datetime) else goal.deadline
    return value.isoformat()


def _direct_progress(actions: list[Action]) -> float:
    return round(sum(a.status == ActionStatus.done for a in actions) / len(actions), 3) if actions else 0.0


def _direct_steps(actions: list[Action]) -> dict[str, int]:
    """Steps done / planned for a goal that has no task tree (given-up steps don't count)."""
    return {"direct_done": sum(a.status == ActionStatus.done for a in actions), "direct_total": len(actions)}

def _goal_progress(
    db: AsyncSession,
    goal: Goal,
    tasks_by_goal: dict[int, list[Task]],
    actions_by_task: dict[int | None, list[Action]] | None = None,
) -> float:
    """Read-only computed progress (P1-1): leaf task completion rate; a leaf
    with no sub-tasks counts its own actions completion (fallback task status)."""
    tasks = tasks_by_goal.get(goal.id, [])
    by_parent: dict[int | None, list[Task]] = {}
    for t in tasks:
        by_parent.setdefault(t.parent_task_id, []).append(t)
    actions_by_task = actions_by_task or {}

    def rate(parent_id: int | None) -> float:
        kids = by_parent.get(parent_id, [])
        if not kids:
            return 0.0
        vals = []
        for k in kids:
            if k.status == TaskStatus.done:
                vals.append(1.0)
                continue
            sub = rate(k.id)
            if sub > 0.0:
                vals.append(sub)
                continue
            acts = actions_by_task.get(k.id, [])
            if acts:
                vals.append(sum(1 for a in acts if a.status == ActionStatus.done) / len(acts))
            else:
                vals.append(0.0)
        return sum(vals) / len(vals)

    return round(rate(None), 3)


@router.post("/goals")
async def create_goal(
    body: GoalIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    g = Goal(user_id=user.id, **body.model_dump())
    db.add(g)
    await db.commit()
    await db.refresh(g)
    return {"id": g.id, **body.model_dump(mode="json"), "status": g.status.value}


@router.get("/goals")
async def list_goals(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    goals = (
        await db.execute(select(Goal).where(Goal.user_id == user.id).order_by(Goal.created_at.desc()))
    ).scalars().all()
    tasks = (
        await db.execute(select(Task).where(Task.user_id == user.id))
    ).scalars().all()
    actions = (
        await db.execute(select(Action).where(Action.user_id == user.id))
    ).scalars().all()
    by_goal: dict[int, list[Task]] = {}
    acts_by_task: dict[int | None, list[Action]] = {}
    for t in tasks:
        if t.goal_id:
            by_goal.setdefault(t.goal_id, []).append(t)
    for a in actions:
        acts_by_task.setdefault(a.task_id, []).append(a)
    direct_by_goal = {}
    for action in actions:
        if action.goal_id and action.status != ActionStatus.given_up:
            direct_by_goal.setdefault(action.goal_id, []).append(action)
    return [
        {
            "id": g.id,
            "title": g.title,
            "description": g.description,
            "category": g.category,
            "dimension": g.dimension,
            "deadline": _goal_deadline(g),
            "status": g.status.value,
            "progress": _goal_progress(db, g, by_goal, acts_by_task) if by_goal.get(g.id)
                        else _direct_progress(direct_by_goal.get(g.id, [])),
            "task_count": len(by_goal.get(g.id, [])),
            **_direct_steps(direct_by_goal.get(g.id, [])),
        }
        for g in goals
    ]


@router.put("/goals/{goal_id}")
async def update_goal(
    goal_id: int,
    body: GoalUpdateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    g = await _owned(db, Goal, goal_id, user)
    for k, v in body.model_dump(exclude_unset=True, mode="json").items():
        setattr(g, k, v)
    await db.commit()
    return {"ok": True}


@router.delete("/goals/{goal_id}")
async def delete_goal(
    goal_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    g = await _owned(db, Goal, goal_id, user)
    await db.execute(update(Action).where(Action.goal_id == g.id, Action.user_id == user.id)
                     .values(goal_id=None))
    await db.delete(g)
    await db.commit()
    return {"ok": True}


# ---------- tasks ----------

@router.post("/tasks")
async def create_task(
    body: TaskIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    if body.goal_id:
        await _owned(db, Goal, body.goal_id, user)
    goal_id = body.goal_id
    if body.parent_task_id:
        parent = await _owned(db, Task, body.parent_task_id, user)
        order_rank = {Granularity.year: 0, Granularity.month: 1, Granularity.week: 2}
        if order_rank[body.granularity] <= order_rank[parent.granularity]:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Child granularity must be finer than parent")
        if goal_id is None:
            goal_id = parent.goal_id  # inherit goal from parent chain
    t = Task(user_id=user.id, goal_id=goal_id, **{k: v for k, v in body.model_dump().items() if k != "goal_id"})
    db.add(t)
    await db.commit()
    await db.refresh(t)
    return {"id": t.id, **body.model_dump(mode="json"), "status": t.status.value}


@router.get("/tasks")
async def list_tasks(
    goal_id: int | None = None,
    granularity: Granularity | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    q = select(Task).where(Task.user_id == user.id)
    if goal_id:
        q = q.where(Task.goal_id == goal_id)
    if granularity:
        q = q.where(Task.granularity == granularity)
    q = q.order_by(Task.priority, Task.order)
    tasks = (await db.execute(q)).scalars().all()
    actions = (
        await db.execute(select(Action).where(Action.user_id == user.id))
    ).scalars().all()
    acts_by_task: dict[int | None, list[Action]] = {}
    for a in actions:
        acts_by_task.setdefault(a.task_id, []).append(a)

    def task_progress(t: Task) -> float:
        kids = acts_by_task.get(t.id, [])
        if not kids:
            return 1.0 if t.status == TaskStatus.done else 0.0
        return round(sum(1 for a in kids if a.status == ActionStatus.done) / len(kids), 3)

    return [
        {
            "id": t.id,
            "goal_id": t.goal_id,
            "parent_task_id": t.parent_task_id,
            "granularity": t.granularity.value,
            "title": t.title,
            "priority": t.priority,
            "estimate_hours": t.estimate_hours,
            "due_date": t.due_date.isoformat() if t.due_date else None,
            "status": t.status.value,
            "order": t.order,
            "progress": task_progress(t),
        }
        for t in tasks
    ]


@router.put("/tasks/{task_id}")
async def update_task(
    task_id: int,
    body: TaskUpdateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    t = await _owned(db, Task, task_id, user)
    data = body.model_dump(exclude_unset=True)
    if "status" in data and data["status"] == TaskStatus.done and t.status != TaskStatus.done:
        t.completed_at = utcnow()
    for k, v in data.items():
        setattr(t, k, v)
    await db.commit()
    return {"ok": True}


@router.delete("/tasks/{task_id}")
async def delete_task(
    task_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    t = await _owned(db, Task, task_id, user)
    await db.delete(t)
    await db.commit()
    return {"ok": True}


class GenChildrenIn(BaseModel):
    profile_summary: str | None = None


def _fallback_month_plan(parent_title: str, months: int) -> list[dict]:
    """Progressive monthly plan (foundation -> advancement -> sprint) without LLM."""
    phases = []
    for i in range(1, months + 1):
        pct = round(i / months * 100)
        if i == 1 or months <= 2 and i == 1:
            stage = "打基础:了解全貌、准备资源、建立习惯"
        elif i / months < 0.34:
            stage = "基础期:完成入门内容,建立节奏"
        elif i / months < 0.75:
            stage = "进阶期:加大投入,攻克核心难点"
        else:
            stage = "冲刺期:强化实战、查漏补缺、验收成果"
        hours = 6 + round(i / months * 12)
        phases.append({
            "month_offset": i,
            "title": f"第{i}月:{stage},累计进度约 {pct}%",
            "priority": 1 if i / months >= 0.75 else 2,
            "estimate_hours": hours,
        })
    return phases


@router.post("/tasks/{task_id}/decompose")
async def decompose_task(
    task_id: int,
    body: GenChildrenIn | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Progressive split (redesigned):
    - year task -> MONTHLY PROGRESS PLAN: one month task per month until the
      task's due date (max 12), each stating that month's stage outcome and
      cumulative progress;
    - month task -> week tasks that concretize the month plan.
    Children are a concrete refinement of the parent, never duplicates."""
    t = await _owned(db, Task, task_id, user)
    child_gran = {"year": Granularity.month, "month": Granularity.week}.get(t.granularity)
    if child_gran is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Week tasks are decomposed into actions, not tasks")
    goal_title = ""
    if t.goal_id:
        g = await db.get(Goal, t.goal_id)
        goal_title = g.title if g else ""

    from ..services import llm as llm_svc

    profile = body.profile_summary if body else None
    start = dt.date.today()
    if t.due_date:
        due = t.due_date.date() if hasattr(t.due_date, "date") else t.due_date
    else:
        due = start.replace(month=12, day=1) if t.granularity == Granularity.year else start + dt.timedelta(weeks=4)

    created = []
    degraded = False

    if t.granularity == Granularity.year:
        # ---- monthly progress plan: from NOW to the expected completion date,
        #循序渐进 (foundation -> advancement -> sprint) ----
        months = max(1, min(12, (due.year - start.year) * 12 + (due.month - start.month) + 1))
        try:
            plan = await llm_svc.generate_month_plan(
                db, goal_title or t.title, t.title, months, profile or ""
            )
            degraded = False
        except llm_svc.LLMUnavailable:
            plan = _fallback_month_plan(t.title, months)
            degraded = True
        for item in plan[:months]:
            offset = int(item.get("month_offset") or len(created) + 1)
            month_date = start.replace(day=1) + dt.timedelta(days=30 * (offset - 1))
            ct = Task(
                user_id=user.id, goal_id=t.goal_id, parent_task_id=t.id,
                granularity=Granularity.month,
                title=item.get("title") or f"第{offset}月阶段成果",
                priority=item.get("priority", 2), estimate_hours=item.get("estimate_hours"),
                due_date=month_date, order=offset,
            )
            db.add(ct)
            created.append(ct)
    else:
        # ---- month -> week tasks (unchanged logic) ----
        try:
            children = await llm_svc.generate_tasks(
                db, goal_title or t.title, "", child_gran.value, profile or "", parent_context=t.title
            )
            degraded = False
        except llm_svc.LLMUnavailable:
            children = llm_svc.fallback_tasks(goal_title or t.title, child_gran.value)
            degraded = True
        for c in children:
            ct = Task(
                user_id=user.id, goal_id=t.goal_id, parent_task_id=t.id,
                granularity=child_gran, title=c.get("title", ""),
                priority=c.get("priority", 2), estimate_hours=c.get("estimate_hours"),
            )
            db.add(ct)
            created.append(ct)

    await db.commit()
    return {
        "children": [
            {"id": c.id, "title": c.title, "granularity": c.granularity.value,
             "due_date": c.due_date.isoformat() if c.due_date else None}
            for c in created
        ],
        "degraded": degraded,
    }


# ---------- actions ----------

@router.post("/actions", response_model=ActionOut)
async def create_action(
    body: ActionIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    if body.task_id:
        await _owned(db, Task, body.task_id, user)
    if body.goal_id is not None:
        if body.task_id is not None:
            raise HTTPException(422, "待办可直接关联目标，或关联目标下的任务")
        await _owned(db, Goal, body.goal_id, user)
    a = Action(user_id=user.id, status=ActionStatus.open, minutes=body.minutes or 0, **{k: v for k, v in body.model_dump().items() if k != "minutes"})
    db.add(a)
    await db.commit()
    await db.refresh(a)
    return _action_out(a)


@router.get("/actions", response_model=list[ActionOut])
async def list_actions(
    date: dt.date | None = None,
    status: ActionStatus | None = None,
    task_id: int | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await _rollover(db, user)  # lazy rollover on read (P0-6)
    q = select(Action).where(Action.user_id == user.id)
    if date:
        q = q.where(Action.date == date)
    if status:
        q = q.where(Action.status == status)
    if task_id:
        q = q.where(Action.task_id == task_id)
    q = q.order_by(Action.date, Action.id)
    return [_action_out(a) for a in (await db.execute(q)).scalars().all()]


@router.put("/actions/{action_id}", response_model=ActionOut)
async def update_action(
    action_id: int,
    body: ActionUpdateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    a = await _owned(db, Action, action_id, user)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(a, k, v)
    await db.commit()
    await db.refresh(a)
    return _action_out(a)


@router.delete("/actions/{action_id}")
async def delete_action(
    action_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Remove a todo entirely (user-added items or unwanted auto-generated ones)."""
    a = await _owned(db, Action, action_id, user)
    await db.delete(a)
    await db.commit()
    return {"ok": True}


class BatchDeleteIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=50)


@router.post("/actions/batch-delete")
async def batch_delete_actions(
    body: BatchDeleteIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """批量删除待办/欠账：先校验全部归属（任一不存在则整批拒绝），再统一删除。"""
    actions = (await db.execute(
        select(Action).where(Action.user_id == user.id, Action.id.in_(body.ids))
    )).scalars().all()
    found_ids = {a.id for a in actions}
    missing = [action_id for action_id in body.ids if action_id not in found_ids]
    if missing:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"待办不存在：{missing[:5]}")
    for a in actions:
        await db.delete(a)
    await db.commit()
    return {"deleted": len(actions)}


@router.post("/actions/{action_id}/complete", response_model=ActionOut)
async def complete_action(
    action_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    a = await _owned(db, Action, action_id, user)
    now = utcnow()
    await db.execute(
        update(Action).where(Action.id == a.id, Action.user_id == user.id, Action.status != ActionStatus.done)
        .values(status=ActionStatus.done, done_at=now, growth_earned_on=func.coalesce(Action.growth_earned_on, now.date()))
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    await db.refresh(a)
    if a.recurrence:
        await _spawn_recurrence(db, a)
    return _action_out(a)


def _next_recurrence_date(day: dt.date, recurrence: str) -> dt.date:
    """下一次循环日期：每天 +1、每周 +7、每月同日（月末截断）。"""
    if recurrence == "daily":
        return day + dt.timedelta(days=1)
    if recurrence == "weekly":
        return day + dt.timedelta(days=7)
    next_year, next_month = (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)
    month_last = (dt.date(next_year, next_month, 28) + dt.timedelta(days=7)).replace(day=1) - dt.timedelta(days=1)
    return dt.date(next_year, next_month, min(day.day, month_last.day))


async def _spawn_recurrence(db: AsyncSession, a: Action) -> Action | None:
    """循环待办完成后生成下一次；同标题的开放循环已排到该日期或更晚时不再重复。"""
    next_day = _next_recurrence_date(a.date, a.recurrence)
    existing = (await db.execute(
        select(Action).where(
            Action.user_id == a.user_id, Action.recurrence == a.recurrence, Action.title == a.title,
            Action.status == ActionStatus.open, Action.date >= next_day,
        ).limit(1)
    )).scalar_one_or_none()
    if existing:
        return None
    spawned = Action(
        user_id=a.user_id, task_id=a.task_id, goal_id=a.goal_id, title=a.title,
        minutes=a.minutes, date=next_day, recurrence=a.recurrence, status=ActionStatus.open,
    )
    db.add(spawned)
    await db.commit()
    await db.refresh(spawned)
    return spawned


@router.post("/actions/{action_id}/reopen", response_model=ActionOut)
async def reopen_action(
    action_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Undo completion: revert status, no history log (v1 simplification, P0-3)."""
    a = await _owned(db, Action, action_id, user)
    a.status = ActionStatus.open
    a.done_at = None
    await db.commit()
    await db.refresh(a)
    return _action_out(a)


@router.post("/actions/{action_id}/debt/{op}", response_model=ActionOut)
async def debt_operation(
    action_id: int,
    op: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Debt actions: do-today / give-up (P0-6)."""
    a = await _owned(db, Action, action_id, user)
    if a.status != ActionStatus.debt:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Action is not in debt state")
    if op == "do":
        a.status = ActionStatus.open
        a.postpone_count = 0
        a.date = dt.date.today()
    elif op == "giveup":
        a.status = ActionStatus.given_up
    else:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "op must be 'do' or 'giveup'")
    await db.commit()
    await db.refresh(a)
    return _action_out(a)


@router.get("/today")
async def today(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Today view: today's open actions + debts + summary counters.
    Lazy catch-up: if the 02:00 auto-plan hasn't run today and it's past 02:00,
    run it on first open (design: daily 02:00 auto split)."""
    from ..models import AutoPlanLog

    today_d = dt.date.today()
    logged = (
        await db.execute(
            select(AutoPlanLog).where(
                AutoPlanLog.user_id == user.id, AutoPlanLog.plan_date == today_d
            )
        )
    ).scalar_one_or_none()
    auto_plan = None
    if logged is None and dt.datetime.now().hour >= 2:
        has_tasks = (
            await db.execute(
                select(Task.id).where(Task.user_id == user.id, Task.status != TaskStatus.done).limit(1)
            )
        ).scalar_one_or_none()
        if has_tasks:
            try:
                planned = await run_auto_plan(db, user, manual=False)
                # surface what the system added on its own so the UI can explain and undo it
                if planned.get("created"):
                    auto_plan = {
                        "created": [item["id"] for item in planned["created"]],
                        "degraded": bool(planned.get("degraded")),
                    }
            except Exception:
                await db.rollback()
                await db.refresh(user)
    await _rollover(db, user)
    actions = (
        await db.execute(
            select(Action).where(
                Action.user_id == user.id, Action.date == today_d
            )
        )
    ).scalars().all()
    debts = (
        await db.execute(
            select(Action).where(Action.user_id == user.id, Action.status == ActionStatus.debt)
        )
    ).scalars().all()
    done = [a for a in actions if a.status == ActionStatus.done]
    focus = sum(a.minutes for a in done)
    active_actions = [a for a in actions if a.status in (ActionStatus.open, ActionStatus.done)]
    linked = {a.goal_id for a in [*active_actions, *debts] if a.goal_id is not None}
    titles = dict((await db.execute(select(Goal.id, Goal.title).where(
        Goal.user_id == user.id, Goal.id.in_(linked)
    ))).all()) if linked else {}

    def display_action(a):
        return {**_action_out(a).model_dump(mode="json"), "goal_title": titles.get(a.goal_id)}

    return {
        "date": today_d.isoformat(),
        "actions": [display_action(a) for a in active_actions],
        "debts": [display_action(a) for a in debts],
        "summary": {
            "total": len(active_actions),
            "done": len(done),
            "focus_minutes": focus,
        },
        "auto_plan": auto_plan,
    }


# ---------- board ----------


class AutoPlanUndoIn(BaseModel):
    action_ids: list[int] = Field(max_length=20)


@router.post("/today/auto-plan/undo")
async def undo_auto_plan(
    body: AutoPlanUndoIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Take back what automatic planning added today. Only untouched actions of
    this account, dated today, are removed; the plan log stays so nothing is re-added."""
    if body.action_ids:
        removed = await db.execute(
            sa_delete(Action).where(
                Action.id.in_(body.action_ids),
                Action.user_id == user.id,
                Action.status == ActionStatus.open,
                Action.date == dt.date.today(),
                Action.done_at.is_(None),
                Action.growth_earned_on.is_(None),
            )
        )
        await db.commit()
        return {"removed": removed.rowcount}
    return {"removed": 0}

@router.post("/today/auto-plan")
async def auto_plan_today(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Plan on demand, with optional AI assistance."""
    result = await run_auto_plan(db, user, manual=True)
    return result


async def run_auto_plan(db: AsyncSession, user: User, manual: bool = False, day: dt.date | None = None) -> dict:
    """Serialize on-demand and automatic planning for the same account."""
    lock = _plan_locks.setdefault(user.id, asyncio.Lock())
    async with lock:
        return await _plan_actions(db, user, manual, day or dt.date.today())


async def _plan_actions(db: AsyncSession, user: User, manual: bool, today: dt.date) -> dict:
    from ..models import AutoPlanLog
    from ..services import llm as llm_svc

    if not manual:
        logged = (
            await db.execute(
                select(AutoPlanLog).where(
                    AutoPlanLog.user_id == user.id, AutoPlanLog.plan_date == today
                )
            )
        ).scalar_one_or_none()
        if logged:
            return {"created": [], "skipped_existing": 0, "degraded": False, "already_ran": True}

    await _rollover(db, user)

    tasks = (
        await db.execute(
            select(Task).where(
                Task.user_id == user.id,
                Task.status != TaskStatus.done,
            )
        )
    ).scalars().all()
    existing = (
        await db.execute(
            select(Action).where(Action.user_id == user.id, Action.date == today)
        )
    ).scalars().all()
    tasks_with_action_today = {a.task_id for a in existing if a.task_id is not None}

    # preference: week -> month -> year, doing before backlog, nearer due first
    rank = {Granularity.week: 0, Granularity.month: 1, Granularity.year: 2}
    candidates = sorted(
        [t for t in tasks if t.id not in tasks_with_action_today],
        key=lambda t: (
            rank[t.granularity],
            0 if t.status == TaskStatus.doing else 1,
            t.due_date.date() if t.due_date else dt.date.max,
        ),
    )[:5]

    if not tasks and not manual:
        return {"created": [], "skipped_existing": 0, "degraded": False}

    created = []
    degraded = False
    for t in candidates:
        acts = []
        if manual:
            try:
                acts = await llm_svc.generate_actions(db, t.title, None)
            except llm_svc.LLMUnavailable:
                degraded = True
        else:
            degraded = True
        first = acts[0] if acts and isinstance(acts[0], dict) else {}
        duration = first.get("minutes")
        a = Action(
            user_id=user.id, task_id=t.id,
            title=str(first.get("title") or f"推进：{t.title}")[:256],
            minutes=duration if isinstance(duration, int) and 0 <= duration <= 240 else 30,
            date=today, status=ActionStatus.open,
        )
        created.append(a)
    if not manual:
        claimed = await db.execute(sqlite_insert(AutoPlanLog).values(
            user_id=user.id, plan_date=today, created_count=len(created)
        ).on_conflict_do_nothing(index_elements=["user_id", "plan_date"]))
        if not claimed.rowcount:
            return {"created": [], "skipped_existing": 0, "degraded": False, "already_ran": True}
    db.add_all(created)
    if created or not manual:
        await db.commit()
    return {
        "created": [
            {"id": a.id, "title": a.title, "minutes": a.minutes, "task_id": a.task_id}
            for a in created
        ],
        "skipped_existing": len(tasks_with_action_today),
        "degraded": degraded,
    }


def _derive_status(own: TaskStatus, children_status: list[TaskStatus]) -> TaskStatus:
    """Parent status derived from children (需求): all done -> done;
    any doing/done -> doing; else backlog."""
    if not children_status:
        return own
    if all(s == TaskStatus.done for s in children_status):
        return TaskStatus.done
    if any(s in (TaskStatus.doing, TaskStatus.done) for s in children_status):
        return TaskStatus.doing
    return TaskStatus.backlog


@router.get("/board")
async def board(
    dimension: str = Query(default="week", pattern="^(goal|sub|month|week)$"),
    goal_id: int | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Kanban by dimension: 目标 / 子目标 / 月度进度规划 / 周任务.
    Upper-layer statuses are derived from lower layers (需求)."""
    from ..models import Goal as GoalModel, GoalStatus

    all_tasks = (
        await db.execute(select(Task).where(Task.user_id == user.id))
    ).scalars().all()
    actions = (
        await db.execute(select(Action).where(Action.user_id == user.id))
    ).scalars().all()
    acts_by_task: dict[int | None, list[Action]] = {}
    for a in actions:
        acts_by_task.setdefault(a.task_id, []).append(a)
    tasks_by_id = {t.id: t for t in all_tasks}
    children: dict[int | None, list[Task]] = {}
    for t in all_tasks:
        children.setdefault(t.parent_task_id, []).append(t)

    def eff_status(t: Task) -> TaskStatus:
        kids = children.get(t.id, [])
        if kids:
            return _derive_status(t.status, [eff_status(k) for k in kids])
        if t.status == TaskStatus.done:
            return TaskStatus.done  # manual completion wins
        # leaf: derive from its actions (待办完成情况)
        acts = acts_by_task.get(t.id, [])
        if acts:
            done = sum(1 for a in acts if a.status == ActionStatus.done)
            if done == len(acts):
                return TaskStatus.done
            if done > 0:
                return TaskStatus.doing
        return t.status

    def card(t: Task, derived: bool) -> dict:
        kids = acts_by_task.get(t.id, [])
        prog = (
            round(sum(1 for a in kids if a.status == ActionStatus.done) / len(kids), 3)
            if kids
            else (1.0 if t.status == TaskStatus.done else 0.0)
        )
        parent = tasks_by_id.get(t.parent_task_id)
        return {
            "id": t.id,
            "title": t.title,
            "goal_id": t.goal_id,
            "parent_title": parent.title if parent else None,
            "priority": t.priority,
            "due_date": t.due_date.isoformat() if t.due_date else None,
            "progress": prog,
            "derived": derived,
        }

    if dimension == "goal":
        # finished goals stay visible in the "done" column; paused/abandoned ones leave the board
        goals = (
            await db.execute(
                select(GoalModel).where(
                    GoalModel.user_id == user.id,
                    GoalModel.status.in_([GoalStatus.active, GoalStatus.done]),
                )
            )
        ).scalars().all()
        by_goal: dict[int | None, list[Task]] = {}
        for t in all_tasks:
            if t.granularity == Granularity.year and not t.parent_task_id:
                by_goal.setdefault(t.goal_id, []).append(t)

        def goal_eff(g: GoalModel) -> TaskStatus:
            subs = by_goal.get(g.id, [])
            if not subs:
                progress = _direct_progress(direct_actions(g.id))
                if progress:
                    return TaskStatus.done if progress == 1 else TaskStatus.doing
            return _derive_status(
                TaskStatus.done if g.status == GoalStatus.done else TaskStatus.backlog,
                [eff_status(s) for s in subs],
            )

        columns: dict[str, list] = {"backlog": [], "doing": [], "done": []}
        col_of = {TaskStatus.backlog: "backlog", TaskStatus.doing: "doing", TaskStatus.done: "done"}
        def direct_actions(goal_id):
            return [a for a in actions if a.goal_id == goal_id and a.status != ActionStatus.given_up]

        for g in goals:
            # a goal the user finished by hand is done, whatever its children say
            st = TaskStatus.done if g.status == GoalStatus.done else goal_eff(g)
            columns[col_of[st]].append({
                "id": g.id, "title": g.title, "goal_id": g.id,
                "priority": 2, "due_date": _goal_deadline(g),
                "progress": _goal_progress(db, g, by_goal, acts_by_task) if by_goal.get(g.id)
                            else _direct_progress(direct_actions(g.id)), "derived": True,
            })
        return {"dimension": "goal", "columns": columns}

    gran = {"sub": Granularity.year, "month": Granularity.month, "week": Granularity.week}[dimension]
    q = select(Task).where(Task.user_id == user.id, Task.granularity == gran)
    if goal_id:
        q = q.where(Task.goal_id == goal_id)
    q = q.order_by(Task.priority, Task.order)
    items = (await db.execute(q)).scalars().all()

    columns = {"backlog": [], "doing": [], "done": []}
    for t in items:
        st = eff_status(t)
        has_children = bool(children.get(t.id))
        columns[st.value].append({**card(t, has_children), "derived_status": st.value if has_children else None})
    return {"dimension": dimension, "columns": columns}
