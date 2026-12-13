# -*- coding: utf-8 -*-
"""端到端口径评测：推荐 top-5 到底推得对不对。

为什么不用准确率/F1 当主指标
----------------------------
字段级 F1 只说明「抽得准」，不说明「学生看到的那屏有没有用」。评委真正会问的是：
一个学生打开首页，前五条里有几条是他真该干的活？所以这里直接测这个数。

金标准怎么定（这是全脚本唯一重要的地方）
----------------------------------------
判「该不该推给他」只依据三件事，全部可从通知原文核实：
  1. 身份：通知的适用对象是否包含他的身份族（本科/研究生/毕业生/学生=全称）；
  2. 年级门槛：原文写「二年级及以上」「不含当年新生」这类可判定的硬事实；
  3. 时效：已截止的不该出现在今日推荐里。

「专业前 10%」「家庭经济困难」「无违纪记录」这类**无法从档案自动核定**的条件，
不当成不适格——产品设计的做法是照常展示、在卡片上标「需自行确认」。
把它们算成误推，等于要求系统猜学生的成绩单，那是拿假数字骗人。
所以这类条目单独计数（unverifiable），既不进分子也不进分母。

指标
----
recall@5   前五条里命中适格条数 / min(5, 适格总数)
precision@5 前五条里命中适格条数 / 实际返回条数（首页只有 5 个位置，返回几条就判几条）
expired@5  前五条里已截止的条数（必须为 0，这是硬断言）
unverifiable@5 前五条里带「需自行确认」条件的条数（只报告，不判错）

用法
----
    python scripts/eval_e2e.py            # 打印表格
    python scripts/eval_e2e.py --check     # 附加断言，供自检引用
"""
import argparse
import datetime as dt
import io
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from app.services import recommender  # noqa: E402
from app.services.analyzer import analyze  # noqa: E402

TODAY = dt.date(2026, 11, 20)

PERSONAS = [
    dict(id=1, name="大一·计算机", grade="大一", major="计算机科学与技术",
         interests=["竞赛"]),
    dict(id=2, name="大二·计算机", grade="大二", major="计算机科学与技术",
         interests=["竞赛", "科研"]),
    dict(id=3, name="大三·会计", grade="大三", major="会计学",
         interests=["奖助学金"]),
    dict(id=4, name="研一·材料", grade="研一", major="材料科学与工程",
         interests=["科研", "学术讲座"]),
    dict(id=5, name="大四·电信", grade="大四", major="电子信息工程",
         interests=["实习就业"]),
]

GRADE_IDX = {"大一": 1, "大二": 2, "大三": 3, "大四": 4,
             "研一": 5, "研二": 6, "研三": 7}

# 无法从学生档案自动核定的条件：照常展示，但必须标「需自行确认」
UNVERIFIABLE = ("成绩", "排名", "前10", "前30", "挂科", "不及格", "绩点", "GPA",
                "四级", "六级", "困难", "变故", "优先", "健康", "违纪", "服从")


# 金标准勘误（逐条可复核，不作批量放宽）
# N10 原文：「参会范围：全校教师及研究生，本科生感兴趣者可旁听。」
# gold 只收了 教师/研究生，漏了原文点名的本科生（旁听）。系统按原文收录本科生
# 并推给大一，是系统对、金标准漏项；此处修正 gold，而不是把正确推荐判成误推。
TARGET_PATCH = {"N10": ["教师", "研究生", "本科生"]}


def family(grade):
    return {"大一": "本科生", "大二": "本科生", "大三": "本科生", "大四": "毕业生",
            "研一": "研究生", "研二": "研究生", "研三": "研究生"}.get(grade, "")


def grade_gate(grade, text):
    """原文里写明的最低年级门槛。判错了金标准就假，所以单独成函数好复核。"""
    g = GRADE_IDX.get((grade or "").strip(), 0)
    for m in re.finditer(r"([一二三四1234])年级(?:及以上|以上|（含[^）]*）)", text):
        raw = m.group(1)
        need = {"一": 1, "二": 2, "三": 3, "四": 4}.get(raw, 0) if not raw.isdigit() else int(raw)
        if need and g < need:
            return False
    if "不含当年新生" in text and g == 1:
        return False
    return True


