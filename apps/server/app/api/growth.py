"""Per-account growth titles and progress."""
import datetime as dt
from datetime import date
from typing import Literal

from fastapi import Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from typing import Literal
from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..route_group import RouteGroup
from ..auth import get_current_user
from ..db import get_db
from ..services.growth import DAILY_CAP, POINTS_PER_ACTION
from ..models import (
    Action, ActionStatus, CustomAchievement, Entry, GrowthPreference, KnowledgeNote,
    Projection, Reward, RewardRedemption, User,
)

router = RouteGroup(prefix="/api/growth", tags=["growth"])

# Levels 1-5 stay within reach (a month of steady work); the later ones are
# measured in months so the top title is not reached inside the first year.
THRESHOLDS = (0, 100, 300, 700, 1500, 3000, 5000, 8000, 12000, 17000)
DEFAULT_TITLES = tuple(f"等级 {number}" for number in range(1, len(THRESHOLDS) + 1))
# Each preset carries its own name for the points currency (成长值/法力/魔力…).
PRESETS = {
    "default": ("系统默认", DEFAULT_TITLES, "成长值"),
    "xianxia": ("仙侠", ("炼气", "筑基", "金丹", "元婴", "化神", "炼虚", "合体", "大乘", "地仙", "天仙"), "法力"),
    "fantasy": ("西幻", ("魔法学徒", "初级魔法师", "中级魔法师", "高级魔法师", "大魔法师", "魔导士", "魔导师", "大魔导师", "法圣", "法神"), "魔力"),
    "wealth": ("财富", ("贫民", "千元户", "万元户", "十万元户", "百万富翁", "千万富翁", "亿万富翁", "十亿富豪", "百亿富豪", "千亿富豪"), "财富值"),
    "career": ("职场", ("实习生", "职场新人", "业务骨干", "资深骨干", "主管", "经理", "高级经理", "总监", "副总裁", "总裁"), "绩效"),
}
DEFAULT_POINTS_LABEL = "成长值"


class GrowthSelection(BaseModel):
    template: Literal["default", "xianxia", "fantasy", "wealth", "career", "custom"]
    custom_name: str = Field(default="我的模板", max_length=32)
    custom_titles: list[str] = Field(default_factory=list, max_length=len(THRESHOLDS))
    # 仅自定义模板生效：愿望清单与进度里「成长值」的叫法
    custom_points_label: str = Field(default="", max_length=16)

    @field_validator("custom_titles")
    @classmethod
    def validate_titles(cls, titles: list[str]) -> list[str]:
        cleaned = [title.strip() for title in titles]
        if any(len(title) > 24 for title in cleaned):
            raise ValueError("等级称号最多 24 个字符")
        return cleaned


def _points_label(preference) -> str:
    """「成长值」的叫法：自定义模板用自定名（空回落默认），预设固定。"""
    if preference is not None and preference.template == "custom":
        return preference.custom_points_label or DEFAULT_POINTS_LABEL
    return PRESETS.get(preference.template if preference else "default", PRESETS["default"])[2]


