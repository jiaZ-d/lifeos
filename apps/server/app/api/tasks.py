"""Goals / multi-granularity tasks / actions / board / today+debt (M2)."""
from __future__ import annotations

import datetime as dt
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import delete as sa_delete
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import get_current_user
from ..db import get_db
from ..services import workspace
from ..services.progress import Progress, goal_list
from ..services.planning import AUTO_PLAN_TIME, budget_summary, preview, recommended_load, rollover, run_auto_plan
from ..models import (
    Action,
    ActionStatus,
    Entry,
    KnowledgeNote,
    Goal,
    GoalStatus,
    GoalSnapshot,
    Granularity,
    Task,
    TaskStatus,
    User,
    utcnow,
)

router = APIRouter(prefix="/api", tags=["goals-tasks-actions"])

# ---------- schemas ----------

class GoalIn(BaseModel):
    title: str = Field(min_length=1, max_length=256)
    description: str | None = None
    category: str | None = None
    dimension: str | None = None
    deadline: dt.date | None = None
    tracking: Literal["plan", "habit", "numeric"] = "plan"
    target: float | None = Field(default=None, gt=0, le=1e12)
    unit: str | None = Field(default=None, max_length=16)


class GoalUpdateIn(BaseModel):
    title: str | None = None
    description: str | None = None
    category: str | None = None
    dimension: str | None = None
    deadline: dt.date | None = None
    status: GoalStatus | None = None
    current_value: float = Field(default=0, ge=0, le=1e12)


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
    actual_minutes: int | None
    original_minutes: int | None
    original_date: dt.date | None
    date: dt.date
    status: str
    done_at: dt.datetime | None
    postpone_count: int
    recurrence: str | None = None