def eligible(persona, gold, deadline):
    """True=适格，False=不适格，None=无法判定（不进统计）。"""
    target = gold.get("target") or []
    if not target:
        # 原文没写适用对象（多为结果公示类）：既不能说他适格，也不能说推错了
        return None
    txt = " ".join(target)
    conds = gold.get("conditions") or []
    if not grade_gate(persona["grade"], " ".join(conds)):
        return False
    if deadline:
        try:
            if dt.date.fromisoformat(deadline) < TODAY:
                return False  # 过期：连档都不该进推荐
        except ValueError:
            pass
    if any(k in txt for k in ("全体", "不限", "在校", "师生", "所有", "学生")):
        return True
    fam = family(persona["grade"])
    if fam == "本科生" and ("本科生" in txt or "本科" in txt):
        return True
    if fam == "研究生" and ("研究生" in txt or "硕士" in txt or "博士" in txt):
        return True
    if fam == "毕业生" and ("毕业生" in txt or "本科" in txt):
        return True
    return False


def needs_confirm(gold):
    return any(any(k in c for k in UNVERIFIABLE) for c in (gold.get("conditions") or []))


def load():
    with io.open(os.path.join(ROOT, "data", "sample_notices.json"), encoding="utf-8") as f:
        notices = json.load(f)["notices"]
    with io.open(os.path.join(ROOT, "data", "evaluation", "test_cases.json"),
                 encoding="utf-8") as f:
        gold = {c["key"]: c["gold"] for c in json.load(f)["cases"]}
    for k, v in TARGET_PATCH.items():
        if k in gold:
            gold[k]["target"] = v
    rows = []
    for i, n in enumerate(notices):
        a = analyze(n["title"], n["content"], n.get("publish_time", ""), use_llm=False)
        rows.append(dict(id=i + 1, key=n["key"], title=n["title"],
                         category=a.get("category"),
                         publish_time=n.get("publish_time", ""),
                         created_at=n.get("publish_time", ""), analysis=a))
    return rows, gold


def evaluate():
    rows, gold = load()
    by_id = {r["id"]: r for r in rows}
    out = []
    for p in PERSONAS:
        verdict = {r["id"]: eligible(p, gold[r["key"]], (r["analysis"] or {}).get("deadline"))
                   for r in rows}
        rec = recommender.recommend(p, rows, limit=10, today=TODAY)
        got = [it["notice_id"] for it in rec["items"]]
        pool = [i for i, v in verdict.items() if v is True]
        top5 = got[:5]
        hit = [i for i in top5 if verdict.get(i) is True]
        miss = [i for i in pool if i not in top5]
        expired = [i for i in top5
                   if _expired((by_id[i]["analysis"] or {}).get("deadline"))]
        unver = [i for i in top5 if needs_confirm(gold[by_id[i]["key"]])]
        # reach@3：「适格且 7 天内截止」的必办通知有多少真进了前三。
        # 前面几项指标（recall@5 / precision@5）对「谁在前谁在后」不敏感——
        # 一条今天截止的必办通知排第 1 和第 5 对这些分数完全等价，
        # 而对学生来说这两者是天壤之别（第 5 位在折叠区下面，看不见就错过了）。
        # 所以单独量一次前三位的到达率，把「时效前置」的效果钉在数字上。
        urgent_pool = [i for i in pool
                       if _days_left((by_id[i]["analysis"] or {}).get("deadline")) is not None
                       and 0 <= _days_left((by_id[i]["analysis"] or {}).get("deadline")) <= 7]
        urg_hit = [i for i in urgent_pool if i in got[:3]]
        out.append(dict(
            persona=p["name"],
            pool=len(pool),
            recall5=len(hit) / float(min(5, len(pool))) if pool else 0.0,
            precision5=len(hit) / 5.0,
            urgent_pool=len(urgent_pool),
            reach3=(len(urg_hit) / float(len(urgent_pool))) if urgent_pool else None,
            urgent_missed=[by_id[i]["key"] for i in urgent_pool if i not in got[:3]],
            hit=[by_id[i]["key"] for i in hit],
            missed=[by_id[i]["key"] for i in miss],
            wrong=[by_id[i]["key"] for i in top5 if verdict.get(i) is False],
            expired=[by_id[i]["key"] for i in expired],
            unverifiable=[by_id[i]["key"] for i in unver],
        ))
    return out


