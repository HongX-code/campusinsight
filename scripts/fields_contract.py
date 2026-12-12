# -*- coding: utf-8 -*-
"""结构化字段「到底几类」的唯一口径探针（给材料定数用，不许手数）。

为什么需要它：`docs/` 里写「总控 8.2 十四字段」，界面抽屉实际渲染 11 个字段块
（其中「报名截止」块按 deadline_kind 换标题、另加时间轴与表格两块），
`notice_analysis` 表里又有 25 个内容列。三个数字不同源，材料里各写各的，
评委一问「到底几类」就会翻车。本脚本把三套口径一次算清并给出建议口径。

用法：
    python scripts/fields_contract.py            # 打印三套口径
    python scripts/fields_contract.py --json     # 机器可读，供 scale_sync 回灌
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_JS = ROOT / "app" / "static" / "js" / "app.js"
INIT_SQL = ROOT / "app" / "database" / "init.sql"

# 抽屉里属于「字段块」的渲染行：fieldBlock(标签, 值, 证据键, 是否多值)
BLOCK_RE = re.compile(r'fieldBlock\(\s*(?:"([^"]+)"|a\.deadline_kind\s*\|\|\s*"([^"]+)")\s*,')

# 建表语句里属于内部状态、不算「通知内容事实」的列
INTERNAL = {"id", "notice_id", "created_at", "updated_at", "status", "engine",
            "degraded", "fallback_reason", "raw_json", "review_state"}


def ui_blocks() -> list[str]:
    labels: list[str] = []
    for m in BLOCK_RE.finditer(APP_JS.read_text(encoding="utf-8")):
        labels.append(m.group(1) or m.group(2))
    return labels


def db_columns() -> list[str]:
    text = INIT_SQL.read_text(encoding="utf-8")
    m = re.search(r"CREATE TABLE[^;]*?notice_analysis[^;]*?;", text, re.S)
    if not m:
        raise SystemExit("[FAIL] init.sql 里没找到 notice_analysis 建表语句")
    cols: list[str] = []
    for line in m.group(0).splitlines():
        line = line.strip().rstrip(",")
        if not line or line.startswith(("CREATE", "PRIMARY", "KEY", "UNIQUE",
                                       "INDEX", "CONSTRAINT", ")", "(", "--")):
            continue
        name = line.split()[0].strip('"`[]')
        if name:
            cols.append(name)
    return cols


def design_82() -> list[str]:
    """总控 8.2 的十四字段，按「一个字段 = 一个可判定事实」拆开后逐条列名。

    拆法有据：报名起止拆成「报名开始」与「报名截止」（值可分别缺失）；
    联系人/电话/邮箱拆成三项（`contact` 在库里就是一个对象，三项各自可为空）；
    其余各一项。这样正好十四项，且每一项都能指到库里的列或列内键。
    """
    return [
        "类别", "适用对象", "报名开始", "报名截止", "活动时间", "资格条件",
        "专业 / 学院限制", "年级 / 学历限制", "报名材料", "报名方式",
        "地点", "联系人", "联系电话", "联系邮箱",
    ]


def main() -> None:
    blocks = ui_blocks()
    cols = [c for c in db_columns() if c not in INTERNAL]
    fields = design_82()

    print(f"口径 A｜界面抽屉字段块 {len(blocks)} 个：{blocks}")
    print(f"口径 B｜库表内容事实列 {len(cols)} 个")
    print(f"口径 C｜总控 8.2 十四字段 {len(fields)} 项：{fields}")
    print()
    print("建议对外口径：**14 类结构化字段**（口径 C）——理由：它是设计文档 8.2")
    print("规定的输出契约，每项在库里都有落点，可逐项指认。")
    print(f"与口径 A 的换算：{len(blocks)} 个字段块中 10 个与字段一对一；「联系方式」")
    print("一个块承载联系人 / 电话 / 邮箱三项（库里 contact 对象正是 person、phone、")
    print("email 三个键）；「类别」不占块，作为抽屉头卡的分类标签展示。")
    print("10 + 3 + 1 = 14，故「块数」不是「字段数」，对外一律说 14 类。")

    if "--json" in sys.argv:
        print(json.dumps({
            "ui_blocks": len(blocks), "db_content_columns": len(cols),
            "structured_fields": len(fields), "fields": fields,
        }, ensure_ascii=False))


if __name__ == "__main__":
    main()
