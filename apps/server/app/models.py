"""SQLAlchemy models. Every business table starts with user_id (design P0-1)."""
import datetime as dt
import enum

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    select,
    text,
)
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship

from .db import Base


def utcnow() -> dt.datetime:
    """Local-aware timestamp. v1 treats dates in the user's local timezone
    (design: heatmap/today stats are local-date based), so created_at must
    share that timezone for date-boundary queries to line up."""
    return dt.datetime.now().astimezone()


_write_tick = dt.datetime.min


def version_timestamp(previous=None) -> dt.datetime:
    """Give versioned saves distinct local timestamps even within one OS clock tick."""
    global _write_tick
    wall = utcnow().replace(tzinfo=None)
    # The local process has one SQLite writer. Remember only the clock tick,
    # never user data or an imported future timestamp. Honor real clock resets.
    if wall <= _write_tick < wall + dt.timedelta(seconds=1):
        wall = _write_tick + dt.timedelta(microseconds=1)
    _write_tick = wall
    if previous is not None:
        return max(wall, previous.replace(tzinfo=None) + dt.timedelta(microseconds=1))
    return wall


class RestoreReceipt(Base):
    """Local crash recovery state, never part of a portable account backup."""
    __tablename__ = "restore_receipts"

    token: Mapped[str] = mapped_column(String(32), primary_key=True)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    daily_budget: Mapped[int | None] = mapped_column(Integer)
    auto_ai_review: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)  # N2
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    keys: Mapped["UserKeys | None"] = relationship(back_populates="user", uselist=False)


class BackupCheckpoint(Base):
    """Deployment state only. Never include this table in a portable backup."""
    __tablename__ = "backup_checkpoints"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[dt.date] = mapped_column(Date)
    size: Mapped[int] = mapped_column(Integer)
    modified_ns: Mapped[int | None] = mapped_column(Integer)
    digest: Mapped[str | None] = mapped_column(String(64))
    verified_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    verify_error: Mapped[str | None] = mapped_column(String(128))


class UserKeys(Base):
    """Per-user encryption credentials (design P0-4, N1)."""
    __tablename__ = "user_keys"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    wrapped_dek: Mapped[str] = mapped_column(Text)          # DEK wrapped by PIN-derived KEK
    kek_salt: Mapped[str] = mapped_column(String(64))
    pin_verify_salt: Mapped[str] = mapped_column(String(64))
    pin_verify_hash: Mapped[str] = mapped_column(String(256))
    admin_wrapped_dek: Mapped[str | None] = mapped_column(Text, nullable=True)  # recovery wrap
    admin_kek_salt: Mapped[str | None] = mapped_column(String(64), nullable=True)

    user: Mapped[User] = relationship(back_populates="keys")


class GrowthPreference(Base):
    __tablename__ = "growth_preferences"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    template: Mapped[str] = mapped_column(String(16), default="default")
    custom_name: Mapped[str] = mapped_column(String(32), default="我的模板")
    custom_titles: Mapped[list[str]] = mapped_column(JSON, default=list)
    # 自定义模板里「成长值」的叫法（如「法力」「灵石」）；空则回落到「成长值」
    custom_points_label: Mapped[str | None] = mapped_column(String(16), nullable=True)


class EntryCategory(str, enum.Enum):
    work = "work"
    routine = "routine"
    diet = "diet"
    study = "study"
    exercise = "exercise"
    social = "social"


