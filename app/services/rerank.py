"""AI 精排：把融合排序后的前 N 条交给模型复核，只做「顺序微调 + 一句推荐理由」。

为什么需要精排：
    六路融合是**打分式**的——它把「内容 / 语义 / 行为 / 浏览 / 协同 / 热度」压成一个数字，
    排序稳定、可解释，但它不会读通知正文里那句「限大三及以上、需指导教师签字」。
    这类"读了才知道"的细节，恰恰是学生判断要不要办的关键。

精排做什么、不做什么：
    做：在已召回的候选里，结合用户画像与通知要点，重新排一遍顺序，
        并为每条写一句 30 字以内的推荐理由（说清"为什么这条值得你看"）。
    不做：不新增候选（不允许模型凭空推荐没召回的通知）、不改分数、
        不覆盖融合排序给出的等级结论（match / maybe / no）。

三条硬约束（任何一条不满足就整段跳过，退回规则理由）：
    1) 模型不可用（未配置 / 冷却中）→ 跳过，用规则生成的 why；
    2) 模型返回的 notice_id 有任何一个不在候选集合里 → 视为幻觉，整段丢弃；
    3) 返回条数少于候选的一半 → 视为信息不足，整段丢弃。
    宁可用规则理由，也不用不可信的模型输出——推荐位是最不该出错的地方。

降级路径：`rerank()` 返回的 `engine` 字段会明确写 "llm" 或 "rule"，
界面据此显示「AI 精排」或「规则排序」，用户始终知道自己在看什么。
"""
from __future__ import annotations

import json

from app.services.llm_client import LLMError, llm

# 送进模型的候选条数上限。再多会挤占上下文，且末尾几条本来也不会进首屏。
MAX_CANDIDATES = 8
# 推荐理由的最大字数，与前端 .reco-why 的两行高度对齐。
MAX_REASON_CHARS = 42

RERANK_SYSTEM = """你是校园通知推荐系统的排序助手。我会给你一份用户画像和若干条候选通知。
请完成两件事：
1. 按"这条通知对该用户的实际价值"重新排序，只输出候选编号，不许新增编号；
2. 为每条候选写一句不超过 30 字的推荐理由，必须点明为什么值得他看
   （例如"你做过大创，这条是结题验收"、"3 天后截止，材料还没交"）。
要求：
- 只依据给定信息，不要编造通知内容里没有的事实；
- 理由要具体，禁止"与你相关""值得关注"这种空话；
- 只输出 JSON，形如 {"order": [3, 1, 2], "reasons": {"3": "...", "1": "..."}}。"""


def _profile_line(user: dict, persona: dict | None) -> str:
    parts = [
        f"年级={user.get('grade') or '未填写'}",
        f"专业={user.get('major') or '未填写'}",
        f"兴趣={('、'.join(user.get('interests') or [])) or '未填写'}",
    ]
    if persona:
        parts.append(f"画像阶段={persona.get('stage_label') or ''}")
        if persona.get("viewed_count"):
            parts.append(f"最近看过 {persona.get('viewed_count')} 条通知"
                         f"（{persona.get('browse_depth_label') or '浏览'}）")
        tops = persona.get("top_categories") or []
        if tops:
            label = "常看的类目" if persona.get("viewed_count") and not persona.get("engaged_count") else "行为偏好的类目"
            parts.append(f"{label}={'、'.join(tops)}")
    return "；".join(p for p in parts if p)


def _candidate_line(idx: int, item: dict) -> str:
    analysis = item.get("analysis") or {}
    bits = [f"[{idx}]《{item.get('title') or ''}》", f"类目={item.get('category') or ''}"]
    deadline = analysis.get("deadline")
    if deadline:
        bits.append(f"截止={deadline}")
    target = analysis.get("target") or analysis.get("grade_requirement")
    if target:
        bits.append("面向=" + ("、".join(target) if isinstance(target, (list, tuple)) else str(target)))
    materials = analysis.get("materials")
    if materials:
        bits.append("材料=" + ("、".join(materials[:4]) if isinstance(materials, (list, tuple)) else str(materials)))
    summary = str(analysis.get("summary") or item.get("content") or "")[:120]
    if summary:
        bits.append("要点=" + summary.replace("\n", " "))
    return "；".join(bits)


def _clean_reason(text: str) -> str:
    s = " ".join(str(text or "").split())
    s = s.strip("。；;，, ")
    return s[:MAX_REASON_CHARS]


def _rule_reason(item: dict, persona: dict | None) -> str:
    """规则兜底理由：按「说得多具体」排序——先行为，再浏览，再直接兴趣命中，最后语义与类目。

    措辞要贴合信号的真实来源——没有待办历史时语义质心来自兴趣词或浏览记录，
    这时说「和你处理过的通知接近」是错的，用户会以为是别人的数据。
    """
    signals = item.get("signals") or {}
    engaged_n = (persona or {}).get("engaged_count") or 0
    viewed_n = (persona or {}).get("viewed_count") or 0
    cat = item.get("category") or "校园通知"
    interests = (persona or {}).get("interests") or []
    tops = (persona or {}).get("top_categories") or []

    if signals.get("behavior", 0) >= 0.5:
        return f"你加入过「{cat}」方向的待办，这条同属一类"
    if signals.get("browse", 0) >= 0.5:
        return f"你最近看过「{cat}」类的通知，这条同属一类"
    if signals.get("peer", 0) >= 0.5:
        return "关注同类通知的同学也加入了这条"
    # 类目直接命中填写的兴趣，是最能被用户自己核对的理由，排在语义之前
    if cat in interests:
        return f"「{cat}」正是你填写的兴趣方向"
    if tops and cat in tops:
        return f"你常看「{cat}」类的通知" if viewed_n and not engaged_n else f"你常办「{cat}」类的通知"
    if signals.get("semantic", 0) >= 0.35:
        if engaged_n > 0:
            return "主题和你处理过的通知接近"
        if viewed_n > 0:
            return "主题和你最近看过的通知接近"
        return "主题与你填写的兴趣方向接近"
    deadline = item.get("deadline")
    if deadline:
        return f"截止 {deadline}，别错过"
    return f"属于「{cat}」，条件与你的年级专业相符"