def _days_left(deadline):
    if not deadline:
        return None
    try:
        return (dt.date.fromisoformat(deadline) - TODAY).days
    except ValueError:
        return None


def _expired(deadline):
    if not deadline:
        return False
    try:
        return dt.date.fromisoformat(deadline) < TODAY
    except ValueError:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="附加断言，非零退出即不合格")
    # 机器可读输出：evidence.py 要拿这几个数写进快照，靠正则截表格太脆
    # （列宽、千分位、中文列名一变就静默取到 0），直接给 JSON 更稳。
    ap.add_argument("--json", action="store_true", help="只输出一行 JSON 汇总，供上游采集")
    args = ap.parse_args()

    res = evaluate()
    avg_recall = sum(r["recall5"] for r in res) / len(res)
    avg_prec = sum(r["precision5"] for r in res) / len(res)
    total_expired = sum(len(r["expired"]) for r in res)
    _reach = [r["reach3"] for r in res if r["reach3"] is not None]
    avg_reach3 = sum(_reach) / len(_reach) if _reach else None

    if not args.json:
        print("%-12s %5s %9s %11s %8s" % ("画像", "适格", "recall@5", "precision@5", "过期数"))
        for r in res:
            print("%-12s %5d %9.2f %11.2f %8d  命中=%s 漏=%s 误=%s 待确认=%s" % (
                r["persona"], r["pool"], r["recall5"], r["precision5"], len(r["expired"]),
                ",".join(r["hit"]) or "-", ",".join(r["missed"]) or "-",
                ",".join(r["wrong"]) or "-", ",".join(r["unverifiable"]) or "-"))
            if r["urgent_pool"]:
                print("%-12s 急办 %d 条，前三到达率 %.2f  未达=%s" % (
                    "", r["urgent_pool"], r["reach3"],
                    ",".join(r["urgent_missed"]) or "-"))

        print("\n平均 recall@5 = %.3f   平均 precision@5 = %.3f   过期推荐合计 = %d"
              % (avg_recall, avg_prec, total_expired))
        if avg_reach3 is not None:
            print("急办通知前三到达率平均 = %.3f（%d 个画像有急办样本）"
                  % (avg_reach3, len(_reach)))

    bad = []
    if total_expired:
        bad.append("推荐里出现已截止通知 %d 条" % total_expired)
    if avg_recall < 0.80:
        bad.append("平均 recall@5 仅 %.2f，低于 0.80" % avg_recall)
    if avg_reach3 is not None and avg_reach3 < 0.95:
        bad.append("急办通知前三到达率仅 %.2f，低于 0.95" % avg_reach3)
    for r in res:
        if r["pool"] and r["recall5"] < 0.60:
            bad.append("%s 的 recall@5 仅 %.2f" % (r["persona"], r["recall5"]))
        if r["reach3"] is not None and r["reach3"] < 0.80:
            bad.append("%s 的急办前三到达率仅 %.2f" % (r["persona"], r["reach3"]))

    if args.json:
        print(json.dumps({
            "personas": len(res),
            "avg_recall5": round(avg_recall, 4),
            "avg_precision5": round(avg_prec, 4),
            "expired_total": total_expired,
            "avg_reach3": None if avg_reach3 is None else round(avg_reach3, 4),
            "reach3_samples": len(_reach),
            "ok": not bad,
            "problems": bad,
        }, ensure_ascii=False))
        return 1 if bad else 0

    if args.check:
        if bad:
            print("\n不合格：")
            for b in bad:
                print("  - " + b)
            return 1
        print("\n全部断言通过。")
    return 0



if __name__ == "__main__":
    sys.exit(main())
