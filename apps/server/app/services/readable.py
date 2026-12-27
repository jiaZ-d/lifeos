"""Readable, goal-scoped Markdown and CSV. Never export a database, credentials or files."""
import csv
import datetime as dt
import io
import re
import tempfile
import zipfile
from pathlib import PurePosixPath
from urllib.parse import unquote

from fastapi import HTTPException
from sqlalchemy import func, select, text

from ..config import settings
from ..models import Action, Entry, Goal, GoalSnapshot, KnowledgeNote, Task, WeekFocus, WorkSession

# LifeOS integration tokens, login tokens and common credential parameters in pasted links.
_SECRET = re.compile(
    r"lfp_[A-Za-z0-9_-]+|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
    r"|Bearer\s+[A-Za-z0-9._~-]+|sk-[A-Za-z0-9_-]{16,}"
    r"""|(?:api[_-]?key|access_token|lifeos_token|token)["']?\s*[=:]\s*["']?[^&\s)>"',}]+""",
    re.IGNORECASE,
)
_IMAGE = re.compile(r"/api/knowledge/images/(\d+)/([^\s?#)>]+)(?:\?[^\s)>]*)?")
LIMIT = 128 * 1024 * 1024


def clean(value):
    return _SECRET.sub("[凭据已隐藏]", str(value or "")).replace("\x00", "")


def cell(value):
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return value
    s = clean(value)
    # Keep user-controlled labels as text when opened in a spreadsheet.
    return "'" + s if s.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")) else s


def _size(total):
    if total > LIMIT:
        raise HTTPException(413, "本目标的文字资料超过 128 MiB，请改用完整备份。")


