"""Goals / multi-granularity tasks / actions / board / today+debt (M2)."""
from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from itertools import batched
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete as sa_delete, func
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user
from ..config import settings
from ..db import get_db
from ..services import effort, plan_receipts, timers, workspace
from ..services.progress import Progress, goal_list
from ..services.planning import budget_summary, recommended_load, rollover, run_auto_plan, scheduled_ids
from ..models import (
    Action,
    ActionStatus,
    CaptureReceipt,
    Entry,
    KnowledgeNote,
    Goal,
    GoalAutoPlan,
    GoalStatus,
    GoalSnapshot,
    Granularity,
    Task,
    TaskStatus,
    User,
    WorkSession,
    utcnow,
    version_timestamp,
)

from . import plan_writes

router = RouteGroup(prefix="/api", tags=["goals-tasks-actions"])

# ---------- schemas ----------

class TitleFields(BaseModel):
    @field_validator("title", mode="before", check_fields=False)
    @classmethod
    def clean_title(cls, value):
        if value is None:
            raise ValueError("标题不能为空")
        return value.strip() if isinstance(value, str) else value


class GoalIn(TitleFields):
    title: str = Field(min_length=1, max_length=256)
    description: str | None = None
    category: str | None = None
    dimension: str | None = None
    deadline: dt.date | None = None
    tracking: Literal["plan", "habit", "numeric"] = "plan"
    target: float | None = Field(default=None, gt=0, le=1e12)
    unit: str | None = Field(default=None, max_length=16)


class GoalUpdateIn(TitleFields):
    version: str | None = Field(default=None, min_length=1, max_length=48)
    title: str | None = Field(default=None, min_length=1, max_length=256)
    description: str | None = None
    category: str | None = None
    dimension: str | None = None
    deadline: dt.date | None = None
    status: GoalStatus | None = None
    current_value: float = Field(default=0, ge=0, le=1e12)


class GoalAutoPlanIn(BaseModel, extra="forbid"):
    enabled: bool = Field(strict=True)
    version: str = Field(min_length=1, max_length=48)


class TaskIn(TitleFields):
    goal_id: int | None = None
    parent_task_id: int | None = None
    granularity: Granularity
    title: str = Field(min_length=1, max_length=256)
    priority: int = Field(default=2, ge=1, le=3)
    estimate_hours: float | None = None
    due_date: dt.date | None = None


class TaskUpdateIn(TitleFields):
    version: str | None = Field(default=None, min_length=1, max_length=48)
    title: str | None = Field(default=None, min_length=1, max_length=256)
    priority: int | None = Field(default=None, ge=1, le=3)
    due_date: dt.date | None = None
    status: TaskStatus | None = None
    order: int | None = None


class ActionIn(TitleFields):
    next_week: dt.date | None = None
    request_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    task_id: int | None = None
    goal_id: int | None = None
    title: str = Field(min_length=1, max_length=256)
    minutes: int | None = Field(default=None, ge=0, le=240)  # 0/None = 不限时(如"7点起床")
    date: dt.date = Field(default_factory=lambda: dt.date.today())
    recurrence: Literal["daily", "weekly", "monthly"] | None = None  # 完成后自动生成下一次


class ActionUpdateIn(TitleFields):
    next_week: dt.date | None = None
    version: str | None = Field(default=None, min_length=1, max_length=48)
    title: str | None = Field(default=None, min_length=1, max_length=256)
    minutes: int | None = Field(default=None, ge=0, le=240)
    date: dt.date | None = None


class ActionOut(BaseModel):
    id: int
    version: str
    session_only: bool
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
    rollover_count: int
    recorded_minutes: int | None
    resume_note: str | None
    wait_reason: str | None
    reserve_date: dt.date | None
    reserve_minutes: int | None
    check_on: dt.date | None
    recurrence: str | None = None


