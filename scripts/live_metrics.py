# -*- coding: utf-8 -*-
"""现场实测：跑一遍真实推荐链路，把 meta.skipped 与召回数打印出来。

为什么需要这个脚本：
    申报材料里要写「候选 N 条 → 召回 M 条 → 首屏 K 条」以及每类跳过的计数，
    这些数字必须来自当前代码 + 当前数据库的一次真实执行，不能凭印象写。
    之前 PPT 里的 77/7/3 中，77 其实是 notices 表总行数（不是候选数），
    所以这里统一从 recommend() 的返回值取，避免口径混用。

用法：
    python scripts/live_metrics.py            # 打印 user 1 的实测
    python scripts/live_metrics.py --user 2
    python scripts/live_metrics.py --json     # 只输出一行 JSON，便于回灌 PPT/docx
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.database import models as M  # noqa: E402
from app.database.connection import SessionLocal  # noqa: E402
from app.serializers import analysis_to_dict  # noqa: E402
from app.services import interest, persona, recommender  # noqa: E402


def _user_dict(u) -> dict:
    """matcher/persona 按 dict 读用户，这里把 ORM 对象摊平成 dict。"""
    return {
        "id": u.id,
        "name": u.name,
        "grade": u.grade or "",
        "major": u.major or "",
        "interests": u.interests or "[]",
    }


def build_batch(db) -> tuple[list[dict], dict]:
    """把 notices + notice_analysis 拼成 recommend() 要的形状。

    这里必须走 serializers.analysis_to_dict，不能自己拼字典：本脚本原先写的是
    `major_limit`，而 matcher 读的是 `grade_requirement` / `major_requirement`，
    于是硬冲突永远判不出来（vetoed 恒为 0、召回虚高 5 条），实测值与接口返回
    对不上——**测量脚本的口径错，比被测代码错更危险**，因为材料是照它写的。
    """
    rows = db.query(M.Notice).all()
    analyses = {a.notice_id: a for a in db.query(M.NoticeAnalysis).all()}
    batch = []
    for n in rows:
        a = analyses.get(n.id)
        analysis = analysis_to_dict(a)
        if analysis is None:
            batch.append({"id": n.id, "category": n.category,
                          "publish_time": n.publish_time, "analysis": None})
        else:
            batch.append({
                "id": n.id,
                "category": n.category,
                "publish_time": n.publish_time,
                "title": n.title,
                "content": n.content,
                "analysis": dict(analysis, title=n.title, content=n.content),
            })
    return batch, analyses


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", type=int, default=None, help="用户 id，默认取第一个")
    ap.add_argument("--limit", type=int, default=6)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    db = SessionLocal()
    try:
        users = db.query(M.User).all()
        if not users:
            print("[FAIL] users 表为空")
            return 1
        uid = args.user if args.user is not None else users[0].id
        user = _user_dict(db.get(M.User, uid))
        batch, analyses = build_batch(db)

        signals = interest.build_signals(db, uid)
        weights = None
        persona_name = None
        if hasattr(persona, "build_persona"):
            try:
                prof = persona.build_persona(user, signals)
                # build_persona 返回的是 stage / stage_label（"行为驱动"），
                # 原写法找 profile / name / label 三个都不存在，于是档位恒为 None。
                persona_name = (prof.get("stage_label") or prof.get("stage")
                                or prof.get("profile"))
                if hasattr(persona, "adapt_weights"):
                    weights = persona.adapt_weights(prof)
                    if isinstance(weights, tuple):  # 兼容 (weights, note)
                        weights = weights[0]
            except Exception as exc:  # 画像失败不该阻断实测
                print(f"[warn] persona 失败：{exc}", file=sys.stderr)

        # limit 只截断展示条数，取 20（上限）才能看到真实召回量
        result = recommender.recommend(
            user, batch, limit=20, signals=signals, weights=weights
        )
        items = result.get("items") or []
        meta = result.get("meta") or {}
        skipped = meta.get("skipped") or {}
        total_skipped = sum(int(v) for v in skipped.values())
        recalled = meta.get("recalled") or meta.get("total") or len(items)
        candidates = recalled + total_skipped

        out = {
            "user_id": uid,
            "persona": persona_name or meta.get("persona"),
            "candidates": candidates,
            "recalled": recalled,
            # 首屏条数按实际返回算，不能直接用参数 limit：召回只有 5 条时，
            # limit=6 也上不了 6 条，写成 6 就是把上限当成了实际值。
            "shown": len(items),
            "notices_in_db": len(batch),
            "skipped": skipped,
            "skipped_total": total_skipped,
            # 打印六路融合权重而不是七因子权重：材料里那句「内容 0.42 / 语义 0.20 /
            # 行为 0.18」说的是融合权重，原写法取 meta.weights（七因子）会印出
            # target 0.28 这种与正文对不上的数，读的人会以为材料写错了。
            "weights": {k: round(float(v), 4)
                        for k, v in (meta.get("fusion_weights") or {}).items()},
        }

        if args.json:
            print(json.dumps(out, ensure_ascii=False))
            return 0

        print(f"用户 user {uid}｜画像档位：{out['persona']}")
        print(f"通知总数 {out['notices_in_db']}　参与排序的候选 {candidates}")
        print(f"召回 {out['recalled']} 条，首屏 {out['shown']} 条")
        print("跳过明细：")
        labels = {
            "no_analysis": "未解析", "not_actionable": "新闻稿等非办理类",
            "engaged": "已加入待办", "expired": "已截止",
            "vetoed": "硬冲突否决", "duplicate": "重复",
        }
        for k, v in skipped.items():
            print(f"  {labels.get(k, k):<12} {v}")
        print(f"  合计 {total_skipped}")
        print(f"权重：{out['weights']}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