def rerank(user: dict, items: list[dict], persona: dict | None = None) -> dict:
    """对已排序的推荐项做一次精排。

    items 每项至少含 notice_id / title / category / deadline / signals / why / analysis。
    返回 {"items": [...(可能重排)], "engine": "llm"|"rule", "reasons": {notice_id: text},
          "applied": bool, "note": str}。
    """
    if not items:
        return {"items": [], "engine": "rule", "reasons": {}, "applied": False,
                "note": "没有候选可精排"}

    head = items[:MAX_CANDIDATES]
    tail = items[MAX_CANDIDATES:]

    if not llm.ready:
        reasons = {it["notice_id"]: _rule_reason(it, persona) for it in items}
        return {
            "items": items,
            "engine": "rule",
            "reasons": reasons,
            "applied": False,
            "note": "大模型未配置或暂不可用，使用规则排序与规则理由",
        }

    lines = "\n".join(_candidate_line(i + 1, it) for i, it in enumerate(head))
    prompt = (
        f"【用户画像】{_profile_line(user, persona)}\n\n"
        f"【候选通知】\n{lines}\n\n"
        "请输出 JSON。"
    )
    try:
        data = llm.chat_json(
            [
                {"role": "system", "content": RERANK_SYSTEM},
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
            max_tokens=600,
        )
    except LLMError as exc:
        reasons = {it["notice_id"]: _rule_reason(it, persona) for it in items}
        return {
            "items": items,
            "engine": "rule",
            "reasons": reasons,
            "applied": False,
            "note": f"大模型精排失败，已降级为规则排序：{str(exc)[:60]}",
        }
    except Exception as exc:  # noqa: BLE001 - 模型输出任何异常都不能影响推荐可用性
        reasons = {it["notice_id"]: _rule_reason(it, persona) for it in items}
        return {
            "items": items,
            "engine": "rule",
            "reasons": reasons,
            "applied": False,
            "note": f"大模型输出无法解析，已降级为规则排序：{str(exc)[:60]}",
        }

    order = data.get("order") if isinstance(data, dict) else None
    raw_reasons = data.get("reasons") if isinstance(data, dict) else None
    if not isinstance(order, list) or not isinstance(raw_reasons, dict):
        reasons = {it["notice_id"]: _rule_reason(it, persona) for it in items}
        return {"items": items, "engine": "rule", "reasons": reasons,
                "applied": False, "note": "大模型返回结构不符合约定，已降级为规则排序"}

    # 编号 -> 候选。任何越界编号都是幻觉，整段丢弃（约束 2）。
    by_index = {i + 1: it for i, it in enumerate(head)}
    picked_idx: list[int] = []
    for value in order:
        try:
            idx = int(value)
        except (TypeError, ValueError):
            return {"items": items, "engine": "rule",
                    "reasons": {it["notice_id"]: _rule_reason(it, persona) for it in items},
                    "applied": False, "note": "大模型返回了非数字编号，已降级为规则排序"}
        if idx not in by_index:
            return {"items": items, "engine": "rule",
                    "reasons": {it["notice_id"]: _rule_reason(it, persona) for it in items},
                    "applied": False,
                    "note": "大模型返回了不存在的候选编号（疑似幻觉），已整段丢弃并降级"}
        if idx not in picked_idx:
            picked_idx.append(idx)

    # 返回条数过少说明模型没认真排，宁可用原顺序（约束 3）。
    if len(picked_idx) < max(1, len(head) // 2):
        return {"items": items, "engine": "rule",
                "reasons": {it["notice_id"]: _rule_reason(it, persona) for it in items},
                "applied": False, "note": "大模型返回的排序过于稀疏，已降级为规则排序"}

    # 模型没点到的候选按原顺序补在后面，保证不丢条目。
    for i in by_index:
        if i not in picked_idx:
            picked_idx.append(i)
    new_head = [by_index[i] for i in picked_idx]

    reasons: dict[int, str] = {}
    for idx, it in by_index.items():
        text = _clean_reason(raw_reasons.get(str(idx)) or raw_reasons.get(idx) or "")
        reasons[it["notice_id"]] = text or _rule_reason(it, persona)
    for it in tail:
        reasons[it["notice_id"]] = _rule_reason(it, persona)

    moved = [b["notice_id"] for b, a in zip(new_head, head) if b["notice_id"] != a["notice_id"]]
    return {
        "items": new_head + tail,
        "engine": "llm",
        "reasons": reasons,
        "applied": True,
        "moved": len(moved),
        "note": f"大模型复核了前 {len(head)} 条候选，其中 {len(moved)} 条顺序有调整",
    }


def describe() -> dict:
    """给「推荐算法说明」面板用的精排说明。"""
    return {
        "engine": "llm" if llm.ready else "rule",
        "max_candidates": MAX_CANDIDATES,
        "max_reason_chars": MAX_REASON_CHARS,
        "guards": [
            "候选编号必须来自给定列表，出现未知编号即整段丢弃",
            "返回条数不足候选半数时视为无效，退回规则排序",
            "模型不参与召回，也不会改变内容匹配的等级结论",
        ],
        "fallback": "大模型不可用时用规则理由，界面如实标注「规则排序」",
    }