@router.get("")
async def get_growth(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    preference = await db.get(GrowthPreference, user.id)
    template = preference.template if preference else "default"
    custom_name = preference.custom_name if preference else "我的模板"
    custom_titles = preference.custom_titles if preference else []
    if template == "custom":
        padded = custom_titles + [""] * (len(DEFAULT_TITLES) - len(custom_titles))
        titles = [title or fallback for title, fallback in zip(padded, DEFAULT_TITLES)]
        points_label = _points_label(preference)
    else:
        titles = PRESETS.get(template, PRESETS["default"])[1]
        points_label = _points_label(preference)

    days = (await db.execute(
        select(Action.growth_earned_on, func.count()).where(
            Action.user_id == user.id, Action.status == ActionStatus.done, Action.growth_earned_on.is_not(None)
        ).group_by(Action.growth_earned_on)
    )).all()
    points_by_day = {day: min(count * POINTS_PER_ACTION, DAILY_CAP) for day, count in days}
    points = sum(points_by_day.values())
    redeemed = await db.scalar(
        select(func.coalesce(func.sum(RewardRedemption.cost), 0)).where(RewardRedemption.user_id == user.id)
    )
    level = sum(points >= threshold for threshold in THRESHOLDS)
    next_points = THRESHOLDS[level] if level < len(THRESHOLDS) else None
    today = date.today()
    return {
        "configured": preference is not None,
        "template": template,
        "custom_name": custom_name,
        "custom_titles": custom_titles,
        "presets": [
            {"id": key, "name": name, "titles": names, "points_label": label}
            for key, (name, names, label) in PRESETS.items()
        ],
        "points_label": points_label,
        "thresholds": THRESHOLDS,
        "points": points,
        # 可支配成长值 = 累计成长值 - 已兑换的奖励；称号等级仍按累计值计算
        "available": max(0, points - redeemed),
        "level": level,
        "title": titles[level - 1],
        "next_title": titles[level] if next_points is not None else None,
        "next_points": next_points,
        "today_points": points_by_day.get(today, 0),
        "streak_days": _streak(points_by_day, today),
        "points_per_action": POINTS_PER_ACTION,
        "daily_cap": DAILY_CAP,
    }


def _streak(points_by_day: dict[date, int], today: date) -> int:
    """Consecutive days with at least one scored completion, ending today or
    yesterday: the streak is still alive until today is over."""
    cursor = today if today in points_by_day else today - dt.timedelta(days=1)
    length = 0
    while cursor in points_by_day:
        length += 1
        cursor -= dt.timedelta(days=1)
    return length


@router.put("")
async def save_growth(
    selection: GrowthSelection, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    changes = {"template": selection.template}
    if selection.template == "custom":
        changes.update(
            custom_name=selection.custom_name.strip() or "我的模板",
            custom_titles=selection.custom_titles,
            custom_points_label=selection.custom_points_label.strip()[:16] or None,
        )
    else:
        # 预设模板的叫法固定，清掉可能残留的自定义叫法
        changes["custom_points_label"] = None
    stmt = insert(GrowthPreference).values(user_id=user.id, **changes)
    await db.execute(stmt.on_conflict_do_update(index_elements=[GrowthPreference.user_id], set_=changes))
    await db.commit()
    return await get_growth(user, db)


# ---------- 愿望清单：用可支配成长值兑换自定义奖励 ----------


class RewardIn(BaseModel):
    title: str = Field(min_length=1, max_length=128)
    cost: int = Field(ge=1)


@router.get("/rewards")
async def list_rewards(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    rewards = (await db.execute(
        select(Reward).where(Reward.user_id == user.id).order_by(Reward.id)
    )).scalars().all()
    stats = {rid: (count, spent, latest) for rid, count, spent, latest in (await db.execute(
        select(
            RewardRedemption.reward_id,
            func.count(RewardRedemption.id),
            func.coalesce(func.sum(RewardRedemption.cost), 0),
            func.max(RewardRedemption.created_at),
        ).where(RewardRedemption.user_id == user.id).group_by(RewardRedemption.reward_id)
    )).all()}
    growth = await get_growth(user, db)
    return {
        "available": growth["available"],
        "rewards": [
            {
                "id": reward.id, "title": reward.title, "cost": reward.cost,
                "redeemed_count": stats.get(reward.id, (0, 0, None))[0],
                "last_redeemed_at": stats[reward.id][2] if reward.id in stats else None,
            }
            for reward in rewards
        ],
    }


@router.post("/rewards")
async def create_reward(body: RewardIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    reward = Reward(user_id=user.id, title=body.title.strip(), cost=body.cost)
    db.add(reward)
    await db.commit()
    await db.refresh(reward)
    return {"id": reward.id, "title": reward.title, "cost": reward.cost, "redeemed_count": 0, "last_redeemed_at": None}


@router.delete("/rewards/{reward_id}")
async def delete_reward(reward_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    reward = (await db.execute(
        select(Reward).where(Reward.id == reward_id, Reward.user_id == user.id)
    )).scalar_one_or_none()
    if reward is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "找不到该奖励")
    redeemed = (await db.execute(
        select(func.count(RewardRedemption.id)).where(RewardRedemption.reward_id == reward.id)
    )).scalar()
    if redeemed:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "已兑换过的奖励不能删除")
    await db.delete(reward)
    await db.commit()
    return {"ok": True}


@router.post("/rewards/{reward_id}/redeem")
async def redeem_reward(reward_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    reward = (await db.execute(
        select(Reward).where(Reward.id == reward_id, Reward.user_id == user.id)
    )).scalar_one_or_none()
    if reward is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "找不到该奖励")
    growth = await get_growth(user, db)
    if growth["available"] < reward.cost:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"可支配成长值不足：需要 {reward.cost}，当前 {growth['available']}",
        )
    redemption = RewardRedemption(user_id=user.id, reward_id=reward.id, cost=reward.cost)
    db.add(redemption)
    await db.commit()
    await db.refresh(redemption)
    return await list_rewards(user, db)


# ---------- 成就徽章：由现有数据直接推导，不落库 ----------


@router.get("/achievements")
async def achievements(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    values = await _achievement_metrics(user, db)
    points_label = _points_label(await db.get(GrowthPreference, user.id))
    defs = [
        ("坚持", "streak_3", "三日连成", "连续 3 天完成待办", 3, "streak"),
        ("坚持", "streak_7", "七日之约", "连续 7 天完成待办", 7, "streak"),
        ("坚持", "streak_30", "月月不息", "连续 30 天完成待办", 30, "streak"),
        ("行动", "actions_10", "小试身手", "累计完成 10 条待办", 10, "actions_done"),
        ("行动", "actions_50", "渐入佳境", "累计完成 50 条待办", 50, "actions_done"),
        ("行动", "actions_100", "百炼成钢", "累计完成 100 条待办", 100, "actions_done"),
        ("行动", "actions_500", "千锤百炼", "累计完成 500 条待办", 500, "actions_done"),
        ("记录", "entries_30", "笔耕不辍", "累计写下 30 条记录", 30, "entries"),
        ("洞察", "notes_10", "聚沙成塔", "知识库积累 10 篇笔记", 10, "notes"),
        ("洞察", "projection_1", "初见未来", "完成第一次未来推演", 1, "projection"),
    ]
    badges = [
        {
            "key": key, "group": group, "title": title, "desc": desc,
            "achieved": values[metric] >= target, "value": values[metric], "target": target,
        }
        for group, key, title, desc, target, metric in defs
    ]
    # 自定义成就：用户自选指标与目标值，与内置徽章同格渲染，可删除
    customs = (await db.execute(
        select(CustomAchievement).where(CustomAchievement.user_id == user.id).order_by(CustomAchievement.id)
    )).scalars().all()
    for item in customs:
        metric_name = f"累计{points_label}" if item.metric == "points" else METRIC_LABELS.get(item.metric, item.metric)
        badges.append({
            "key": f"custom-{item.id}", "group": "自定义", "title": item.title,
            "desc": f"{metric_name} ≥ {item.target}",
            "achieved": values.get(item.metric, 0) >= item.target,
            "value": values.get(item.metric, 0), "target": item.target, "custom": True,
        })
    return badges


METRIC_LABELS = {
    "actions_done": "累计完成待办",
    "entries": "累计记录",
    "notes": "知识库笔记",
    "streak": "最长连续天数",
}


async def _achievement_metrics(user: User, db: AsyncSession) -> dict:
    days = (await db.execute(
        select(Action.growth_earned_on, func.count()).where(
            Action.user_id == user.id, Action.status == ActionStatus.done, Action.growth_earned_on.is_not(None)
        ).group_by(Action.growth_earned_on)
    )).all()
    max_streak = _max_streak({day: count for day, count in days})
    done_count = await db.scalar(
        select(func.count()).select_from(Action).where(Action.user_id == user.id, Action.status == ActionStatus.done)
    )
    entries_count = await db.scalar(select(func.count()).select_from(Entry).where(Entry.user_id == user.id))
    notes_count = await db.scalar(select(func.count()).select_from(KnowledgeNote).where(KnowledgeNote.user_id == user.id))
    projection_count = await db.scalar(
        select(func.count()).select_from(Projection).where(Projection.user_id == user.id)
    )
    # 累计成长值：与 get_growth 同一口径（每天完成数 ×单条点数，受每日上限约束）
    points = sum(min(count * POINTS_PER_ACTION, DAILY_CAP) for _, count in days)
    return {
        "actions_done": done_count, "entries": entries_count,
        "notes": notes_count, "streak": max_streak, "projection": projection_count,
        "points": points,
    }


class AchievementIn(BaseModel):
    title: str = Field(min_length=1, max_length=64)
    metric: Literal["actions_done", "entries", "notes", "streak", "points"]
    target: int = Field(ge=1, le=1_000_000)


@router.post("/achievements")
async def create_achievement(
    body: AchievementIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    item = CustomAchievement(
        user_id=user.id, title=body.title.strip(), metric=body.metric, target=body.target,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return {"id": item.id, "title": item.title, "metric": item.metric, "target": item.target}


@router.delete("/achievements/{achievement_id}")
async def delete_achievement(
    achievement_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    item = (await db.execute(
        select(CustomAchievement).where(
            CustomAchievement.id == achievement_id, CustomAchievement.user_id == user.id)
    )).scalar_one_or_none()
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "找不到该自定义成就")
    await db.delete(item)
    await db.commit()
    return {"ok": True}


def _max_streak(points_by_day: dict[date, int]) -> int:
    """历史上最长的连续完成天数（不受今天是否中断影响）。"""
    days = sorted(points_by_day)
    best = current = 0
    prev = None
    for day in days:
        current = current + 1 if prev is not None and (day - prev).days == 1 else 1
        best = max(best, current)
        prev = day
    return best
