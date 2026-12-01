"""浏览偏好：从「学生平常看了什么」归纳兴趣导向。

待办是强意愿，但一个学期加不了几条；浏览才是每天都在发生的行为。只靠待办做画像，
大部分人永远停在冷启动。这里把点开详情的行为沉淀成两类证据：

    看了哪一类     类目分布 → 用于「这类通知你平时看得多」
    看了多久       停留时长 → 区分「扫一眼标题」与「逐条读完」，避免误把路过当兴趣

两个维度都带时间衰减（半衰期 45 天，比待办短——兴趣迁移比办事记录快），
并且同一通知只保留一行、累加次数与时长，所以表不会随点击无限膨胀，
回看次数本身也成为「这条确实关心」的深度信号。

全部现算，不缓存；没有浏览数据时返回空结构，推荐层自动少一路信号，行为上无感。
"""
from __future__ import annotations

import datetime as dt
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import Notice, UserView

# 浏览的半衰期比待办短：上周看的东西比半年前看的更能代表当前兴趣。
VIEW_HALF_LIFE_DAYS = 45.0

# 停留时长分档：<5 秒基本是误点或扫标题，>=60 秒才算真的在读。
DWELL_TIERS = ((60, 1.0, "细读"), (20, 0.8, "阅读"), (5, 0.5, "浏览"), (0, 0.25, "快速扫过"))

# 回看次数的增益上限：看 3 次以上不再继续加分，避免一条热门通知压住全部画像。
MAX_REPEAT_GAIN = 1.6


def _decay(when: dt.datetime | None, today: dt.date) -> float:
    if not when:
        return 1.0
    day = when.date() if isinstance(when, dt.datetime) else when
    age = max(0, (today - day).days)
    return 0.5 ** (age / VIEW_HALF_LIFE_DAYS)


def _dwell_factor(seconds: int) -> tuple[float, str]:
    for floor, factor, label in DWELL_TIERS:
        if seconds >= floor:
            return factor, label
    return 0.25, "快速扫过"


def record_view(
    db: Session,
    user_id: int,
    notice_id: int,
    dwell_seconds: int = 0,
    source: str = "web",
) -> UserView:
    """记一次浏览。同一条通知重复点开只累加次数与时长，不新增行。"""
    row = db.scalar(
        select(UserView).where(UserView.user_id == user_id, UserView.notice_id == notice_id)
    )
    seconds = max(0, min(int(dwell_seconds or 0), 3600))
    if row is None:
        row = UserView(
            user_id=user_id,
            notice_id=notice_id,
            view_count=1,
            dwell_seconds=seconds,
            source=(source or "web")[:16],
        )
        db.add(row)
    else:
        row.view_count = int(row.view_count or 0) + 1
        row.dwell_seconds = int(row.dwell_seconds or 0) + seconds
        row.last_view_at = dt.datetime.now()
    db.commit()
    db.refresh(row)
    return row


def build_browse_profile(db: Session, user_id: int, today: dt.date | None = None) -> dict:
    """汇总该用户的浏览偏好。没有记录时返回空结构，不抛异常。"""
    today = today or dt.date.today()

    rows = db.execute(
        select(
            UserView.notice_id,
            UserView.view_count,
            UserView.dwell_seconds,
            UserView.last_view_at,
        ).where(UserView.user_id == user_id)
    ).all()
    if not rows:
        return {
            "viewed": [],
            "view_weights": {},
            "category_weights": {},
            "top_categories": [],
            "depth": "none",
            "depth_label": "暂无浏览",
            "avg_dwell": 0,
            "repeat_count": 0,
            "half_life_days": VIEW_HALF_LIFE_DAYS,
        }

    cats = db.execute(
        select(Notice.id, Notice.category).where(Notice.id.in_([r[0] for r in rows]))
    ).all()
    cat_by_notice: dict[int, str] = {nid: (cat or "其他") for nid, cat in cats}

    view_weights: dict[int, float] = {}
    category_weights: dict[str, float] = {}
    total_dwell = 0
    repeat_count = 0
    for notice_id, view_count, dwell_seconds, last_view_at in rows:
        count = max(1, int(view_count or 1))
        seconds = int(dwell_seconds or 0)
        total_dwell += seconds
        if count >= 2:
            repeat_count += 1
        # 平均停留：看 3 次共 90 秒，和看 1 次 90 秒不是一回事，所以用均值判断深度
        per_view = seconds / count
        dwell_factor, _ = _dwell_factor(int(per_view))
        repeat_gain = min(MAX_REPEAT_GAIN, 1.0 + 0.2 * (count - 1))
        weight = _decay(last_view_at, today) * dwell_factor * repeat_gain
        view_weights[notice_id] = round(weight, 3)
        cat = cat_by_notice.get(notice_id, "其他")
        category_weights[cat] = round(category_weights.get(cat, 0.0) + weight, 3)

    avg_dwell = int(round(total_dwell / max(1, len(rows))))
    if avg_dwell >= 60:
        depth, depth_label = "deep", "细读为主"
    elif avg_dwell >= 20:
        depth, depth_label = "normal", "正常阅读"
    else:
        depth, depth_label = "skim", "快速扫过"

    top = sorted(category_weights.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    return {
        "viewed": [r[0] for r in rows],
        "view_weights": view_weights,
        "category_weights": category_weights,
        "top_categories": [c for c, _ in top],
        "depth": depth,
        "depth_label": depth_label,
        "avg_dwell": avg_dwell,
        "repeat_count": repeat_count,
        "half_life_days": VIEW_HALF_LIFE_DAYS,
    }


def merge_category_weights(browse: dict, engaged_categories: dict) -> dict:
    """把待办类目与浏览类目合成一张表，用于画像摘要展示（浏览权重略低）。"""
    merged: Counter[str] = Counter()
    for cat, value in (engaged_categories or {}).items():
        merged[cat] += float(value)
    for cat, value in (browse.get("category_weights") or {}).items():
        merged[cat] += float(value) * 0.6
    return {cat: round(value, 3) for cat, value in merged.most_common()}


def describe_browse(browse: dict) -> dict:
    """给界面用的浏览画像摘要：只给数量与结论，不暴露具体看过哪条。"""
    return {
        "viewed": len(browse.get("viewed") or []),
        "repeat_count": int(browse.get("repeat_count") or 0),
        "top_categories": list(browse.get("top_categories") or []),
        "depth": browse.get("depth") or "none",
        "depth_label": browse.get("depth_label") or "暂无浏览",
        "avg_dwell": int(browse.get("avg_dwell") or 0),
        "half_life_days": VIEW_HALF_LIFE_DAYS,
    }
