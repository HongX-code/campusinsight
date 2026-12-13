# -*- coding: utf-8 -*-
"""工程规模与验证口径的现场采集 + 单一数据源回灌。

    python scripts/scale_sync.py --check     # 只核对规则能否命中，不写文件
    python scripts/scale_sync.py             # 按 docs/metrics.json 回灌全部口径

背景：源码行数、自检项数这类数字以前靠人工同步，多次出现口径漂移，
最后连「容差只剩几行」都成了隐患。本模块让 docs/metrics.json
成为唯一数据源：evidence.py 现场采集 → 本模块按结构锚点回灌 → verify 现场复核。
历史叙述（说明某一轮从旧项数扩到新项数）刻意不改，只同步「当前状态」表述。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
METRICS_JSON = ROOT / "docs" / "metrics.json"

SCALE_TARGETS = (
    "README.md", "docs/architecture.md", "docs/codearts_prompts.md",
    "docs/design_compliance.md", "docs/requirements.md", "docs/test_report.md",
    "docs/ui_design.md", "docs/deployment.md",
    # 这两份也写死了视图数/截图数，之前不在回灌名单里，于是各漂了一整轮。
    "docs/codearts_prompts_advanced.md", "docs/platform_delivery.md",
    "scripts/ci_gate.py", "scripts/codearts_tools.py",
    "codearts/CodeArts实操作战台.html", "codearts/README.md",
    "codearts/templates/填写示例.md",
    "申报材料/build_ppt.py", "申报材料/fill_form.py",
    # 这两份不在名单里的后果比「没同步」更隐蔽：apply_scale 只遍历 SCALE_TARGETS，
    # 规则写了却永不执行，--check 也不报——静默失效，比漏一个数字难查得多。
    ".codeartsdoer/AGENTS.md", "tests/test_smoke.py",
)

# 门禁阶段数出现在这些文件里：README、全部 docs/*.md、codearts 下的说明与提示词。
# 与 codearts_tools.py 里「门禁阶段数口径」检查扫描的范围保持同一集合，
# 否则会出现「检查报了漂移、回灌却看不见这份文件」的死角。
STAGE_TARGETS = tuple(
    ["README.md", "codearts/README.md", "codearts/templates/填写示例.md"]
    # 交付件也要管：PPT 讲稿里写过「11 阶段门禁」，ci_gate 从 11 扩到 13 时
    # 门禁没拦住——因为 STAGE_TARGETS 当时只覆盖 docs。踩过一次，补进来。
    + ["申报材料/build_ppt.py", "申报材料/fill_form.py"]
    + ["docs/%s" % p.name for p in sorted((ROOT / "docs").glob("*.md"))]
    + ["codearts/prompts/%s" % p.name for p in sorted((ROOT / "codearts" / "prompts").glob("*.md"))]
)

# 门禁阶段数是最典型的「加了一行代码，材料里的数字就落后」：ci_gate.py 的 STAGES
# 从 9 扩到 11 时，门禁全绿、证据全绿，只有文档里的「9 阶段」没人报错。
# 这里用「数字 + 阶段后缀」的前后文锁定，不去碰「第 1 阶段为环境体检」这类序号。
GATE_PATTERN = (r"(?<![\d.])(\d{1,2})(?=\s*阶段\s*(?:\*\*)?\s*"
                r"(?:门禁|全通过|，失败即停|构建与|ci_gate|（含环境体检）|\|))")
GATE_RATIO_PATTERN = r"(\d{1,2})/(\d{1,2})(?=\s*阶段)"

# 历史叙述要放过：「从 9 扩到 11」这类句子写的是当时的规模，回灌会把史料改坏，
# 于是「门禁原来 8 阶段」这段演进线被抹平成「一直都是 12」。与 verify 用同一份提示词表。
LEGACY_HINTS = (
    "此前", "当时", "由 81", "扩到", "历史", "旧口径", "旧自检", "旧源码", "旧文档",
    "旧性能", "旧值", "禁用", "不写", "不把", "不能", "不得", "禁止", "红线",
    "冲突", "硬约束", "扫描", "应为 0", "说明性引用", "说明：", "示例", "见 §2",
)

STAGE_SUFFIX = r"(?:\*\*)?\s*(?:门禁|全通过|，失败即停|构建与|ci_gate|（含环境体检）|\|)"
STAGE_ANY = re.compile(
    r"(?<![\d.])(\d{1,2})(\s*/\s*)(\d{1,2})(?=\s*阶段)"
    r"|(?<![\d.])(\d{1,2})(?=\s*阶段\s*" + STAGE_SUFFIX + r")")


def sync_gate_stages(text: str, stages: int) -> tuple[str, int]:
    """把「N 阶段」里的 N 改成实有阶段数，逐行处理以便放过历史叙述行。

    为什么不用一条 num_rule：re.subn 的替换函数拿不到行上下文，没法判断
    「这一行是不是在讲历史」。而这个工程的材料里同时存在「门禁 8 阶段」的
    演进叙述和「门禁 12 阶段」的现状陈述，一刀切必然改坏一边。
    """
    out, n = [], 0
    for line in text.split("\n"):
        if any(h in line for h in LEGACY_HINTS):
            out.append(line)
            continue
        def _r(m):
            nonlocal n
            if m.group(1) is not None:           # 「M/N 阶段」成对比
                n += 1
                return f"{stages}{m.group(2)}{stages}"
            n += 1
            return str(stages)
        out.append(STAGE_ANY.sub(_r, line))
    return "\n".join(out), n


FRONT_FILES = {
    "html_lines": "app/templates/index.html",
    "js_lines": "app/static/js/app.js",
    "css_lines": "app/static/css/style.css",
}


def collect_scale() -> dict:
    """现场统计，不读缓存，保证任何时刻调用都反映磁盘真实状态。"""
    def lines(p: Path) -> int:
        return len(p.read_text(encoding="utf-8").splitlines())

    def py_in(folder: str) -> int:
        return sum(lines(p) for p in (ROOT / folder).rglob("*.py")
                   if "__pycache__" not in p.parts)

    front = {key: lines(ROOT / rel) for key, rel in FRONT_FILES.items()}
    py_total = sum(py_in(f) for f in ("app", "scripts", "tests"))
    endpoints = sum(
        len(re.findall(r"@(?:app|router)\.(?:get|post|put|patch|delete)\b",
                       p.read_text(encoding="utf-8")))
        for p in (ROOT / "app").rglob("*.py") if "__pycache__" not in p.parts
    )
    # 视图数按模板里的 <section class="view" id="view-xxx"> 现场数，别写死：
    # 写死的话每次加视图都要人肉同步，而口径漂移正是本模块要消灭的问题。
    # 注意 class 可能是 "view active"，所以要允许 class 里还有别的词；
    # 早期版本写成 class="view"\s+id=... 会漏掉默认视图，导致少算一个。
    views = len(re.findall(r'class="view[^"]*"\s+id="view-[a-z]+"',
                           (ROOT / "app" / "templates" / "index.html").read_text(encoding="utf-8")))
    return {
        "python_lines": py_total,
        "frontend_lines": sum(front.values()),
        "total_lines": py_total + sum(front.values()),
        "scripts_lines": py_in("scripts"),
        **front,
        "endpoints": endpoints,
        "docs_md": len(list((ROOT / "docs").glob("*.md"))),
        "screenshots": len(list((ROOT / "docs").glob("shot-*.png"))),
        "views": views,
        "ppt_pages": count_ppt_pages(),
    }


def count_ppt_pages() -> int:
    """已交付 PPTX 的实际页数；没有交付件时退回 0，让相关规则自然不命中而不误报。

    为什么页数也要现场采集：PPT 从 23 页扩到 24 页时，门禁里硬写的 PPT_PAGES
    先报错（好），但七八处文档里的「23 页」没人管（坏），于是材料与交付件对不上。
    页数只有从 .pptx 里数才是真的，数 build_ppt.py 的字符串只能数出个近似。
    """
    try:
        from pptx import Presentation
    except ImportError:
        return 0
    # 交付件放在仓库外的兄弟目录：<项目>/作品文件/gaoxiao-zhixun → <项目>/申报材料
    roots = [ROOT / "申报材料", ROOT.parent / "申报材料", ROOT.parent.parent / "申报材料"]
    cands: list[Path] = []
    for base in roots:
        if base.is_dir():
            # 必须排除官方空模板（…-学校-队名-队长姓名-手机号（…阶段）.pptx，4 页），
            # 否则 sorted() 先命中它，页数被数成 4，再回灌就把全文档的页数写成 4 页。
            cands.extend(p for p in base.glob("*答辩PPT*.pptx")
                         if not p.name.startswith("~$") and "学校-队名" not in p.name)
    # 同名多份时取最近修改的那份，避免读到历史副本
    cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for p in cands:
        try:
            return len(Presentation(str(p)).slides)
        except Exception:
            continue
    return 0


def num_rule(rel: str, name: str, before: str, after: str, value: int, width: int = 2):
    """(文件, 说明, 正则, 替换)：把 before 与 after 之间的数字改成 value。

    width 是「至少几位数字」：自检项数、行数这类是 2 位起才有意义的概数，
    而视图数、截图张数常常是个位数，必须允许 1 位，否则规则永远不命中。
    """
    pattern = "(" + re.escape(before) + r")\d{" + str(width) + r",5}(" + re.escape(after) + ")"
    return (rel, name, pattern,
            lambda g, v=str(value): g.group(1) + v + g.group(2))


def pair_rule(rel: str, name: str, before: str, mid: str, after: str,
              a: int, b: int, width: int = 1):
    """(文件, 说明, 正则, 替换)：把「before a mid b after」两个数字一起改名。

    变异组数是成对出现的（M 组注入、M/ M 检出），只改其中一半比不改更糟：
    「16 组，11/11 检出」这种半新半旧的口径，读起来像笔误，却比笔误更容易骗过人。
    """
    pattern = ("(" + re.escape(before) + r")\d{" + str(width) + r",5}(" + re.escape(mid)
               + r")\d{" + str(width) + r",5}(" + re.escape(after) + ")")
    return (rel, name, pattern,
            lambda g, va=str(a), vb=str(b): g.group(1) + va + g.group(2) + vb + g.group(3))


def build_rules(scale: dict, checks: dict) -> list[tuple]:
    n = int(checks["smoke_passed"])
    e = int(scale["endpoints"])
    total_approx = round(int(scale["total_lines"]) / 100) * 100
    py_approx = round(int(scale["python_lines"]) / 100) * 100
    front = int(scale["frontend_lines"])
    h, j, c = int(scale["html_lines"]), int(scale["js_lines"]), int(scale["css_lines"])
    # 视图数与截图数同样按现场口径回灌：加一个视图/一张截图就得手工改 README、
    # 架构文档与界面规范三处，是最容易漏的手工同步点。
    v = int(scale.get("views") or 0)
    s = int(scale.get("screenshots") or 0)
    pp = int(scale.get("ppt_pages") or 0)
    # 变异组数也要回灌：验证「断言可信」这件事本身有组数口径，从 11 组扩到 16 组时，
    # 门禁和证据页都是现场采集的、自动跟着变，只有散在手写文档里的「11 组」留在旧值。
    mx = int(checks.get("mutation_total") or 0)
    md0 = int(checks.get("mutation_detected") or 0)
    R, A, C, D, Q, T = ("README.md", "docs/architecture.md", "docs/codearts_prompts.md",
                        "docs/design_compliance.md", "docs/requirements.md", "docs/test_report.md")
    G, H, P, F = ("scripts/ci_gate.py", "codearts/CodeArts实操作战台.html",
                  "申报材料/build_ppt.py", "申报材料/fill_form.py")
    C_adv = "docs/codearts_prompts_advanced.md"
    return [
        num_rule(R, "目录树自检项数", "端到端自检（", " 项，采集用例离线可跑）", n),
        num_rule(R, "命令自检项数", "# ", " 项端到端自检（无需联网）", n),
        # README 开头那句工程规模也要跟着现场值走：它在正文而不是表格里，
        # 早先没有规则覆盖，于是每次加代码都要人肉改，一次没改就会被 verify 拦下。
        num_rule(R, "规模总行数", "工程规模约 ", " 行源码（Python ", total_approx),
        num_rule(R, "Python 明细", " 行源码（Python ", " + 前端 ", py_approx),
        num_rule(R, "前端明细", "+ 前端 ", "）。", front),
        num_rule(A, "规模总行数", "源码约 **", " 行**", total_approx),
        num_rule(A, "Python 明细", "（Python ", " + 前端 ", py_approx),
        num_rule(A, "前端明细", "+ 前端 ", "，其中 HTML", front),
        num_rule(A, "HTML 明细", "其中 HTML ", " / JS ", h),
        num_rule(A, "JS 明细", " / JS ", " / CSS ", j),
        num_rule(A, "CSS 明细", " / CSS ", "）", c),
        num_rule(A, "路由端点数", "、**", " 个路由端点**", e),
        num_rule(A, "自检项数", "端到端自检 **", " 项全通过", n),
        num_rule(A, "文档份数", "Markdown 文档 **", " 份**", int(scale["docs_md"]) + 1),
        num_rule(A, "docs 份数明细", "（`docs/` 下 ", " 份 + 根目录 README",
                 int(scale["docs_md"])),
        num_rule(C, "P0 规模总行数", "规模：约 ", " 行源码（Python ", total_approx),
        num_rule(C, "规模段 Python", " 行源码（Python ", " + 前端 ", py_approx),
        num_rule(C, "口径清单总行数", "约 ", " 行源码（Python ", total_approx),
        num_rule(C, "全站端点", "5 个路由模块，全站 ", " 个端点", e),
        num_rule(C, "端点清单", "- ", " 个路由端点、", e),
        num_rule(C, "前端明细", "+ 前端 ", "）；", front),
        num_rule(C, "前端明细（顿号）", "+ 前端 ", "）、", front),
        num_rule(C, "P0 当前自检", "当前 ", " 项断言全通过", n),
        num_rule(C, "P4 影响面", "是否影响现有 ", " 项自检", n),
        num_rule(C, "P5 门禁链", "compileall）→ ", " 项自检 → 开发集评测", n),
        num_rule(C, "P2 复盘提问", "为什么 ", " 项自检没抓到", n),
        num_rule(C, "口径清单自检项", "、", " 项自检、约 ", n),
        num_rule(D, "规模总行数", "约 **", " 行源码**", total_approx),
        num_rule(D, "Python 明细", "（Python ", " + 前端 ", py_approx),
        num_rule(D, "前端明细", "+ 前端 ", "，不含文档", front),
        num_rule(D, "规模段端点", "当前规模：**", " 个路由端点**", e),
        num_rule(D, "端点能力", "| ", " 个路由端点，OpenAPI 自动生成 |", e),
        num_rule(D, "端点接口", "| ", " 个路由端点 | `docs/api.md`", e),
        num_rule(D, "自检项数", "**", " 项端到端自检全通过**", n),
        num_rule(D, "文档份数", "Markdown 文档 **", " 份**", int(scale["docs_md"]) + 1),
        num_rule(D, "docs 份数明细", "（`docs/` 下 ", " 份 + 根目录 README",
                 int(scale["docs_md"])),
        num_rule(Q, "需求验收", "、", " 项自动化自检与处理效率实测报告", n),
        num_rule(T, "执行结果", "结果 **", " 项全部通过，失败 0 项**", n),
        num_rule(T, "离线说明", "全部 ", " 项无需联网、无需大模型密钥", n),
        num_rule(T, "缺陷复盘现值", "现为 ", " 项）", n),
        num_rule(T, "F1 说明", "其正确性由 ", " 项自检中的 [13] 组", n),
        num_rule(T, "结论段", "**", " 项自检全部通过**", n),
        num_rule(T, "复现命令", "# 端到端自检（", " 项，离线可跑）", n),
        num_rule(G, "门禁阶段说明", '"服务层自检", [PY, "tests/test_smoke.py"], "',
                 " 项端到端断言", n),
        num_rule(H, "作战台提示词", "为什么 ", " 项自检没抓到", n),
        num_rule(P, "工程实现页副标题", "、", " 项自检，一周跑通全链路", n),
        num_rule(P, "工程实现页正文", "③ ", " 项自检里 27 项是这轮新增的", n),
        num_rule(P, "工程实现页表格", "构建门禁 + ", ' 项自检"', n),
        num_rule(P, "标题总行数", '"约 ', " 行源码、", total_approx),
        num_rule(P, "标题端点数", " 行源码、", " 个路由端点", e),
        num_rule(P, "架构页端点数", "FastAPI ", " 个路由端点 · Pydantic 校验", e),
        num_rule(P, "工程表格端点数", 'SQLAlchemy 模型", "', ' 个路由端点"]', e),
        num_rule(P, "工程页自检断言", "自检变红：", " 项断言不是摆设", n),
        (P, "指标卡自检数", r'"\d+\s*/\s*\d+",\s*"端到端自检',
         lambda g, v=str(n): '"' + v + ' / ' + v + '", "端到端自检'),
        num_rule(P, "工程文档份数", '"', ' 份 Markdown"],', int(scale["docs_md"]) + 1),
        # PPT 里「11 组变异」的四处口径：指标卡、工程表格、工程页结论各一处。
        # 之前只在 README / AGENTS / 测试报告里回灌，交付件漏了——门禁全绿、
        # 证据页跟着现场走，只有 PPT 还印着上一轮的组数，答辩时正好被翻到。
        # 注意同一页 1330 行是「11/11–11/13」的日期区间，所以匹配一律带上
        # 「组」或「组业务缺陷变异检出」这类语义后缀，绝不能用裸的 11/11。
        pair_rule(P, "指标卡变异组数", '"端到端自检", "', "/", " 组业务缺陷变异检出", md0, mx, width=1),
        num_rule(P, "工程表格变异组数", '"', ' 组变异全部检出"', mx, width=1),
        num_rule(P, "工程页变异结论", 'bullet(tf, "', " 组变异全部让自检变红", mx, width=1),
        num_rule(F, "代码生成规模", "项目现有约 ", " 行源码、", total_approx),
        num_rule(F, "代码生成端点", " 行源码、", " 个路由端点", e),
        num_rule(F, "问题修复自检", "补上回归用例，", " 项端到端自检脚本可一键复现", n),
        num_rule(F, "评测说明自检", "闸门拦下 25 个假字段。", " 项端到端自检覆盖录入去重", n),
        # 视图数与截图数：README 的 5 处 + 架构文档 1 处 + 界面规范 1 处
        num_rule(R, "视图数（能力表）", "| ", " 视图学生端闭环 + ", v, width=1),
        num_rule(R, "截图数（能力表）", " 视图学生端闭环 + ", " 张界面截图 |", s, width=1),
        num_rule(R, "视图数（目录树）", "单页应用（", " 视图骨架 + 线性图标 sprite）", v, width=1),
        # 目录树与命令示例两处文案相同，一条规则会同时命中两边，不要重复定义。
        num_rule(R, "截图数（目录树与命令）", "# 一键重生成 ", " 张界面截图", s, width=1),
        num_rule(R, "视图数（文档索引）", "设计变量 / ", " 视图 / 组件规范", v, width=1),
        num_rule(R, "截图数（文档索引）", "三级可信链路 / ", " 张截图清单", s, width=1),
        num_rule(R, "视图数（设计段）", "- **", " 视图学生端闭环**", v, width=1),
        num_rule(R, "截图数（设计段）", "- **", " 张界面截图**", s, width=1),
        num_rule(A, "视图数（表现层）", "style.css`）：", " 视图、三档响应式", v, width=1),
        num_rule("docs/ui_design.md", "截图数（界面规范）", "**", " 张截图已按当前界面重生成", s, width=1),
        # 下面这组是 2026-11 补的：视图从 7 增到 9、截图从 20 增到 24 之后，
        # 提示词文档 / 合规表 / 测试报告 / 界面规范 / 多端说明里的口径
        # 没有规则覆盖，全靠手改，漂了一整轮。凡是「文档里写死的视图数或
        # 截图数」都应当在这里有一条规则，否则同类漂移还会再发生一次。
        num_rule(C, "视图数（设计规范）", "仅用于 AI 语义；", " 个视图；", v, width=1),
        num_rule(C, "截图数（设计规范）", " 个视图；", " 张截图；", s, width=1),
        num_rule(C, "视图数（部署自检）", "/api/health、首页、", " 个视图切换", v, width=1),
        num_rule(C, "视图数（口径清单）", "）、", " 个视图、", v, width=1),
        num_rule(C, "截图数（口径清单）", " 个视图、", " 张截图；", s, width=1),
        num_rule(C, "视图数（响应式巡查）", "1. ", " 个视图在 1280", v, width=1),
        num_rule(C, "截图数（影响面）", "是否影响 ", " 张截图）", s, width=1),
        num_rule(C, "截图数（人工复核）", "任何视觉改动都要重新核对 ", " 张截图", s, width=1),
        num_rule(C, "截图数（收口阶段）", "开源检查 | ", " 张截图 + TODO", s, width=1),
        num_rule(C, "视图数（日程审查）", "审 ", " 视图五态、三档响应式", v, width=1),
        num_rule(C, "视图数（提示词样例）", "规范审 ", " 视图五态", v, width=1),
        num_rule(C, "截图数（日程核对）", "逐张核对 ", " 张截图与 PPT", s, width=1),
        num_rule(C, "截图数（目检）", "重拍后人工目检 ", " 张", s, width=1),
        num_rule(C, "截图数（重拍命令）", "# 重拍 ", " 张并逐张目检", s, width=1),
        num_rule(A, "视图数（表现层表）", "Design System（`app/static/css/style.css`）：", " 视图、三档响应式", v, width=1),
        num_rule(D, "视图数（界面与交互）", "紫色=AI、", " 视图学生端闭环", v, width=1),
        num_rule(D, "视图数（响应式表）", "| ", " 视图与三档响应式", v, width=1),
        # PPT 页数：从 23 扩到 24 时，门禁先报错（对），但文档里七八处「23 页」
        # 没有规则管（错），材料与交付件就对不上了。页数从 .pptx 现场数，
        # 「封面 + N 个汇报点 + 封底」里的 N 由页数派生，不再人肉同步。
        (C, "PPT 页数（固定页数说明）",
         re.compile(r"PPT 固定 \d+ 页（封面 \+ -?\d+ 个汇报点 \+ 封底）"),
         lambda m, pp=int(scale.get("ppt_pages") or 0):
             f"PPT 固定 {pp} 页（封面 + {pp - 2} 个汇报点 + 封底）"),
        num_rule(C, "PPT 页数（交付清单）", "/ ", " 页 PPT /", pp, width=1),
        num_rule(C, "PPT 页数（逐日排期）", "PPTX 与 PDF 均 ", " 页", pp, width=1),
        num_rule(C, "PPT 页数（校验命令注释）", "# 校验 ", " 页；", pp, width=1),
        num_rule(C_adv, "PPT 页数（页数约定）", "PPT 固定 ", " 页，", pp, width=1),
        num_rule(C_adv, "PPT 页数（构建与导出）", "退出码 0，", " 页", pp, width=1),
        (D, "PPT 页数（符合度表）",
         re.compile(r"当前 \d+ 页（封面 \+ -?\d+ 个汇报点 \+ 封底"),
         lambda m, pp=int(scale.get("ppt_pages") or 0):
             f"当前 {pp} 页（封面 + {pp - 2} 个汇报点 + 封底"),
        num_rule(D, "PPT 页数（超页说明）", "**PPT ", " 页而非建议的", pp, width=1),
        num_rule(D, "截图数（界面与交互）", "app/static/js/app.js` | ", " 张界面截图（", s, width=1),
        num_rule(D, "截图数（截图行）", "| ", " 张界面截图一键重生成", s, width=1),
        num_rule(T, "视图数（界面巡检）", "Playwright 实跑 ", " 视图切换", v, width=1),
        num_rule(T, "视图数（v1.5 巡检）", "**v1.5 全视图运行时巡检**（", " 视图切换", v, width=1),
        num_rule(T, "截图数（测试报告输出）", "共输出 **", " 张**", s, width=1),
        num_rule(T, "截图数（T5 用例）", "自动截图（", " 张）", s, width=1),
        num_rule("docs/codearts_prompts_advanced.md", "视图数（设计规范）", "仅 AI 语义；", " 个视图；", v, width=1),
        num_rule("docs/codearts_prompts_advanced.md", "截图数（设计规范）", " 个视图；", " 张截图；", s, width=1),
        num_rule("docs/codearts_prompts_advanced.md", "截图数（前置条件）", "`capture.py` 生成的 ", " 张截图已核对", s, width=1),
        num_rule("docs/codearts_prompts_advanced.md", "截图数（素材说明）", "docs/shot-*.png 是 ", " 张真实界面截图", s, width=1),
        num_rule("docs/codearts_prompts_advanced.md", "截图数（检查项）", "截图是否为 ", " 张", s, width=1),
        num_rule("docs/platform_delivery.md", "视图数（共用前端）", "看板、采集 ", " 个视图共用", v, width=1),
        num_rule("docs/ui_design.md", "视图数（页面清单）", "## 5. 页面清单（", " 个视图）", v, width=1),
        num_rule("docs/ui_design.md", "截图数（截图清单）", "## 10. 截图清单（", " 张", s, width=1),
        # ---- 变异组数（成对出现的地方用 pair_rule，避免「16 组 / 11 检」这种半新半旧）
        num_rule("README.md", "变异组数（脚本表）", "注入 ", " 组真实缺陷", mx, width=1),
        num_rule(".codeartsdoer/AGENTS.md", "变异组数（硬约束）", "主工程只读；", " 组缺陷必须全部", mx, width=1),
        num_rule(C_adv, "变异组数（阶段说明）", "静默缺陷审计、", " 组变异测试", mx, width=1),
        num_rule(T, "变异组数（T13 用例）", "临时副本注入 ", " 组真实业务缺陷", mx, width=1),
        num_rule(T, "变异组数（复现命令）", "# ", " 组业务缺陷变异测试", mx, width=1),
        pair_rule(T, "变异检出（T13 结论）", "修复后 ", "/", " 全部变红", md0, mx, width=1),
        pair_rule(T, "变异检出（收口段）", "变异测试仍 ", "/", " 检出", md0, mx, width=1),
        num_rule("tests/test_smoke.py", "变异组数（自检注释）", "不属于 ", " 组业务缺陷的检出对象", mx, width=1),
    ]


def path_of(rel: str) -> Path:
    return (ROOT.parent.parent / rel) if rel.startswith("申报材料/") else (ROOT / rel)


def apply_scale(verbose: bool = True, dry_run: bool = False) -> tuple[int, list[str]]:
    """返回 (有变更的文件数, 未命中规则列表)。"""
    if not METRICS_JSON.exists():
        return 0, ["docs/metrics.json 不存在，请先跑 python scripts/evidence.py --collect"]
    data = json.loads(METRICS_JSON.read_text(encoding="utf-8"))
    rules = build_rules(data["scale"], data["checks"])
    missing: list[str] = []
    changed = 0
    # 护栏：规则指向的文件必须在扫描名单里。少了这一条，「规则写了但永不执行」
    # 在 --check 里也是全绿——这正是 AGENTS.md / test_smoke.py 漂了一整轮才被发现的原因。
    for rel in sorted({r[0] for r in rules} - set(SCALE_TARGETS)):
        missing.append(f"{rel} :: 有回灌规则但不在 SCALE_TARGETS 名单内（规则不会执行）")
        if verbose:
            print(f"  ! {rel}: 有回灌规则但不在名单内，规则形同虚设")
    for rel in SCALE_TARGETS:
        path = path_of(rel)
        if not path.exists():
            # 交付件（申报材料/*.py）可能不在当前工作区副本里：如实报告缺口，
            # 但不要因为一份材料缺失就中断其余文档的回灌。
            missing.append(f"{rel} :: 文件不存在（已跳过）")
            if verbose:
                print(f"  {rel}: 文件不存在，已跳过")
            continue
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        original = text
        own = [r for r in rules if r[0] == rel]
        hit = 0
        # 门禁阶段数单独走一遍：逐行处理，历史叙述行不动（见 sync_gate_stages 注释）。
        if rel in STAGE_TARGETS:
            text, stage_n = sync_gate_stages(text, int(data["checks"]["gate_stages"]))
            if stage_n:
                hit += 1
                if verbose:
                    print(f"  {rel} :: 门禁阶段数 {stage_n} 处已同步")
        for _, name, pattern, repl in own:
            text, count = re.subn(pattern, repl, text)
            if count:
                hit += 1
                if count > 1 and verbose:
                    print(f"  ! {rel} :: {name} 同锚点 {count} 处，已全部同步")
            else:
                missing.append(f"{rel} :: {name}")
        if text != original:
            if dry_run:
                changed += 1
            else:
                try:
                    # 必须按原始字节写回：read_text/write_text 走的是「通用换行」模式，
                    # 写回时会把 \n 统一翻译成 os.linesep。于是纯 LF 的 tests/test_smoke.py
                    # 每次回灌都被整篇改成 CRLF——git diff 里 4969 行"改动"，真实内容只差两三行，
                    # 真正的口径改动就此淹没在噪声里，评审也没法看出这一版到底改了什么。
                    path.write_bytes(text.encode("utf-8"))
                    changed += 1
                except OSError as exc:
                    # 工作区外的交付件可能被只读挂载或权限限制：如实报告，不中断其余文件。
                    missing.append(f"{rel} :: 写入失败（{exc.strerror or exc}），已跳过")
        if verbose:
            tag = "（待更新）" if dry_run and text != original else ("（已更新）" if text != original else "")
            print(f"  {rel}: 命中 {hit}/{len(own)} 处{tag}")
    return changed, missing


def main() -> int:
    ap = argparse.ArgumentParser(description="按 docs/metrics.json 回灌工程规模口径")
    ap.add_argument("--check", action="store_true", help="只体检规则命中情况，不写文件")
    ap.add_argument("--collect", action="store_true",
                    help="现场重算规模并写回 docs/metrics.json（不跑自检 / 变异，项数保留原值）")
    args = ap.parse_args()

    if args.collect:
        data = json.loads(METRICS_JSON.read_text(encoding="utf-8"))
        data["scale"] = collect_scale()
        data["generated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        METRICS_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8")
        print(f"已重算规模：{data['scale']}")
        print("注意：自检项数与变异结果保留原值，需要更新时请跑 evidence.py --collect。")

    print("=== 规模口径回灌（数据源 docs/metrics.json） ===")
    changed, missing = apply_scale(dry_run=args.check)
    if missing:
        print("未命中的规则：")
        for item in missing:
            print("  -", item)
        return 1
    print(f"完成：全部规则命中，{changed} 个文件{'需要更新' if args.check else '已同步'}。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
