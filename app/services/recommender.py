"""精准推荐：内容匹配 + 语义画像 + 待办行为 + 浏览偏好 + 协同热度 + 探索重排。

为什么要在 matcher 之外再包一层：
    match_one 回答的是"这条通知与我合不合"，逐条独立判断，不关心整体列表长什么样。
    但真正的推荐位关心的是整屏效果——48 条都"符合"等于没推荐。
    所以这里补四件事：

      1) 召回（recall）：先按可办理性、截止状态、重复副本做粗筛，把明显无关的挡在门外；
      2) 多路信号（signal）：内容七因子 fit / TF-IDF 语义相似度 / 待办行为 /
         浏览偏好 / 同学协同 / 全站热度；
      3) 融合排序（fusion）：把六路信号按内容为主的权重合成一个可解释的最终得分；
      4) 探索与重排（explore + MMR）：给冷门主题一点曝光（UCB 思路），再按同分类上限收敛。

为什么把浏览单独算一路：
    「加入待办」是强意愿，但一学期加不了几条，只看待办的话大部分人永远冷启动。
    点开详情、停留多久、回看几次，才是每天都在产生的兴趣证据。浏览与待办分开计权，
    因为二者含义不同：看过却没加待办，说明感兴趣但还在犹豫，正是值得再推一次的候选。

为什么不是纯协同过滤：
    校内通知场景只有几十个用户，协同信号稀疏且容易把新生推进"什么都推不出来"。
    所以协同只占 0.04 的权重，且缺失时自动归零——内容与语义两路始终可用。

为什么还要探索：
    只按相关性排序会形成信息茧房：关注竞赛的同学永远看不到奖助学金。
    这里对「尚未出现且不在你兴趣列表里」的主题给一点探索加成，量级远小于
    fit 之间的正常差距，只用于把"边界上也还合适"的条目提到首屏末位。

冷启动策略：用户没填兴趣、也没有待办与浏览数据时，行为与协同两路归零，
排序由"适用对象 + 专业限制 + 时效 + 全站热度"驱动——这正是新生打开系统时唯一可靠的信号。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import re

from app.services.matcher import (
    CATEGORY_AFFINITY,
    FACTOR_LABELS,
    INTEREST_MAP,
    SCORE_MAX,
    SCORE_MIN,
    build_reasons,
    score_factors,
)
from app.services.textutil import safe_iso_date
from app.services.vectorizer import TfidfIndex

# 首屏推荐的默认条数。与首页"为你推荐"卡片的展示位一致。
DEFAULT_LIMIT = 6
# 同一分类在首屏最多连续占几席，避免"整屏都是竞赛"。
MAX_PER_CATEGORY = 2
# 不同分类之间的相关性折扣：MMR 的 λ，越大越看重相关性，越小越看重多样性。
DIVERSITY_LAMBDA = 0.72
# 推荐指数的「满配参照值」：五路信号都很合拍时融合分大约落在 0.65~0.75，
# 除以这个参照再映射到 5~98，卡片上的主数值才既不会「内容 95 却只给 49 分」，
# 也不会在 0.55 这种偏低参照下被大批截到 98、失去区分度。
FUSION_REFERENCE = 0.75

# 六路信号的融合权重（和为 1）。内容七因子占一半，保证"合不合"仍是主因；
# 语义补兴趣词表覆盖不到的近义表达；行为与浏览体现"你实际做了什么、平时看了什么"；
# 协同与热度做兜底，冷启动时把权重让给语义与热度。
FUSION_WEIGHTS = {
    "content": 0.50,
    "semantic": 0.20,
    "behavior": 0.11,
    "browse": 0.11,
    "peer": 0.04,
    "popular": 0.04,
}

FUSION_LABELS = {
    "content": "内容匹配",
    "semantic": "语义相近",
    "behavior": "历史偏好",
    "browse": "浏览偏好",
    "peer": "同学也在看",
    "popular": "全站关注度",
}

# 余弦相似度的「满分」参照值。中文双字向量在短文本上很难超过 0.3，
# 直接用原始余弦作权重等于这一路信号形同虚设，所以做一次线性缩放。
SEMANTIC_FULL = 0.30

# 探索加成上限：只够把"边界合适"的条目往上提一两位，绝不能压过真正的强相关。
EXPLORE_BONUS = 0.035
# 探索的目标：首屏里希望出现的不同分类数，达到后不再给加成。
EXPLORE_TARGET_CATEGORIES = 4

# ---- 时效前置 ----
# 为什么要在融合分之外再插一级排序：
#   融合分里内容占 0.50，时效只在 matcher 的 fit 里以 0.12 的权重间接生效。
#   实测（2026-11-01 起 40 天 × 5 个画像 = 200 组）里，「适格且 7 天内截止」
#   的通知只有 77.7% 能进前三条，会计/电信画像下「今天截止」会掉到第 6、第 9 位。
#   可一旦误了报名就没有第二次机会，所以这不是分数问题而是业务优先级问题：
#   截止日就是排序的第一顺位。调高 urgency 权重做不到这件事（0.12 抬到 0.3
#   也只挪一两位，还污染了内容分的可解释性），因此显式前置。
# 前置只占用前 URGENT_SLOTS 个位置，且不参与分类上限：能让学生错过的活的，
#   不该为了"每个主题都露一面"而让位。超过槽位数的仍按融合分排队。
URGENT_DAYS = 7
URGENT_SLOTS = 3

ALGORITHM_VERSION = "fusion-v3"


def _user_interests(user: dict) -> set[str]:
    raw = user.get("interests") or []
    if isinstance(raw, str):
        raw = [x for x in raw.replace("，", ",").split(",") if x]
    out = set()
    for item in raw:
        text = str(item).strip()
        if text:
            out.add(INTEREST_MAP.get(text, text))
    return out


def _interest_terms(user: dict) -> str:
    """把用户的兴趣原文拼成一段文本，投到语义空间里。

    只用类目名（"学科竞赛"）会丢掉"数学建模""大创"这类具体指向，
    所以保留原始词，同时补上映射后的类目词。
    """
    raw = user.get("interests") or []
    if isinstance(raw, str):
        raw = [x for x in raw.replace("，", ",").split(",") if x]
    parts = [str(x).strip() for x in raw if str(x).strip()]
    parts.extend(sorted(_user_interests(user)))
    major = str(user.get("major") or "").strip()
    if major:
        parts.append(major)
    return " ".join(parts)


def _doc_text(row: dict, analysis: dict) -> str:
    """语义索引用的文档文本：标题权重最高，其次是抽取出的结构化字段与正文前段。"""
    pieces = [str(row.get("title") or ""), str(analysis.get("category") or "")]
    for key in ("target", "conditions", "materials", "major_requirement", "grade_requirement"):
        value = analysis.get(key)
        if isinstance(value, (list, tuple)):
            pieces.append(" ".join(str(x) for x in value))
        elif value:
            pieces.append(str(value))
    body = str(analysis.get("summary") or row.get("content") or "")
    if body:
        pieces.append(body[:400])
    return " ".join(p for p in pieces if p)


def _norm_scores(mapping: dict[int, float]) -> dict[int, float]:
    """把计数类信号压到 0~1。用 log 平滑而不是线性归一。

    线性归一的问题：全站只有 1 个人加入过待办时，那条会拿到 1.0（满分热度），
    与"50 人都关注"在排序上毫无区别。log 平滑让"1 人→0.5 左右、多人→接近 1"，
    更接近"热度"的真实语义，也避免个别数据把首屏带偏。
    """
    if not mapping:
        return {}
    import math

    top = max(mapping.values())
    if top <= 0:
        return {}
    scale = math.log1p(top)
    return {k: round(min(1.0, math.log1p(max(0.0, v)) / scale), 4) for k, v in mapping.items()}


def _recall_reason(scored: dict, user: dict, analysis: dict,
                   signals: dict | None = None, extra: dict | None = None,
                   today: dt.date | None = None) -> str:
    """给推荐位一句"为什么推给你"的短句，优先说兴趣与时效，其次说行为与协同。

    措辞必须与信号的真实来源一致：没有待办历史的人，语义质心是从他填写的
    兴趣词算出来的，这时说"与你处理过的通知相近"是错的，用户会以为系统
    拿别人的数据在推。
    """
    signals = signals or {}
    extra = extra or {}
    today = today or dt.date.today()
    interests = _user_interests(user)
    category = scored["category"]
    engaged_count = len(signals.get("engaged") or [])
    browse_count = len(signals.get("browse_weights") or {})
    browse_cats = set((signals.get("browse") or {}).get("category_weights") or {})

    if extra.get("peer", 0) >= 0.6:
        head = f"关注「{category}」的同学也加入了待办"
    elif category in interests:
        head = f"你关注「{category}」"
    elif CATEGORY_AFFINITY.get(category, set()) & interests:
        head = f"与你关注的「{'、'.join(sorted(CATEGORY_AFFINITY.get(category, set()) & interests))}」相关"
    elif extra.get("browse", 0) >= 0.5 and category in browse_cats:
        head = f"你最近点开过「{category}」类的通知，这条同属一类"
    elif extra.get("semantic", 0) >= 0.35:
        if engaged_count:
            head = "与你处理过的通知主题相近"
        elif browse_count:
            head = "与你最近看过的通知主题相近"
        else:
            head = "与你填写的兴趣方向相近"
    else:
        head = f"属于「{category}」"

    day = safe_iso_date(analysis.get("deadline"))
    if day is not None:
        left = (day - today).days
        if left == 0:
            return f"{head}，今天截止"
        if 1 <= left <= 3:
            return f"{head}，且 {left} 天内截止"
        if 3 < left <= 14:
            return f"{head}，{day.isoformat()} 截止"
    if extra.get("explore", 0) > 0:
        return f"{head}，同时为你补充一个新方向"
    return f"{head}，条件与你的年级专业相符"


def _title_key(title: str) -> str:
    """标题归一化：去掉标点、空白与「关于/的通知」这类外壳，用于判定同一件事的重复副本。

    教务处与学院往往把同一份通知各发一次，标题只差一两个字。推荐位只有 6 个位置，
    让两份副本占掉两格，等于少推一条真正不同的通知。
    """
    text = str(title or "")
    text = re.sub(r"[\s\u3000]+", "", text)
    text = re.sub(r"[（(【\[].*?[）)】\]]", "", text)
    text = re.sub(r"[，,。.、：:；;！!？?\-—_/\\|·…\"'“”‘’《》<>]", "", text)
    text = re.sub(r"^关于", "", text)
    text = re.sub(r"(的)?(通知|公告|启事|公示|说明)$", "", text)
    return text


def _seed(user: dict, today: dt.date) -> int:
    """探索用的确定性种子：同一用户同一天得到同一份推荐，便于复现与截图。"""
    raw = f"{user.get('id', 0)}|{today.isoformat()}|{ALGORITHM_VERSION}"
    return int(hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8], 16)


def recommend(user: dict, notices: list[dict], limit: int = DEFAULT_LIMIT,
              include_expired: bool = False, today: dt.date | None = None,
              signals: dict | None = None, weights: dict[str, float] | None = None) -> dict:
    """对一批（notice, analysis）组合做推荐。

    notices 每项形如 {"id", "category", "publish_time", "created_at", "analysis"}。
    signals 可选，来自 interest.build_signals：{"engaged", "engaged_weights",
    "co_engaged", "popular"}。缺失时行为/协同两路自动归零，不影响可用性。
    weights 可选，来自 persona.adapt_weights：按证据充足度自适应的五路权重。
    传 None 时用模块默认 FUSION_WEIGHTS（对所有人都一样的那套）。

    返回 {"items": [...], "meta": {...}}，items 每项含 score/fit/fusion/why/factors/reasons。
    """
    today = today or dt.date.today()
    limit = max(1, min(20, int(limit or DEFAULT_LIMIT)))
    signals = signals or {}
    # 五路权重：允许上层按用户证据量级替换；缺省时保持全局默认，行为可预测。
    w = dict(FUSION_WEIGHTS)
    if weights:
        picked = {k: float(v) for k, v in weights.items() if k in FUSION_WEIGHTS}
        if picked and all(v >= 0 for v in picked.values()):
            total = sum(picked.values())
            if total > 0:
                w = {k: round(v / total, 4) for k, v in picked.items()}
    engaged = set(signals.get("engaged") or [])
    co_engaged = _norm_scores({int(k): float(v) for k, v in (signals.get("co_engaged") or {}).items()})
    popular = _norm_scores({int(k): float(v) for k, v in (signals.get("popular") or {}).items()})
    # 浏览偏好：平时点开看过什么、看了多久。用对数平滑把权重压到 0~1，
    # 避免"某条看了 10 次"直接拿满分、把其它主题全挤掉。
    browse_weights = _norm_scores({
        int(k): float(v) for k, v in (signals.get("browse_weights") or {}).items()
    })

    recalled: list[dict] = []
    skipped = {"no_analysis": 0, "not_actionable": 0, "engaged": 0, "expired": 0,
               "vetoed": 0, "duplicate": 0}
    seen_titles: set[str] = set()

    for row in notices:
        analysis = row.get("analysis")
        if not analysis:
            skipped["no_analysis"] += 1
            continue
        # 新闻资讯没有可办理事项，进推荐位只会浪费一个位置
        if not analysis.get("actionable", True):
            skipped["not_actionable"] += 1
            continue
        # 已经加进待办的通知不再占推荐位：用户早就知道它了，再推一次只是把
        # 真正的新通知挤掉。待办页里有它自己的入口，不需要在这里重复出现。
        if int(row["id"]) in engaged:
            skipped["engaged"] += 1
            continue

        scored = score_factors(user, row, analysis, today=today)
        if scored["expired"] and not include_expired:
            skipped["expired"] += 1
            continue
        if scored["conflict"]:
            # 硬冲突（学历/专业不符）不占推荐位，但仍在匹配页完整可见
            skipped["vetoed"] += 1
            continue

        # 同一份通知的两个来源副本只保留一条（notices 已按发布时间倒序，
        # 先到的那条就是较新的），否则首屏 6 格里会有一格被白白浪费。
        key = _title_key(row.get("title") or "")
        if key and key in seen_titles:
            skipped["duplicate"] += 1
            continue
        if key:
            seen_titles.add(key)

        recalled.append({
            "notice": row,
            "analysis": analysis,
            "scored": scored,
            "category": scored["category"],
        })

    # ---- 语义画像：用"你加过待办 + 你点开看过 + 你填的兴趣词"构建兴趣质心 ----
    docs = {str(c["notice"]["id"]): _doc_text(c["notice"], c["analysis"]) for c in recalled}
    index = TfidfIndex(docs) if docs else None
    centroid: dict[str, float] = {}
    if index is not None:
        engaged_keys = [str(i) for i in engaged if str(i) in docs]
        # 看过的通知也算证据：待办稀少时，浏览记录是让语义画像不至于空转的主要来源。
        # 只取还留在候选集里的浏览记录（已截止/新闻稿的 key 不在 docs 里，自动跳过）。
        browse_keys = [str(i) for i in browse_weights if str(i) in docs]
        centroid_parts: list[dict[str, float]] = []
        if engaged_keys:
            centroid_parts.append(index.centroid(engaged_keys, signals.get("engaged_weights")))
        if browse_keys:
            centroid_parts.append(index.centroid(browse_keys, browse_weights))
        interest_vec = index.vector_from_text(_interest_terms(user))
        # 待办比浏览更能说明"要办"，但浏览的覆盖面更广：行为 0.6 / 浏览 0.4 混合
        if centroid_parts:
            merged: dict[str, float] = {}
            if engaged_keys and browse_keys and len(centroid_parts) >= 2:
                weights_pair = (0.6, 0.4)
            elif engaged_keys:
                weights_pair = (1.0,)
            else:
                weights_pair = (1.0,)
            for part, share in zip(centroid_parts, weights_pair):
                for tok, val in part.items():
                    merged[tok] = merged.get(tok, 0.0) + share * val
            centroid = merged
        if centroid and interest_vec:
            centroid = {
                tok: 0.75 * centroid.get(tok, 0.0) + 0.25 * val
                for tok, val in interest_vec.items()
            }
            centroid = {tok: val for tok, val in centroid.items() if abs(val) > 1e-6}
            _n = sum(v * v for v in centroid.values()) ** 0.5
            if _n > 0:
                centroid = {tok: v / _n for tok, v in centroid.items()}
        elif interest_vec:
            centroid = interest_vec

    engaged_weights = {int(k): float(v) for k, v in (signals.get("engaged_weights") or {}).items()}
    for cand in recalled:
        key = str(cand["notice"]["id"])
        nid = int(cand["notice"]["id"])
        # 原始余弦在中文短文本上普遍落在 0.05~0.3，除以参照值放大到 0~1 才有区分度
        cosine = index.sim_to(centroid, key) if (index and centroid) else 0.0
        semantic = round(min(1.0, cosine / SEMANTIC_FULL), 4) if cosine > 0 else 0.0
        behavior = round(min(1.0, engaged_weights.get(nid, 0.0)), 4)
        # 浏览路：这条通知你看过多久、看过几次。它与"加入待办"是两回事——
        # 看过 30 秒却没加待办，说明感兴趣但还在犹豫，正是值得再推一次的候选。
        browse = round(min(1.0, browse_weights.get(nid, 0.0)), 4)
        peer = co_engaged.get(nid, 0.0)
        pop = popular.get(nid, 0.0)
        content = cand["scored"]["fit"]
        fusion = (
            w["content"] * content
            + w["semantic"] * semantic
            + w["behavior"] * behavior
            + w["browse"] * browse
            + w["peer"] * peer
            + w["popular"] * pop
        )
        # 哪一路"最能说明问题"：content 是必有的底分，只在其它信号都不突出时才当理由。
        # 因此先看行为/浏览/协同/热度/语义里有没有明显高于一半的，没有才回落到内容匹配。
        extras = {"semantic": semantic, "behavior": behavior, "browse": browse,
                  "peer": peer, "popular": pop}
        marked = {k: v for k, v in extras.items() if v >= 0.5}
        top_signal = max(marked, key=lambda k: marked[k]) if marked else "content"
        cand.update({
            "signals": {
                "content": round(content, 4),
                "semantic": semantic,
                "cosine": round(cosine, 4),
                "behavior": behavior,
                "browse": browse,
                "peer": peer,
                "popular": pop,
            },
            "fusion": round(fusion, 4),
            "top_signal": top_signal,
        })

    recalled.sort(key=lambda x: (-x["fusion"], x["notice"]["id"]))

    # ---- 探索加成（UCB 思路）：给"尚未出现的冷门主题"一点曝光机会 ----
    # 加成量级（≤0.035）刻意远小于常见 fusion 差距，只影响近似同分的边界条目。
    interests = _user_interests(user)
    seed = _seed(user, today)
    explored: list[int] = []
    if recalled:
        categories = sorted({c["category"] for c in recalled})
        # 用种子打散候选顺序，避免永远只有同一个冷门主题拿到曝光
        shuffled = sorted(categories, key=lambda c: (hashlib.md5(f"{seed}|{c}".encode()).hexdigest(), c))
        rare = [c for c in shuffled if c not in interests][:max(0, EXPLORE_TARGET_CATEGORIES)]
        for cand in recalled:
            if cand["category"] in rare:
                # 越靠后的冷门主题拿到越少加成，形成"先补缺口、再补边角"的顺序
                boost = EXPLORE_BONUS * (1.0 - rare.index(cand["category"]) / max(1, len(rare)))
                cand["explore"] = round(boost, 4)
                explored.append(cand["notice"]["id"])
                cand["value"] = round(cand["fusion"] + boost, 4)
                continue
            cand["explore"] = 0.0
            cand["value"] = cand["fusion"]
    # ---- 时效前置：临期必办的通知抢在最前面，不参与分类上限 ----
    # 位置由这里决定，展示分也要跟着抬——否则会出现「65 分排在 92 分上面」，
    # 与「推荐指数与排序同源」的承诺自相矛盾，用户没法核对。
    # 抬到本轮最高档而不是各自加固定分：同一档并列时列表读起来仍然是
    # 「这几条都最急，具体看截止日」，而不是几条编造出来的精确分数。
    urgent: list[dict] = []
    for cand in recalled:
        analysis = cand["analysis"]
        day = safe_iso_date(analysis.get("deadline"))
        # scored["expired"] 已经保证已截止的不在这里；只需要判剩余天数上限。
        cand["days_left"] = None if day is None else (day - today).days
        cand["deadline_urgent"] = (
            cand["days_left"] is not None and 0 <= cand["days_left"] <= URGENT_DAYS
        )
    _urgent_pool = [c for c in recalled if c["deadline_urgent"]]
    if _urgent_pool:
        # 同日截止的按融合分排，保证同一档次序仍是「更相关的靠前」
        _urgent_pool.sort(key=lambda c: (c["days_left"], -c["fusion"], c["notice"]["id"]))
        urgent = _urgent_pool[:URGENT_SLOTS]
        _band = max((c.get("value", c["fusion"]) for c in recalled), default=0.0)
        for rank, cand in enumerate(urgent):
            cand["urgent_rank"] = rank + 1
            cand["value"] = round(max(cand.get("value", cand["fusion"]), _band), 4)

    # ---- MMR 重排：相关性优先，同分类到上限后重罚，把剩余位置让给别的主题 ----
    # 折扣项刻意做得很小，只用来打破近似同分的平局；真正的分类上限靠
    # MAX_PER_CATEGORY 生效——否则同分类的高分项会被硬压到低分项之后，
    # 首屏出现「89 分排在 76 分下面」这种反直觉顺序。
    picked: list[dict] = []
    picked_categories: dict[str, int] = {}
    pool = list(recalled)
    # 先把时效前置选中的条目按截止日升序落位，再让 MMR 在剩下的池子里挑。
    # 它们同样计入分类计数，这样后面的 MMR 不会再把同一分类堆满。
    for cand in urgent:
        if len(picked) >= limit:
            break
        pool.remove(cand)
        cand["picked_value"] = cand.get("value", cand["fusion"])
        picked_categories[cand["category"]] = picked_categories.get(cand["category"], 0) + 1
        picked.append(cand)
    while pool and len(picked) < limit:
        best_idx, best_val = 0, -1e9
        for idx, cand in enumerate(pool):
            cat = cand["category"]
            same = picked_categories.get(cat, 0)
            penalty = same * (1.0 - DIVERSITY_LAMBDA) * 0.12
            if same >= MAX_PER_CATEGORY:
                penalty += 0.5
            value = cand.get("value", cand["fusion"]) - penalty
            if value > best_val:
                best_idx, best_val = idx, value
        chosen = pool.pop(best_idx)
        # 记下它被选中时的排序键：这就是「推荐指数」的真实来源。
        # 卡片若改显示别的量纲（例如七因子分），就会出现「75 分排在 72 分下面」
        # 这种自相矛盾的列表，用户没法核对。
        chosen["picked_value"] = best_val
        picked_categories[chosen["category"]] = picked_categories.get(chosen["category"], 0) + 1
        picked.append(chosen)

    items = []
    for cand in picked:
        scored = cand["scored"]
        row = cand["notice"]
        extra = {**cand["signals"], "explore": cand.get("explore", 0.0)}
        # 推荐指数：由排序键换算到 5~98。分两处修正才读得顺：
        # 1) 融合分实际很难过 0.75，直接当 0~1 用会得到「内容 89 却只给 41 分」，
        #    所以先除以满配参照值 FUSION_REFERENCE 再映射；
        # 2) 用 value（已有探索加成与时效前置的抬升）而不是裸 fusion——显示值
        #    必须跟着实际排序键走，否则被前置到首位的「今天截止」会显示一个
        #    比它下面还低的分，用户一眼就看穿列表是编的。
        # 顺序单调靠累计最小值保证：MMR 选中的顺序本来就是相关性递减的，
        # 遇到探索加成造成的轻微回升时压平到上一格，列表依然自上而下不升。
        _raw = SCORE_MIN + (SCORE_MAX - SCORE_MIN) * max(
            0.0, min(1.0, cand.get("value", cand["fusion"]) / FUSION_REFERENCE))
        prev_rank = items[-1]["rank_index"] if items else SCORE_MAX
        rank_index = int(min(round(_raw), prev_rank))
        items.append({
            "notice_id": row["id"],
            "level": "match",
            "level_text": "符合",
            "score": scored["score"],
            "rank_index": rank_index,
            "fit": scored["fit"],
            "fusion": cand["fusion"],
            "explore": cand.get("explore", 0.0),
            "value": cand.get("value", cand["fusion"]),
            # 前端据此画「今天截止 / 仅剩 N 天」标签。只有真的被前置过的条目
            # 才带 urgent_rank，避免把「7 天内但没挤进前三」的也标成最急。
            "deadline_urgent": bool(cand.get("deadline_urgent")),
            "days_left": cand.get("days_left"),
            "urgent_rank": cand.get("urgent_rank"),
            "signals": cand["signals"],
            "top_signal": cand.get("top_signal", "content"),
            "category": scored["category"],
            "why": _recall_reason(scored, user, cand["analysis"], signals, extra, today=today),
            "factors": scored["factors"],
            "reasons": build_reasons(scored),
            "top_factor": next(
                (FACTOR_LABELS[f["key"]] for f in sorted(
                    scored["factors"], key=lambda f: -f["contribution"])),
                "",
            ),
        })

    signals_meta = {
        "engaged": len(engaged),
        "browse": len(browse_weights),
        "co_engaged": len(co_engaged),
        "popular": len(popular),
        "semantic_centroid_terms": len(centroid),
        "explored": len(set(explored)),
        "urgent": len(urgent),
    }
    meta = {
        "candidate_total": len(notices),
        "recalled": len(recalled),
        "returned": len(items),
        "limit": limit,
        "max_per_category": MAX_PER_CATEGORY,
        "diversity_lambda": DIVERSITY_LAMBDA,
        "skipped": skipped,
        "cold_start": not _user_interests(user) and not engaged and not browse_weights,
        "weights": {k: v for k, v in ((f["key"], f["weight"]) for f in (items[0]["factors"] if items else []))},
        "fusion_weights": dict(w),
        "weights_adaptive": dict(w) != dict(FUSION_WEIGHTS),
        "signals": signals_meta,
        "algorithm": ALGORITHM_VERSION,
        "explore_bonus": EXPLORE_BONUS,
        # 时效前置的口径一并返回，前端标签与文档说明都从这里读，避免各处手写阈值
        "urgent_days": URGENT_DAYS,
        "urgent_slots": URGENT_SLOTS,
    }
    return {"items": items, "meta": meta}


def explain(weights: dict | None = None) -> list[dict]:
    """对外暴露推荐模型说明，供「推荐算法说明」面板展示，保证可解释、可审计。"""
    from app.services.matcher import FACTOR_WEIGHTS

    data = weights or FACTOR_WEIGHTS
    desc = {
        "target": "通知写明的适用对象/年级/学历是否覆盖你，硬冲突直接否决",
        "major": "通知是否限定专业方向，完全不命中即否决",
        "interest": "通知类目与你填写的兴趣方向的重合度，相邻主题给部分分",
        "condition": "是否存在成绩、四六级、无挂科等需要自行核对的硬门槛",
        "urgency": "距报名截止的天数，临期加分，已截止否决",
        "freshness": "通知的发布时间，新通知优先展示",
        "quality": "解析出的关键字段数量与置信度，信息越完整越靠前",
    }
    return [
        {"key": k, "label": FACTOR_LABELS[k], "weight": round(v, 3), "desc": desc[k]}
        for k, v in data.items()
    ]


def fusion_explain() -> list[dict]:
    """六路信号融合说明，与 explain() 的七因子并列展示，解释"最终排序怎么来的"。"""
    desc = {
        "content": "七因子加权后的内容匹配度，权重最高，决定「合不合」",
        "semantic": "与你加过待办、点开看过、以及填写兴趣的 TF-IDF 余弦相似度",
        "behavior": "该通知是否已被你加入待办（已加入的会排前，但不会重复推）",
        "browse": "你点开这类通知的次数与停留时长，反映平时真正关心什么",
        "peer": "和你关注过同一批通知的同学，还关注了这条多少次（协同过滤）",
        "popular": "全站加入待办的人次，冷启动时用于兜底排序",
    }
    return [
        {"key": k, "label": FUSION_LABELS[k], "weight": round(v, 3), "desc": desc[k]}
        for k, v in FUSION_WEIGHTS.items()
    ]


def pipeline() -> list[str]:
    """五段式推荐流程，供文档与界面共用同一份描述。"""
    return [
        "召回：过滤新闻稿、不可办理、已截止、硬冲突与同题重复副本",
        "画像：用待办与浏览记录加权构建 TF-IDF 兴趣质心，叠加兴趣词向量",
        "融合：内容七因子 + 语义相似 + 待办行为 + 浏览偏好 + 同学协同 + 全站热度六路加权",
        "探索：给首屏尚未出现的冷门主题一点加成，避免信息茧房",
        "重排：同分类最多两席，保证首屏既有相关性又有覆盖面",
    ]