async def package(db, uid, gid):
    # The savepoint starts a consistent read snapshot, without acquiring the SQLite writer.
    await db.execute(text("SAVEPOINT readable_export"))
    goal = await db.scalar(select(Goal).where(Goal.id == gid, Goal.user_id == uid))
    if not goal:
        raise HTTPException(404, "目标不存在")
    result = tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024, dir=settings.files_dir.parent)
    total = 0
    attachments = []

    try:
        with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=4) as archive:
            def markdown(name, content):
                nonlocal total
                raw = clean(content).encode("utf-8")
                total += len(raw)
                _size(total)
                archive.writestr(name, raw)

            async def table(name, header, stmt, project):
                nonlocal total
                with archive.open(name, "w") as out:
                    buf = io.StringIO(newline="")
                    writer = csv.writer(buf)
                    out.write(b"\xef\xbb\xbf")

                    def line(values):
                        nonlocal total
                        writer.writerow([cell(value) for value in values])
                        raw = buf.getvalue().encode("utf-8")
                        total += len(raw)
                        _size(total)
                        out.write(raw)
                        buf.seek(0)
                        buf.truncate(0)

                    line(header)
                    if stmt is None:
                        for row in attachments:
                            line(row)
                    else:
                        async for row in await db.stream_scalars(stmt.execution_options(yield_per=100)):
                            line(project(row))

            deadline = goal.deadline.date().isoformat() if goal.deadline else "未设期限"
            tracking = {"numeric": "数值", "habit": "每周习惯", "plan": "任务完成度"}.get(goal.tracking, goal.tracking)
            target = f"{goal.target:g} {goal.unit or ('天' if goal.tracking == 'habit' else '')}" if goal.target else "按任务计算"
            current = f"\n- 当前累计值 {goal.current_value:g} {goal.unit or ''}" if goal.tracking == "numeric" else ""
            markdown("目标.md", f"""# {goal.title}

{goal.description or ''}

- 导出日期 {dt.date.today()}
- 跟踪方式 {tracking}
- 目标值 {target}{current}
- 截止日 {deadline}
- 状态 {goal.status.value}

## 如何阅读

任务.csv 保留任务层级。待办.csv 区分首次预计、当前预计、预留时间和完成后的实际用时，空白表示没有记录。
分段用时.csv 按投入日期列出各段分钟，含尚未完成的待办。完成后的实际分钟已包含各段，请勿重复相加。
手工记录的总用时可能没有分段明细。续做提示和等待原因不包含在明文包中。
进度.csv 按当时的快照列出实际和预计进度。本周成果.csv 仅包含明确关联到此目标的每周成果。
普通记录和笔记分别存入对应目录。附件索引.csv 只列出附件名和来源，不含二进制文件。

这是可阅读的明文资料包。需要完整迁移或恢复时，请使用设置中的本地备份。
""")
            await table("任务.csv", ["任务编号", "父任务编号", "层级", "标题", "状态", "优先级", "预计小时", "日期"],
                        select(Task).where(Task.user_id == uid, Task.goal_id == gid).order_by(Task.id),
                        lambda t: [t.id, t.parent_task_id, t.granularity.value, t.title, t.status.value,
                                   t.priority, t.estimate_hours, t.due_date.date() if t.due_date else None])
            actions = select(Action).outerjoin(Task, (Task.id == Action.task_id) & (Task.user_id == uid)).where(
                Action.user_id == uid, func.coalesce(Task.goal_id, Action.goal_id) == gid)
            await table("待办.csv", ["待办编号", "任务编号", "标题", "状态", "原计划日", "安排日", "完成时间",
                                  "首次预计分钟", "当前预计分钟", "实际分钟", "顺延次数", "已记分段分钟",
                                  "预留日期", "预留分钟", "下次查看日"],
                        actions.order_by(Action.date, Action.id),
                        lambda a: [a.id, a.task_id, a.title, a.status.value, a.original_date, a.date, a.done_at,
                                   a.original_minutes, a.minutes, a.actual_minutes, a.postpone_count,
                                   a.recorded_minutes, a.reserve_date, a.reserve_minutes, a.check_on])
            await table("分段用时.csv", ["待办编号", "投入日期", "本段分钟"],
                        select(WorkSession).where(WorkSession.user_id == uid,
                            WorkSession.action_id.in_(actions.with_only_columns(Action.id)))
                        .order_by(WorkSession.day, WorkSession.id), lambda s: [s.action_id, s.day, s.minutes])
            await table("进度.csv", ["日期", "实际进度百分比", "预计进度百分比", "当时目标值", "单位", "当时截止日", "复盘决定"],
                        select(GoalSnapshot).where(GoalSnapshot.user_id == uid, GoalSnapshot.goal_id == gid)
                        .order_by(GoalSnapshot.day), lambda r: [r.day, r.actual, r.expected, r.plan.get("target"),
                                                              r.plan.get("unit"), r.plan.get("deadline"), r.decision])
            await table("本周成果.csv", ["周一日期", "期望交付", "实际成果说明", "确认时间"],
                        select(WeekFocus).where(WeekFocus.user_id == uid, WeekFocus.goal_id == gid)
                        .order_by(WeekFocus.week_start), lambda w: [w.week_start, w.outcome, w.result, w.finished_at])
            query = select(Entry).where(Entry.user_id == uid, Entry.goal_id == gid, Entry.is_private.is_(False),
                                        Entry.encrypted_blob.is_(None)).order_by(Entry.id)
            async for e in await db.stream_scalars(query.execution_options(yield_per=50)):
                name = f"记录/{e.created_at.date()}-{e.id}.md"
                markdown(name, f"# {e.title or '记录'}\n\n{e.created_at:%Y-%m-%d %H:%M} · "
                               f"{' / '.join(e.categories or [])}\n\n{e.content or ''}\n")
                for rel in e.attachments or []:
                    parts = str(rel).split("/")
                    if len(parts) == 3 and parts[:2] == [str(uid), str(e.id)]:
                        attachments.append([name, "记录附件", PurePosixPath(parts[2].replace("\\", "/")).name])
            query = select(KnowledgeNote).where(KnowledgeNote.user_id == uid, KnowledgeNote.goal_id == gid)
            async for note in await db.stream_scalars(query.order_by(KnowledgeNote.id).execution_options(yield_per=20)):
                name = f"笔记/{note.id}.md"

                def replace_image(match):
                    if match[1] != str(uid):
                        return "图片不可用"
                    filename = PurePosixPath(unquote(match[2]).replace("\\", "/")).name
                    attachments.append([name, "笔记图片", filename])
                    return "图片见附件索引"

                markdown(name, f"# {note.title}\n\n{_IMAGE.sub(replace_image, note.content_md)}\n")
            await table("附件索引.csv", ["来源文件", "类型", "文件名"], None, None)
        await db.execute(text("RELEASE readable_export"))
        result.seek(0)
        return result
    except BaseException:
        result.close()
        raise