def _action_out(a: Action) -> ActionOut:
    return ActionOut(
        version=plan_receipts.version(a), session_only=a.session_only,
        id=a.id, task_id=a.task_id, goal_id=a.goal_id, title=a.title, minutes=a.minutes, date=a.date,
        actual_minutes=a.actual_minutes, original_minutes=a.original_minutes, original_date=a.original_date,
        status=a.status.value, done_at=a.done_at, postpone_count=a.postpone_count,
        recurrence=a.recurrence, rollover_count=a.rollover_count,
        recorded_minutes=a.recorded_minutes, resume_note=a.resume_note,
        wait_reason=a.wait_reason, check_on=a.check_on,
        reserve_date=a.reserve_date, reserve_minutes=a.reserve_minutes,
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
async def list_goals(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await goal_list(db, user.id)


@router.get("/goals/options")
async def goal_options(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> list[dict]:
    rows = await db.execute(select(Goal.id, Goal.title, Goal.status).where(
        Goal.user_id == user.id).order_by(Goal.created_at.desc()))
    return [dict(row._mapping) for row in rows]


@router.get("/goals/{goal_id}/materials")
async def goal_materials(goal_id: int, page: int = Query(1, ge=1, le=1000000),
                         user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    await _owned(db, Goal, goal_id, user)
    return await workspace.materials(db, user.id, goal_id, page)


@router.get("/today/focus")
async def today_focus(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    return await workspace.focus(db, user.id, dt.date.today())


@router.put("/goals/{goal_id}/auto-plan")
async def set_goal_auto_plan(
    goal_id: int, body: GoalAutoPlanIn,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """One goal's local permission. Changing it never schedules or removes an action."""
    await plan_writes.lock_account(db, user.id)
    goal = await _owned(db, Goal, goal_id, user)
    if body.version != plan_receipts.version(goal):
        raise HTTPException(409, "目标或授权已变化，请刷新后重新确认。")
    if body.enabled and goal.status != GoalStatus.active:
        raise HTTPException(409, "只有进行中的目标可以开启自动排程。")
    grant = await db.get(GoalAutoPlan, (user.id, goal_id))
    if body.enabled != (grant is not None):
        if body.enabled:
            grant = GoalAutoPlan(user_id=user.id, goal_id=goal_id, starts_on=dt.date.today() + dt.timedelta(days=1))
            db.add(grant)
        else:
            await db.delete(grant)
        goal.updated_at = version_timestamp(goal.updated_at)
    await db.commit()
    return {"enabled": body.enabled, "version": plan_receipts.version(goal),
            "starts_on": grant.starts_on if body.enabled else None}


@router.put("/goals/{goal_id}")
async def update_goal(
    goal_id: int,
    body: GoalUpdateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await plan_writes.lock_account(db, user.id)
    g = await _owned(db, Goal, goal_id, user)
    if body.version and body.version != plan_receipts.version(g):
        raise HTTPException(409, "目标已变化，请刷新后重新编辑。")
    if "current_value" in body.model_fields_set and g.tracking != "numeric":
        raise HTTPException(422, "仅数值目标可手动更新进度")
    changes = body.model_dump(exclude_unset=True, exclude={"version"})
    if changes.get("status", g.status) is None:
        raise HTTPException(422, "目标状态不能为空。")
    for k, v in changes.items():
        setattr(g, k, v)
    if g.status != GoalStatus.active:
        g.priority_month = None
        await db.execute(sa_delete(GoalAutoPlan).where(
            GoalAutoPlan.user_id == user.id, GoalAutoPlan.goal_id == g.id))
    await db.commit()
    return {"ok": True}


@router.delete("/goals/{goal_id}")
async def delete_goal(
    goal_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    await plan_writes.lock_account(db, user.id)
    g = await _owned(db, Goal, goal_id, user)
    await db.execute(sa_delete(GoalAutoPlan).where(
        GoalAutoPlan.user_id == user.id, GoalAutoPlan.goal_id == g.id))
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
    if body.goal_id is not None:
        await _owned(db, Goal, body.goal_id, user)
    goal_id = body.goal_id
    if body.parent_task_id is not None:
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
) -> list[dict]:
    return task_rows(await Progress.load(db, user.id), goal_id, granularity)


def task_rows(plan, goal_id=None, granularity=None):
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
            "status": plan.task(t)[1].value, "version": plan_receipts.version(t),
            "sessions_done": plan.sessions.get(t.id, 0),
            "needs_confirmation": t.needs_confirmation,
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
    await plan_writes.lock_account(db, user.id)
    t = await _owned(db, Task, task_id, user)
    if body.version and body.version != plan_receipts.version(t):
        raise HTTPException(409, "任务已变化，请刷新后重新编辑。")
    data = body.model_dump(exclude_unset=True, exclude={"version"})
    if any(v is None and k != "due_date" for k, v in data.items()):
        raise HTTPException(422, "除截止日期外，其他任务字段不能为空。")
    if "status" in data:
        if data["status"] == TaskStatus.done:
            t.completed_at = t.completed_at or utcnow()
            t.needs_confirmation = False
        else:
            plan = await Progress.load(db, user.id)
            if plan.task(t)[1] == TaskStatus.done and plan.children[t.id]:
                raise HTTPException(409, "请先从下级任务退回完成状态。")
            done, total = plan.task_counts.get(t.id, (0, 0))
            t.needs_confirmation = bool(done and done == total)
            t.completed_at = None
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
    from ..services import decomposition

    goal = await _owned(db, Goal, t.goal_id, user) if t.goal_id else None
    items, origin = await decomposition.propose(db, t, goal, child_gran.value, dt.date.today(),
                                                profile=body.profile_summary if body else None)
    batch = [decomposition.make_row(t, child_gran.value, row) for row in items]
    degraded = origin == "fallback"
    created = await plan_writes.save_tasks(db, t, batch)
    return {
        "created": len(created), "skipped": len(batch) - len(created),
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
    if body.request_id:
        # Serialize lookup and insert. The stable payload omits an implicit "today"
        # so retrying after midnight still resolves to the original submission.
        raw = body.model_dump_json(exclude={"request_id"}, exclude_unset=True)
        payload_key = hashlib.sha256(raw.encode()).hexdigest()
        await plan_writes.lock_account(db, user.id)
        receipt = await db.scalar(select(CaptureReceipt).where(
            CaptureReceipt.user_id == user.id, CaptureReceipt.request_id == body.request_id))
        if receipt:
            if receipt.kind != "todo" or receipt.payload_key != payload_key:
                raise HTTPException(409, "这次提交已保存过其他内容，请先核对待办列表。")
            if receipt.action_id is None:
                raise HTTPException(409, "这次提交的待办已删除，请重新创建。")
            return _action_out(await _owned(db, Action, receipt.action_id, user))
    if body.task_id is not None:
        await _owned(db, Task, body.task_id, user)
    if body.goal_id is not None:
        if body.task_id is not None:
            raise HTTPException(422, "待办可直接关联目标，或关联目标下的任务")
        goal = await _owned(db, Goal, body.goal_id, user)
        if body.next_week and goal.status != GoalStatus.active:
            raise HTTPException(409, "关联目标已暂停或结束，请刷新后核对。")
    if body.next_week:
        if not body.request_id:
            raise HTTPException(422, "请提供本次提交标识。")
        await plan_writes.check_next_week(db, user.id, body.next_week, body.date, body.minutes or 0)
    a = Action(user_id=user.id, status=ActionStatus.open, minutes=body.minutes or 0,
               series_id=uuid.uuid4().hex if body.recurrence else None,
               **body.model_dump(exclude={"minutes", "request_id", "next_week"}))
    db.add(a)
    if body.request_id:
        await db.flush()
        db.add(CaptureReceipt(user_id=user.id, kind="todo", request_id=body.request_id,
                              action_id=a.id, payload_key=payload_key))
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


def action_text_match(term):
    return func.instr(func.lower(Action.title), term.lower()) > 0


def action_search_rank(today):
    return Action.status == ActionStatus.open, func.abs(func.julianday(Action.date) - func.julianday(today))


def action_search_order(today):
    opened, distance = action_search_rank(today)
    return opened.desc(), distance, Action.id.desc()


@router.get("/actions/browse")
async def browse_actions(
    q: str = Query("", max_length=256),
    scope: Literal["all", "upcoming", "open", "today", "waiting"] = "all",
    day: dt.date | None = None,
    action_id: int | None = Query(None, gt=0),
    page: int = Query(1, ge=1, le=100000),
    limit: int = Query(30, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Pure read for search, future plans and links. Never run planning or rollover here."""
    today = dt.date.today()
    filters = [Action.user_id == user.id]
    if action_id is not None:
        filters.append(Action.id == action_id)
    if q.strip():
        filters.append(action_text_match(q.strip()))
    if day:
        filters.append(Action.check_on == day if scope == "waiting" else
                       Action.id.in_(scheduled_ids(user.id, day, day)))
    if scope == "upcoming":
        first, last = today + dt.timedelta(days=1), today + dt.timedelta(days=7)
        filters.extend([Action.id.in_(scheduled_ids(user.id, first, last)),
                        Action.status == ActionStatus.open])
    elif scope == "open":
        filters.append(Action.status.in_([ActionStatus.open, ActionStatus.debt, ActionStatus.waiting]))
    elif scope == "waiting":
        filters.append(Action.status == ActionStatus.waiting)
    elif scope == "today":
        filters.extend([Action.date == today, Action.status.in_([ActionStatus.open, ActionStatus.done])])
    total = await db.scalar(select(func.count(Action.id)).where(*filters))
    if total <= (page - 1) * limit:
        return {"today": today, "total": total, "page": page, "items": []}
    gid = func.coalesce(Task.goal_id, Action.goal_id)
    order = (Action.date, Action.id)
    if scope == "waiting":
        order = (Action.check_on.is_(None), Action.check_on, Action.id)
    elif scope == "all":
        order = action_search_order(today)
    # Page the narrow ID query before joining titles and reading the two
    # correlated work-session fields. Repeat the order only on the small page.
    page_ids = (select(Action.id).where(*filters).order_by(*order)
                .limit(limit).offset((page - 1) * limit).subquery())
    rows = await db.execute(
        select(Action, Goal.id, Goal.title, Task.title)
        .join(page_ids, page_ids.c.id == Action.id)
        .outerjoin(Task, (Action.task_id == Task.id) & (Task.user_id == user.id))
        .outerjoin(Goal, (Goal.id == gid) & (Goal.user_id == user.id))
        .where(Action.user_id == user.id).order_by(*order)
    )
    return {"today": today, "total": total, "page": page, "items": [
        {**_action_out(a).model_dump(), "linked_goal_id": goal, "goal_title": title, "task_title": task}
        for a, goal, title, task in rows
    ]}


@router.put("/actions/{action_id}", response_model=ActionOut)
async def update_action(
    action_id: int,
    body: ActionUpdateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await plan_writes.lock_account(db, user.id)
    a = await _owned(db, Action, action_id, user)
    if body.version is not None and body.version != plan_receipts.version(a):
        raise HTTPException(409, "这条待办已变化，请刷新后再修改。")
    changes = body.model_dump(exclude_unset=True, exclude={"version", "next_week"})
    if a.reserve_date and (changes.get("date", a.date) != a.date or changes.get("minutes", a.minutes) != a.minutes):
        raise HTTPException(409, "已分两天安排，请先在调整记录中撤销分段，或确认今天的部分。")
    if changes.get("date", a.date) != a.date:
        await _guard_timer(db, user.id, [a.id])
    if any(value is None for value in changes.values()):
        raise HTTPException(422, "待办标题、时长和日期不能设为空值")
    if body.next_week:
        if not body.version or a.status != ActionStatus.open:
            raise HTTPException(409, "请选择仍需继续的待办。")
        await plan_writes.check_next_week(db, user.id, body.next_week, changes.get("date", a.date),
                                          changes.get("minutes", a.minutes), exclude=a.id)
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
    await plan_writes.lock_account(db, user.id)
    action = await _owned(db, Action, action_id, user)
    if action.recorded_minutes is not None:
        raise HTTPException(409, "这条待办已有分段用时，请在明细中修改。")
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
    await _guard_timer(db, user.id, [action_id])
    a = await _owned(db, Action, action_id, user)
    await db.delete(a)
    await db.commit()
    return {"ok": True}


class BatchDeleteIn(BaseModel):
    ids: list[Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]] = Field(min_length=1)
    # Older clients submit only ids. Today also supplies the versions it displayed.
    debt_versions: dict[int, Annotated[str, Field(min_length=1, max_length=48)]] | None = None


@router.post("/actions/batch-delete")
async def batch_delete_actions(
    body: BatchDeleteIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Check the entire selection under one write lock before deleting any rows."""
    ids = set(body.ids)
    versions = body.debt_versions
    if versions is not None and versions.keys() != ids:
        raise HTTPException(422, "所选待办与版本不一致，请刷新后重新选择。")

    # _guard_timer acquires the SQLite writer. Bound the number of SQL parameters
    # per statement, not the number of items a user can select in a single operation.
    await _guard_timer(db, user.id, ids)
    for chunk in batched(ids, 500):
        rows = (await db.execute(select(Action.id, Action.status, Action.updated_at).where(
            Action.user_id == user.id, Action.id.in_(chunk)
        ))).all()
        if len(rows) != len(chunk):
            raise HTTPException(404, "部分待办已不存在，本次未删除任何待办。")
        if versions is not None and any(
            row.status != ActionStatus.debt or versions[row.id] != plan_receipts.version(row) for row in rows
        ):
            raise HTTPException(409, "所选待办已变化，本次未删除任何待办。请刷新后重新确认。")

    for chunk in batched(ids, 500):
        await db.execute(sa_delete(Action).where(Action.user_id == user.id, Action.id.in_(chunk)))
    await db.commit()
    return {"deleted": len(ids)}


async def _guard_timer(db, uid, action_ids):
    await plan_writes.lock_account(db, uid)
    timer = await timers.current(db, uid)
    if timer and timer.action_id in action_ids:
        raise HTTPException(409, "请先结束或放弃当前计时。")


class CompleteSplit(BaseModel):
    finish_all: Literal[True]
    version: str = Field(min_length=1, max_length=48)


class TimerFinish(BaseModel):
    finish_all: bool = False
    day: dt.date | None = None
    version: str = Field(min_length=32, max_length=32)
    minutes: int = Field(ge=1, le=1440, strict=True)


@router.post("/actions/{action_id}/complete", response_model=ActionOut)
async def complete_action(
    action_id: int, body: CompleteSplit | None = None, user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _finish_action(db, user, action_id, decision=body)


@router.post("/actions/{action_id}/finish-timer", response_model=ActionOut)
async def finish_timer(
    action_id: int, body: TimerFinish, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    return await _finish_action(db, user, action_id, body)


async def _finish_action(db, user, action_id, timer_finish=None, decision=None):
    await plan_writes.lock_account(db, user.id)
    a = await _owned(db, Action, action_id, user)
    if a.status not in (ActionStatus.open, ActionStatus.done):
        raise HTTPException(409, "请先重新安排这条待办。")
    timer = await timers.current(db, user.id)
    measured = a.recorded_minutes
    if decision and decision.version != plan_receipts.version(a):
        raise HTTPException(409, "待办已变化，请先刷新。")
    if a.reserve_date and not (decision or (timer_finish and timer_finish.finish_all)):
        raise HTTPException(409, "明天还有预留时间，请确认只完成今天的部分，还是全部完成。")
    if timer_finish:
        timers.check(timer, timer_finish.version)
        if timer.action_id != a.id or timer.started_ms is not None or a.status == ActionStatus.done:
            raise HTTPException(409, "请先暂停当前待办的计时，再核对用时。")
        if timer_finish.day and timer_finish.day > dt.date.today():
            raise HTTPException(422, "不能把用时记到未来。")
        db.add(WorkSession(user_id=user.id, action_id=a.id, day=timer_finish.day or dt.date.today(),
                           minutes=timer_finish.minutes, request_id=timer_finish.version))
        measured = (measured or 0) + timer_finish.minutes
        await db.delete(timer)
    elif timer and timer.action_id == a.id:
        raise HTTPException(409, "请先在计时栏核对实际用时，或放弃计时。")
    if a.status != ActionStatus.done:
        now = utcnow()
        a.status = ActionStatus.done
        a.clear_reservation(merge=True)
        a.actual_minutes = measured
        a.done_at = now
        # A legacy completed occurrence may already have an unlinked successor.
        # Never guess its identity from a title, or duplicate it on reopen.
        if a.recurrence and (a.series_id or not a.growth_earned_on):
            await _spawn_recurrence(db, a)
        a.growth_earned_on = a.growth_earned_on or now.date()
        await db.commit()
        await db.refresh(a)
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
    """The next occurrence keeps its identity after rename, date change and completion."""
    next_day = _next_recurrence_date(a.date, a.recurrence)
    if not a.series_id:
        # An old open occurrence starts its own series. Do not guess links by title.
        a.series_id = uuid.uuid4().hex
    existing = await db.scalar(select(Action.id).where(
        Action.user_id == a.user_id, Action.series_id == a.series_id,
        Action.occurrence > a.occurrence).limit(1))
    if existing:
        return None
    spawned = Action(
        user_id=a.user_id, task_id=a.task_id, goal_id=a.goal_id, title=a.title,
        series_id=a.series_id, occurrence=a.occurrence + 1, session_only=a.session_only,
        minutes=a.minutes, date=next_day, recurrence=a.recurrence, status=ActionStatus.open,
    )
    db.add(spawned)
    await db.flush()
    return spawned


@router.post("/actions/{action_id}/reopen", response_model=ActionOut)
async def reopen_action(
    action_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Undo completion without discarding time already spent."""
    await plan_writes.lock_account(db, user.id)
    a = await _owned(db, Action, action_id, user)
    if a.status not in (ActionStatus.done, ActionStatus.open):
        raise HTTPException(409, "请先重新安排这条待办。")
    if a.status == ActionStatus.open:
        return _action_out(a)
    effort.preserve_on_reopen(db, a)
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
    await _guard_timer(db, user.id, [action_id])
    a = await _owned(db, Action, action_id, user)
    if a.status != ActionStatus.debt:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Action is not in debt state")
    if op == "do":
        a.status = ActionStatus.open
        a.postpone_count = 0
        a.rollover_count = 0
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
) -> dict:
    """Only roll over existing commitments. Opening today's view never creates work."""
    today_d = dt.date.today()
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
    waiting_due = list(await db.scalars(select(Action).where(
        Action.user_id == user.id, Action.status == ActionStatus.waiting, Action.check_on <= today_d
    ).order_by(Action.check_on, Action.id)))
    visible = active_actions + list(debts) + waiting_due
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
                "linked_goal_id": a.goal_id or task_goals.get(a.task_id),
                "goal_title": titles.get(a.goal_id or task_goals.get(a.task_id)),
                "review_goal_id": review_goals.get(a.id)}

    return {
        "date": today_d.isoformat(),
        "actions": [display_action(a) for a in active_actions],
        "summary_schedule": settings.summary_schedule(),
        "timer": await timers.describe(db, user.id),
        "debts": [display_action(a) for a in debts],
        "waiting_due": [display_action(a) for a in waiting_due],
        "summary": {
            "total": len(active_actions),
            "done": len(done),
            "focus_minutes": focus,
            "actual_minutes": await effort.total(db, user.id, today_d, today_d),
        },
        "budget": budget_summary(user.daily_budget, active_actions),
        "recommendation": await recommended_load(db, user.id, today_d),
        "auto_plan": None,  # Compatibility with older clients checking for a catch-up result.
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
) -> dict:
    """Kanban by dimension: 目标 / 子目标 / 月度进度规划 / 周任务.
    Upper-layer statuses are derived from lower layers (需求)."""
    plan = await Progress.load(db, user.id)
    columns = {"backlog": [], "doing": [], "done": []}
    if dimension == "goal":
        for g in await plan.goals(db, user.id, dt.date.today(), versions=False):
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
                "id": task.id, "title": task.title, "goal_id": task.goal_id, "version": plan_receipts.version(task),
                "parent_title": parent.title if parent else None, "priority": task.priority,
                "due_date": task.due_date.isoformat() if task.due_date else None,
                "progress": round(rate, 3), "derived": derived, "derived_status": state.value if derived else None,
                "sessions_done": plan.sessions.get(task.id, 0), "needs_confirmation": task.needs_confirmation,
            })
    return {"dimension": dimension, "columns": columns}