class Entry(Base):
    """Journal entries. Private records keep plaintext columns NULL (clarify-3)."""
    __tablename__ = "entries"
    __table_args__ = (
        Index("ix_entries_user_created", "user_id", "created_at"),
        Index("ix_entries_user_primary", "user_id", "primary_category"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    goal_id: Mapped[int | None] = mapped_column(ForeignKey("goals.id", ondelete="SET NULL"))
    categories: Mapped[list] = mapped_column(JSON, default=list)          # P0-2 multi
    primary_category: Mapped[EntryCategory] = mapped_column(Enum(EntryCategory))
    title: Mapped[str | None] = mapped_column(String(256), nullable=True)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    mood: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tags: Mapped[list | None] = mapped_column(JSON, nullable=True)
    attachments: Mapped[list | None] = mapped_column(JSON, nullable=True)  # relative paths
    is_private: Mapped[bool] = mapped_column(Boolean, default=False)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    encrypted_blob: Mapped[str | None] = mapped_column(Text, nullable=True)  # AES-GCM payload
    extra_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    ai_allowed: Mapped[bool] = mapped_column(Boolean, default=True)        # per-entry AI opt-in
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=version_timestamp, onupdate=version_timestamp
    )


class PrivacySetting(Base):
    __tablename__ = "privacy_settings"
    __table_args__ = (Index("ix_privacy_user_cat", "user_id", "category", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    category: Mapped[EntryCategory] = mapped_column(Enum(EntryCategory))
    visible: Mapped[bool] = mapped_column(Boolean, default=True)
    pin_required: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_allowed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # None = default rule


class GoalStatus(str, enum.Enum):
    active = "active"
    paused = "paused"
    done = "done"
    abandoned = "abandoned"


class Goal(Base):
    __tablename__ = "goals"
    __table_args__ = (Index("ix_goals_user", "user_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(256))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dimension: Mapped[str | None] = mapped_column(String(32), nullable=True)  # health/finance/...
    tracking: Mapped[str] = mapped_column(String(16), default="plan", server_default="plan")
    target: Mapped[float | None] = mapped_column(Float)
    current_value: Mapped[float] = mapped_column(Float, default=0, server_default="0")
    unit: Mapped[str | None] = mapped_column(String(16))
    # A dated preference only influences recommendations. It never authorizes planning.
    priority_month: Mapped[dt.date | None] = mapped_column(Date)
    deadline: Mapped[dt.date | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[GoalStatus] = mapped_column(Enum(GoalStatus), default=GoalStatus.active)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=version_timestamp, onupdate=version_timestamp
    )

    tasks: Mapped[list["Task"]] = relationship(back_populates="goal")


class GoalAutoPlan(Base):
    """Local grants only. Portable account backups must never convey permission."""
    __tablename__ = "goal_auto_plans"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    goal_id: Mapped[int] = mapped_column(ForeignKey("goals.id", ondelete="CASCADE"), primary_key=True)
    starts_on: Mapped[dt.date] = mapped_column(Date)


class Granularity(str, enum.Enum):
    year = "year"
    month = "month"
    week = "week"


class TaskStatus(str, enum.Enum):
    backlog = "backlog"
    doing = "doing"
    done = "done"


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        Index("ix_tasks_user_status", "user_id", "status"),
        Index("ix_tasks_parent", "parent_task_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    goal_id: Mapped[int | None] = mapped_column(ForeignKey("goals.id"), nullable=True)
    parent_task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"), nullable=True)
    granularity: Mapped[Granularity] = mapped_column(Enum(Granularity))
    title: Mapped[str] = mapped_column(String(256))
    priority: Mapped[int] = mapped_column(Integer, default=2)  # 1 high .. 3 low
    estimate_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    due_date: Mapped[dt.date | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[TaskStatus] = mapped_column(Enum(TaskStatus), default=TaskStatus.backlog)
    # An explicit reopen overrides completion inferred from an old checklist.
    needs_confirmation: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    order: Mapped[int] = mapped_column(Integer, default=0)
    completed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=version_timestamp, onupdate=version_timestamp
    )

    goal: Mapped[Goal | None] = relationship(back_populates="tasks")
    actions: Mapped[list["Action"]] = relationship(back_populates="task")


class ActionStatus(str, enum.Enum):
    open = "open"
    done = "done"
    debt = "debt"       # postponed >= 3 times (P0-6)
    given_up = "given_up"
    waiting = "waiting"


class WorkSession(Base):
    """One confirmed period of work. A paused timer alone is not recorded effort."""
    __tablename__ = "work_sessions"
    __table_args__ = (
        Index("ix_work_session_owner_action", "user_id", "action_id", "id"),
        Index("ix_work_session_owner_day", "user_id", "day"),
        Index("ix_work_session_receipt", "user_id", "request_id", unique=True,
              sqlite_where=text("request_id IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    action_id: Mapped[int] = mapped_column(ForeignKey("actions.id", ondelete="CASCADE"))
    day: Mapped[dt.date] = mapped_column(Date)
    minutes: Mapped[int] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(String(256))
    request_id: Mapped[str | None] = mapped_column(String(32))
    payload_key: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Action(Base):
    __tablename__ = "actions"
    __table_args__ = (
        Index("ix_actions_user_date", "user_id", "date"),
        Index("ix_action_occurrence", "user_id", "series_id", "occurrence", unique=True,
              sqlite_where=text("series_id IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"), nullable=True)
    goal_id: Mapped[int | None] = mapped_column(ForeignKey("goals.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(256))
    minutes: Mapped[int] = mapped_column(Integer, default=30)
    date: Mapped[dt.date] = mapped_column(Date)
    status: Mapped[ActionStatus] = mapped_column(Enum(ActionStatus), default=ActionStatus.open)
    done_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Only fresh inserts have a known plan. Upgrades and raw snapshot restores leave legacy rows NULL.
    original_date: Mapped[dt.date | None] = mapped_column(
        Date, default=lambda ctx: ctx.get_current_parameters()["date"])
    original_minutes: Mapped[int | None] = mapped_column(
        Integer, default=lambda ctx: ctx.get_current_parameters()["minutes"])
    actual_minutes: Mapped[int | None] = mapped_column(Integer)
    # Immutable provenance for actions explicitly accepted from a weekly preview.
    week_start: Mapped[dt.date | None] = mapped_column(Date)
    week_base_minutes: Mapped[int | None] = mapped_column(Integer)
    week_suggested_minutes: Mapped[int | None] = mapped_column(Integer)
    week_suggested_date: Mapped[dt.date | None] = mapped_column(Date)
    auto_planned_on: Mapped[dt.date | None] = mapped_column(Date)
    # Scheduling provenance survives edits, undo expiry and backup restoration.
    session_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    growth_earned_on: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    postpone_count: Mapped[int] = mapped_column(Integer, default=0)
    recurrence: Mapped[str | None] = mapped_column(String(16), nullable=True)  # daily/weekly/monthly
    series_id: Mapped[str | None] = mapped_column(String(32))
    occurrence: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    check_on: Mapped[dt.date | None] = mapped_column(Date)
    wait_reason: Mapped[str | None] = mapped_column(String(256))
    # A two-day plan keeps one action id, one eventual completion and one reward.
    reserve_date: Mapped[dt.date | None] = mapped_column(Date)
    reserve_minutes: Mapped[int | None] = mapped_column(Integer)
    rollover_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Indexed subqueries keep action lists at a constant number of round trips.
    recorded_minutes = column_property(select(func.sum(WorkSession.minutes)).where(
        WorkSession.user_id == user_id, WorkSession.action_id == id
    ).correlate_except(WorkSession).scalar_subquery())
    resume_note = column_property(select(WorkSession.note).where(
        WorkSession.user_id == user_id, WorkSession.action_id == id
    ).order_by(WorkSession.id.desc()).limit(1).correlate_except(WorkSession).scalar_subquery())
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=version_timestamp, onupdate=version_timestamp
    )

    task: Mapped[Task | None] = relationship(back_populates="actions")

    def clear_reservation(self, *, merge: bool = False):
        if merge and self.reserve_minutes:
            self.minutes += self.reserve_minutes
        self.reserve_date = self.reserve_minutes = None


class PlanBatch(Base):
    """One confirmed plan. Preview tokens are stateless and never enter a backup."""
    __tablename__ = "plan_batches"
    __table_args__ = (Index("ix_plan_receipt", "user_id", "batch_key", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    batch_key: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(16))
    source_title: Mapped[str] = mapped_column(String(256))
    origin: Mapped[str] = mapped_column(String(16))
    proposed: Mapped[list] = mapped_column(JSON)
    selected: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    undo_result: Mapped[dict | None] = mapped_column(JSON)
    undone_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class PlanMember(Base):
    """Foreign keys disappear on deletion and are remapped on account restore."""
    __tablename__ = "plan_members"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("plan_batches.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"), index=True)
    action_id: Mapped[int | None] = mapped_column(ForeignKey("actions.id", ondelete="SET NULL"), index=True)
    version: Mapped[str] = mapped_column(String(64))


class CaptureReceipt(Base):
    """A browser submission can be retried without resurrecting a deleted item."""
    __tablename__ = "capture_receipts"
    __table_args__ = (Index("ix_capture_request", "user_id", "request_id", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    request_id: Mapped[str] = mapped_column(String(32))
    payload_key: Mapped[str | None] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(10))
    action_id: Mapped[int | None] = mapped_column(ForeignKey("actions.id", ondelete="SET NULL"))
    entry_id: Mapped[int | None] = mapped_column(ForeignKey("entries.id", ondelete="SET NULL"))
    note_id: Mapped[int | None] = mapped_column(ForeignKey("knowledge_notes.id", ondelete="SET NULL"))


class FocusTimer(Base):
    """One running or paused clock per account, linked to the actual action."""
    __tablename__ = "focus_timers"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    action_id: Mapped[int] = mapped_column(ForeignKey("actions.id", ondelete="CASCADE"))
    started_ms: Mapped[int | None] = mapped_column(Integer)
    elapsed_ms: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[str] = mapped_column(String(32))


class WeekFocus(Base):
    """A single weekly outcome and the user's chosen next action."""
    __tablename__ = "week_focus"
    __table_args__ = (Index("ix_week_focus_user_week", "user_id", "week_start", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    week_start: Mapped[dt.date] = mapped_column(Date)
    outcome: Mapped[str] = mapped_column(String(256))
    goal_id: Mapped[int | None] = mapped_column(ForeignKey("goals.id", ondelete="SET NULL"))
    action_id: Mapped[int | None] = mapped_column(ForeignKey("actions.id", ondelete="SET NULL"))
    focus_date: Mapped[dt.date] = mapped_column(Date)
    result: Mapped[str | None] = mapped_column(String(500))
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=version_timestamp, onupdate=version_timestamp)


class WeekStep(Base):
    """The set of actions the owner explicitly associates with this weekly outcome."""
    __tablename__ = "week_steps"
    __table_args__ = (Index("ix_week_step", "user_id", "focus_id", "action_id", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    focus_id: Mapped[int] = mapped_column(ForeignKey("week_focus.id", ondelete="CASCADE"))
    action_id: Mapped[int] = mapped_column(ForeignKey("actions.id", ondelete="CASCADE"))
    selected_on: Mapped[dt.date] = mapped_column(Date)


class GoalSnapshot(Base):
    """One observation and one review decision per goal per local day."""
    __tablename__ = "goal_snapshots"
    __table_args__ = (Index("ix_goal_day", "user_id", "goal_id", "day", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    goal_id: Mapped[int] = mapped_column(ForeignKey("goals.id", ondelete="CASCADE"))
    day: Mapped[dt.date] = mapped_column(Date)
    actual: Mapped[float] = mapped_column(Float)
    expected: Mapped[float | None] = mapped_column(Float)
    plan: Mapped[dict] = mapped_column(JSON)
    scheduled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    suggestion: Mapped[str | None] = mapped_column(String(256))
    decision_context: Mapped[dict | None] = mapped_column(JSON)
    decision: Mapped[str | None] = mapped_column(String(16))
    action_id: Mapped[int | None] = mapped_column(ForeignKey("actions.id", ondelete="SET NULL"))


class Reward(Base):
    """成长值愿望清单：完成待办攒下的成长值可以兑换自定义奖励。"""

    __tablename__ = "rewards"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(128))
    cost: Mapped[int] = mapped_column(Integer)  # 兑换所需成长值
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RewardRedemption(Base):
    """一次兑换记录：扣减的是可支配成长值，不影响称号等级。"""

    __tablename__ = "reward_redemptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    reward_id: Mapped[int] = mapped_column(ForeignKey("rewards.id"))
    cost: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CustomAchievement(Base):
    """用户自定义成就：选一个指标并设目标值，达到即点亮。"""

    __tablename__ = "custom_achievements"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(64))
    metric: Mapped[str] = mapped_column(String(32))  # actions_done/entries/notes/streak
    target: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Projection(Base):
    __tablename__ = "projections"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    input_snapshot_json: Mapped[dict] = mapped_column(JSON)   # macro/industry/health params
    snapshot_json: Mapped[dict] = mapped_column(JSON)
    report_md: Mapped[str] = mapped_column(Text)
    suggestions_json: Mapped[list | None] = mapped_column(JSON, nullable=True)  # persisted goal suggestions


class LLMCache(Base):
    __tablename__ = "llm_cache"

    id: Mapped[int] = mapped_column(primary_key=True)
    cache_key: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    response: Mapped[str] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Report(Base):
    """Editable AI-generated periodic reports: week/month/year (timeline feature)."""
    __tablename__ = "reports"
    __table_args__ = (
        Index("ix_reports_user_period", "user_id", "period_type", "period_key", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    period_type: Mapped[str] = mapped_column(String(10))   # week | month | year
    period_key: Mapped[str] = mapped_column(String(16))    # e.g. 2026-W42 / 2026-10 / 2026
    content_md: Mapped[str] = mapped_column(Text)          # user-editable markdown
    previous_content: Mapped[str | None] = mapped_column(Text)
    previous_source: Mapped[str | None] = mapped_column(String(16))
    source: Mapped[str | None] = mapped_column(String(16))
    ai_generated: Mapped[bool] = mapped_column(Boolean, default=True)  # False after manual edit
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=version_timestamp, onupdate=version_timestamp
    )


class KnowledgeDomain(Base):
    """个人知识库:领域(顶层分组)."""
    __tablename__ = "knowledge_domains"
    __table_args__ = (Index("ix_kdomain_user", "user_id", "name", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=version_timestamp)


class KnowledgeFolder(Base):
    """个人知识库:文件夹,属于某个领域."""
    __tablename__ = "knowledge_folders"
    __table_args__ = (Index("ix_kfolder_user_domain", "user_id", "domain_id", "name", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    domain_id: Mapped[int] = mapped_column(ForeignKey("knowledge_domains.id"))
    name: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=version_timestamp)


class KnowledgeNote(Base):
    """个人知识库:Markdown 笔记,属于某个文件夹."""
    __tablename__ = "knowledge_notes"
    __table_args__ = (Index("ix_knote_user_folder", "user_id", "folder_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    goal_id: Mapped[int | None] = mapped_column(ForeignKey("goals.id", ondelete="SET NULL"))
    folder_id: Mapped[int] = mapped_column(ForeignKey("knowledge_folders.id"))
    title: Mapped[str] = mapped_column(String(256))
    content_md: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=version_timestamp, onupdate=version_timestamp
    )


class AutoPlanLog(Base):
    """One scheduled pass per account and day, including an explicit manual override."""
    __tablename__ = "auto_plan_logs"
    __table_args__ = (
        Index("ix_autoplan_user_date", "user_id", "plan_date", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    plan_date: Mapped[dt.date] = mapped_column(Date)
    created_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DailySummary(Base):
    """Persisted daily summaries (editable); 01:00 job generates for previous day."""
    __tablename__ = "daily_summaries"
    __table_args__ = (
        Index("ix_summary_user_date", "user_id", "summary_date", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    summary_date: Mapped[dt.date] = mapped_column(Date)
    content_md: Mapped[str] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(String(16))
    ai_generated: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=version_timestamp, onupdate=version_timestamp
    )


class ApiToken(Base):
    """用户在设置页生成的 MCP/API 集成令牌：只存哈希，明文仅在创建时展示一次。"""

    __tablename__ = "api_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(64))          # 用户命名的用途，如「Claude Desktop」
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)  # sha256(token)
    token_prefix: Mapped[str] = mapped_column(String(16))  # 列表展示用的开头几位
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class McpAuditLog(Base):
    """MCP 工具调用审计：谁、何时、调了什么、结果如何；未授权尝试也记录。"""

    __tablename__ = "mcp_audit_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    tool: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))  # ok / denied（未授权）/ error
    args_summary: Mapped[str] = mapped_column(String(512))
    client_ip: Mapped[str] = mapped_column(String(64))
    # 调用出示的凭证：集成令牌的名称或「登录令牌」；未授权时记失败类别。
    # 存名称而不是外键——令牌记录被删除后，审计仍然读得懂
    credential: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
