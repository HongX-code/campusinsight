"""用户画像：把「填了什么 + 做过什么 + 看过什么」压成一份可读的画像，并据此自适应融合权重。

为什么权重需要自适应：
    六路融合里的「内容匹配」依赖用户填写的兴趣与专业，「行为偏好」依赖待办历史，
    「浏览偏好」依赖平时点开看了什么，「同侪协同」依赖同校同学的共同行为。
    这些证据的**可得性因人而异**：
      · 刚注册、只填了年级专业的新生：行为路完全是 0，若仍按固定 0.11 计权，
        等于每次都在分母里放一个恒为 0 的项，整体分数被无谓拉低；
      · 已加入 8 条待办的老用户：行为路的信息量远高于兴趣关键词，
        此时应该让行为路说得更响；
      · 只看不办的人（浏览很多、待办为 0）：这才是多数人的真实状态，
        浏览路必须顶上去，否则系统会把他当成冷启动；
      · 兴趣全空、无行为也无浏览：内容路只能靠专业与年级，权重应摊给语义与热度。
    所以这里按「证据充足度」把权重重新分配，**保持总和为 1**，
    并把实际用的权重写进 meta，前端「算法说明」可以直接展示，
    用户看到的是"系统为什么这样排"，而不是一个黑盒。

设计取舍：
    · 只做线性重分配，不做学习式调参——没有真实点击反馈前，任何"训练"都是过拟合；
    · 调整幅度有上下限（每路最多相对基准 ±60%），避免某一路被压到 0 导致推荐同质化；
    · 全部纯函数、无 IO，便于单测与在规则引擎下运行。
"""
from __future__ import annotations

# 基准权重，与 recommender.FUSION_WEIGHTS 保持一致（这里不 import 以避免循环依赖）
BASE_WEIGHTS = {
    "content": 0.50,
    "semantic": 0.20,
    "behavior": 0.11,
    "browse": 0.11,
    "peer": 0.04,
    "popular": 0.04,
}

# 每路相对基准的调整幅度上下限。0.4~1.6 表示最多压到 40%、抬到 160%。
MIN_RATIO = 0.4
MAX_RATIO = 1.6

STAGE_LABELS = {
    "cold": "冷启动",
    "interest": "兴趣驱动",
    "browse": "浏览驱动",
    "behavior": "行为驱动",
    "balanced": "综合画像",
}


def _interests(user: dict) -> list[str]:
    raw = user.get("interests")
    if isinstance(raw, str):
        try:
            import json

            raw = json.loads(raw)
        except (ValueError, TypeError):
            raw = [t for t in raw.replace("，", ",").split(",") if t.strip()]
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(t).strip() for t in raw if str(t).strip()]


def build_persona(user: dict, signals: dict | None = None) -> dict:
    """汇总画像事实。所有字段都来自用户表与行为信号，不做推断性编造。"""
    interests = _interests(user)
    signals = signals or {}
    engaged = signals.get("engaged") or []
    co_engaged = signals.get("co_engaged") or {}
    browse = signals.get("browse") or {}
    viewed = browse.get("viewed") or []

    # 偏好类目：interest.build_signals 已把待办类目与浏览类目合成加权，取前 3 个
    cat_counts = signals.get("category_weights") or {}
    top_categories = [
        name for name, _ in sorted(cat_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    ]

    engaged_n = len(engaged)
    viewed_n = len(viewed)
    if engaged_n >= 3:
        stage = "behavior"
    elif engaged_n >= 1 and viewed_n >= 1:
        stage = "balanced"
    elif engaged_n >= 1:
        stage = "balanced"
    elif viewed_n >= 1:
        # 只看不办：浏览是唯一证据，让浏览路顶上去，别再当冷启动
        stage = "browse"
    elif interests:
        stage = "interest"
    else:
        stage = "cold"

    return {
        "stage": stage,
        "stage_label": STAGE_LABELS[stage],
        "interests": interests,
        "interest_count": len(interests),
        "engaged_count": engaged_n,
        "viewed_count": viewed_n,
        "browse_depth": browse.get("depth") or "none",
        "browse_depth_label": browse.get("depth_label") or "暂无浏览",
        "peer_users": int(signals.get("peer_users") or 0),
        "co_engaged_count": len(co_engaged),
        "top_categories": top_categories,
        "has_major": bool(str(user.get("major") or "").strip()),
        "has_grade": bool(str(user.get("grade") or "").strip()),
    }


def adapt_weights(persona: dict) -> dict:
    """按画像阶段重分配六路权重，返回新字典（总和恒为 1）。"""
    stage = (persona or {}).get("stage") or "cold"
    ratios = dict.fromkeys(BASE_WEIGHTS, 1.0)

    if stage == "behavior":
        # 待办证据充足：抬行为与协同，压内容与热度
        ratios.update({"behavior": 1.6, "peer": 1.35, "content": 0.82, "popular": 0.7})
    elif stage == "browse":
        # 只看不办：浏览路顶上来，行为路本来也没有
        ratios.update({"browse": 1.6, "semantic": 1.15, "content": 0.95, "behavior": 0.45})
    elif stage == "balanced":
        ratios.update({"behavior": 1.25, "browse": 1.2, "peer": 1.1, "content": 0.95})
    elif stage == "interest":
        # 只有兴趣：抬内容与语义，压行为与浏览（本来也没有）
        ratios.update({"content": 1.12, "semantic": 1.15, "behavior": 0.55,
                       "browse": 0.55, "peer": 0.8})
    else:  # cold
        # 冷启动：内容路缺兴趣支撑，把权重让给语义与热度，保证还能排出东西
        ratios.update({"content": 0.9, "semantic": 1.1, "behavior": 0.4,
                       "browse": 0.4, "peer": 0.75, "popular": 1.45})

    # 缺专业/年级时内容匹配的信息量也偏低，再压一档
    if not (persona or {}).get("has_major"):
        ratios["content"] = ratios.get("content", 1.0) * 0.9

    scaled = {}
    for key, base in BASE_WEIGHTS.items():
        r = max(MIN_RATIO, min(MAX_RATIO, ratios.get(key, 1.0)))
        scaled[key] = base * r

    total = sum(scaled.values()) or 1.0
    out = {k: round(v / total, 4) for k, v in scaled.items()}
    # 四舍五入会留下 ±0.0001 的余量；补到占比最大的一路，
    # 保证对外宣称的"五路权重和为 1"在数学上真的成立（下游有断言按 1e-9 校验）。
    drift = round(1.0 - sum(out.values()), 4)
    if drift:
        head = max(out, key=lambda k: out[k])
        out[head] = round(out[head] + drift, 4)
    return out


def describe(persona: dict, weights: dict) -> dict:
    """给前端「算法说明」用的画像摘要。"""
    return {
        "stage": (persona or {}).get("stage"),
        "stage_label": (persona or {}).get("stage_label"),
        "interest_count": (persona or {}).get("interest_count", 0),
        "engaged_count": (persona or {}).get("engaged_count", 0),
        "viewed_count": (persona or {}).get("viewed_count", 0),
        "browse_depth": (persona or {}).get("browse_depth") or "none",
        "browse_depth_label": (persona or {}).get("browse_depth_label") or "暂无浏览",
        "peer_users": (persona or {}).get("peer_users", 0),
        "top_categories": (persona or {}).get("top_categories") or [],
        "weights": dict(weights or {}),
        "note": "权重按你的证据充足度自动调整；证据越少，越依赖语义与全站热度",
    }