def _action_out(a: Action) -> ActionOut:
    return ActionOut(
        id=a.id, task_id=a.task_id, goal_id=a.goal_id, title=a.title, minutes=a.minutes, date=a.date,
        actual_minutes=a.actual_minutes, original_minutes=a.original_minutes, original_date=a.original_date,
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


# ---------- goals ----------

@router.post("/goals")
async def create_goal(
    body: GoalIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    if body.tracking != "plan" and body.target is None:
        raise HTTPException(422, "请填写目标值")
    if body.tracking == "habit" and (body.target > 7 or not body.target.is_integer()):
        raise HTTPException(422, "每周目标为 1 到 7 天")
    g = Goal(user_id=user.id, **body.model_dump())
    db.add(g)
    await db.commit()
    await db.refresh(g)
    return {"id": g.id, **body.model_dump(mode="json"), "status": g.status.value}


@router.get("/goals")
async def list_goals(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await goal_list(db, user.id)


@router.get("/goals/options")
async def goal_options(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    rows = await db.execute(select(Goal.id, Goal.title, Goal.status).where(
        Goal.user_id == user.id).order_by(Goal.created_at.desc()))
    return [dict(row._mapping) for row in rows]


@router.get("/goals/{goal_id}/materials")
async def goal_materials(goal_id: int, page: int = Query(1, ge=1, le=1000000),
                         user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await _owned(db, Goal, goal_id, user)
    return await workspace.materials(db, user.id, goal_id, page)


@router.get("/today/focus")
async def today_focus(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await workspace.focus(db, user.id, dt.date.today())


@router.put("/goals/{goal_id}")
async def update_goal(
    goal_id: int,
    body: GoalUpdateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    g = await _owned(db, Goal, goal_id, user)
    if "current_value" in body.model_fields_set and g.tracking != "numeric":
        raise HTTPException(422, "仅数值目标可手动更新进度")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(g, k, v)
    await db.commit()
    return {"ok": True}


@router.delete("/goals/{goal_id}")
async def delete_goal(
    goal_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    g = await _owned(db, Goal, goal_id, user)
    await db.execute(sa_delete(GoalSnapshot).where(GoalSnapshot.goal_id == g.id))
    task_ids = select(Task.id).where(Task.user_id == user.id, Task.goal_id == g.id)
    await db.execute(update(Action).where(Action.user_id == user.id, Action.task_id.in_(task_ids))
                     .values(task_id=None))
    await db.execute(update(Action).where(Action.goal_id == g.id, Action.user_id == user.id)
                     .values(goal_id=None))
    await db.execute(sa_delete(Task).where(Task.user_id == user.id, Task.goal_id == g.id))
    for model in (Entry, KnowledgeNote):
        await db.execute(update(model).where(model.user_id == user.id, model.goal_id == g.id)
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
        if goal_id is not None and goal_id != parent.goal_id:
            raise HTTPException(422, "子任务必须与父任务属于同一目标")
        if goal_id is None:
            goal_id = parent.goal_id  # inherit goal from parent chain
    t = Task(user_id=user.id, goal_id=goal_id, **{k: v for k, v in body.model_dump().items() if k != "goal_id"})
    db.add(t)
    await db.commit()
    await db.refresh(t)
    return {"id": t.id, **body.model_dump(mode="json"), "goal_id": t.goal_id, "status": t.status.value}


@router.get("/tasks")
async def list_tasks(
    goal_id: int | None = None,
    granularity: Granularity | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    plan = await Progress.load(db, user.id)
    tasks = [t for t in plan.tasks.values() if (not goal_id or t.goal_id == goal_id)
             and (not granularity or t.granularity == granularity)]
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
            "progress": round(plan.task(t)[0], 3),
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
    ids = {t.id}
    while children := set((await db.scalars(select(Task.id).where(
        Task.user_id == user.id, Task.parent_task_id.in_(ids), Task.id.not_in(ids)
    ))).all()):
        ids.update(children)
    await db.execute(update(Action).where(Action.user_id == user.id, Action.task_id.in_(ids)).values(task_id=None))
    await db.execute(sa_delete(Task).where(Task.id.in_(ids)))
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
            # The plan uses one-based calendar months, including the current month.
            years, month = divmod(start.month - 1 + offset - 1, 12)
            month_date = dt.date(start.year + years, month + 1, 1)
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
    await rollover(db, user)  # lazy rollover on read (P0-6)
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
    changes = body.model_dump(exclude_unset=True)
    if any(value is None for value in changes.values()):
        raise HTTPException(422, "待办标题、时长和日期不能设为空值")
    if changes:
        a.auto_planned_on = None
    if a.status == ActionStatus.open and changes.get("date", a.date) > a.date:
        a.postpone_count += 1
    for k, v in changes.items():
        setattr(a, k, v)
    await db.commit()
    await db.refresh(a)
    return _action_out(a)


class ActualTimeIn(BaseModel):
    minutes: int | None = Field(ge=1, le=1440, strict=True)


@router.put("/actions/{action_id}/actual", response_model=ActionOut)
async def record_actual_time(
    action_id: int,
    body: ActualTimeIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    action = await _owned(db, Action, action_id, user)
    result = await db.execute(update(Action).where(
        Action.id == action.id, Action.user_id == user.id, Action.status == ActionStatus.done,
        Action.done_at.is_not(None),
    ).values(actual_minutes=body.minutes))
    if not result.rowcount:
        raise HTTPException(409, "只能为已完成的待办记录实际用时")
    await db.commit()
    await db.refresh(action)
    return _action_out(action)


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
    a.auto_planned_on = None
    a.done_at = None
    a.actual_minutes = None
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
    today_d = dt.date.today()
    auto_plan = None
    planned = None
    if dt.datetime.now().time() >= AUTO_PLAN_TIME:
        try:
            planned = await run_auto_plan(db, user, day=today_d)
            if planned["created"]:
                auto_plan = {
                    "created": [item["id"] for item in planned["created"]],
                    "degraded": planned["degraded"],
                }
        except Exception:
            logging.getLogger(__name__).exception("Failed to catch up today's plan")
            await db.rollback()
            await db.refresh(user)
    if planned is None or planned.get("already_ran"):
        await rollover(db, user, today_d)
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
    visible = active_actions + list(debts)
    task_ids = {a.task_id for a in visible if a.task_id is not None}
    task_goals = dict((await db.execute(select(Task.id, Task.goal_id).where(
        Task.user_id == user.id, Task.id.in_(task_ids)
    ))).all()) if task_ids else {}
    linked = {a.goal_id or task_goals.get(a.task_id) for a in visible} - {None}
    titles = dict((await db.execute(select(Goal.id, Goal.title).where(
        Goal.user_id == user.id, Goal.id.in_(linked)
    ))).all()) if linked else {}

    review_goals = dict((await db.execute(select(GoalSnapshot.action_id, GoalSnapshot.goal_id).where(
        GoalSnapshot.user_id == user.id, GoalSnapshot.action_id.in_([a.id for a in active_actions])
    ))).all())

    def display_action(a):
        return {**_action_out(a).model_dump(mode="json"),
                "goal_title": titles.get(a.goal_id or task_goals.get(a.task_id)),
                "review_goal_id": review_goals.get(a.id)}

    return {
        "date": today_d.isoformat(),
        "actions": [display_action(a) for a in active_actions],
        "debts": [display_action(a) for a in debts],
        "summary": {
            "total": len(active_actions),
            "done": len(done),
            "focus_minutes": focus,
            "actual_minutes": sum(a.actual_minutes or 0 for a in done) or None,
        },
        "budget": budget_summary(user.daily_budget, active_actions),
        "recommendation": await recommended_load(db, user.id, today_d),
        "auto_plan": auto_plan,
        "undoable_plan_ids": [a.id for a in active_actions if a.auto_planned_on == today_d
                              and a.status == ActionStatus.open and a.growth_earned_on is None],
    }


# ---------- board ----------


class BudgetIn(BaseModel):
    minutes: int | None = Field(ge=0, le=1440, strict=True)


@router.put("/today/budget")
async def set_budget(body: BudgetIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    user.daily_budget = body.minutes
    await db.commit()
    return {"limit": user.daily_budget}


@router.get("/today/plan-preview")
async def plan_preview(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await preview(db, user.id, dt.date.today())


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
                Action.auto_planned_on == dt.date.today(),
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


@router.get("/board")
async def board(
    dimension: str = Query(default="week", pattern="^(goal|sub|month|week)$"),
    goal_id: int | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Kanban by dimension: 目标 / 子目标 / 月度进度规划 / 周任务.
    Upper-layer statuses are derived from lower layers (需求)."""
    plan = await Progress.load(db, user.id)
    columns = {"backlog": [], "doing": [], "done": []}
    if dimension == "goal":
        for g in await plan.goals(db, user.id, dt.date.today()):
            if g["status"] not in ("active", "done") or (goal_id and g["id"] != goal_id):
                continue
            columns[g["column"]].append({
                "id": g["id"], "title": g["title"], "goal_id": g["id"],
                "priority": 2, "due_date": g["deadline"], "progress": g["progress"], "derived": True,
            })
    else:
        gran = {"sub": Granularity.year, "month": Granularity.month, "week": Granularity.week}[dimension]
        for task in plan.tasks.values():
            if task.granularity != gran or (goal_id and task.goal_id != goal_id):
                continue
            rate, state = plan.task(task)
            derived = bool(plan.children[task.id])
            parent = plan.tasks.get(task.parent_task_id)
            columns[state.value].append({
                "id": task.id, "title": task.title, "goal_id": task.goal_id,
                "parent_title": parent.title if parent else None, "priority": task.priority,
                "due_date": task.due_date.isoformat() if task.due_date else None,
                "progress": round(rate, 3), "derived": derived, "derived_status": state.value if derived else None,
            })
    return {"dimension": dimension, "columns": columns}
