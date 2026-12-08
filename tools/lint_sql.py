# -*- coding: utf-8 -*-
"""init.sql 的静态体检：不连数据库也能发现结构性错误。

为什么不直接用 MySQL 跑一遍：评审/CI 机器上不一定有 MySQL 服务；
而 init.sql 最容易出的错是结构性的（括号不配平、缺主键、外键指向不存在的表、
反引号不配对），这些纯文本分析就能查出来，且秒级返回。

真正需要连库验证的是字符集、索引与类型兼容性，那是 RDS 开通后的事。

用法：python tools/lint_sql.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SQL_FILE = ROOT / "app" / "database" / "init.sql"

TABLE = re.compile(r"CREATE TABLE IF NOT EXISTS `(\w+)` \((.*?)\n\)\s*ENGINE", re.S)
FK = re.compile(r"FOREIGN KEY \(`(\w+)`\) REFERENCES `(\w+)`")


def strip_comments(text: str) -> str:
    return "\n".join(
        line for line in text.splitlines() if not line.strip().startswith("--")
    )


def main() -> int:
    raw = SQL_FILE.read_text(encoding="utf-8")
    body = strip_comments(raw)
    problems: list[str] = []

    if body.count("(") != body.count(")"):
        problems.append(f"括号不配平：( {body.count('(')} / ) {body.count(')')}")
    if body.count("`") % 2:
        problems.append(f"反引号不成对：共 {body.count('`')} 个")

    tables = {m.group(1): m.group(2) for m in TABLE.finditer(body)}
    print(f"解析到 {len(tables)} 张表")

    for name, cols in tables.items():
        if "PRIMARY KEY" not in cols:
            problems.append(f"{name}: 缺主键")
        # 自增列必须是主键或唯一键，否则 MySQL 建表直接报错
        if "AUTO_INCREMENT" in cols and "PRIMARY KEY" not in cols:
            problems.append(f"{name}: AUTO_INCREMENT 但无主键")

        for col, ref in FK.findall(cols):
            if ref not in tables:
                problems.append(f"{name}.{col} 外键指向不存在的表 `{ref}`")
            elif ref == name:
                problems.append(f"{name}.{col} 自引用外键（需确认是否为设计意图）")

        # 列名重复会让建表失败
        seen: set[str] = set()
        for line in cols.splitlines():
            m = re.match(r"\s*`(\w+)`", line)
            if m:
                if m.group(1) in seen:
                    problems.append(f"{name}: 列 `{m.group(1)}` 重复定义")
                seen.add(m.group(1))

        # VARCHAR(0) / 空括号这类明显笔误
        for m in re.finditer(r"\b(\w+)\s*\(\s*\)", cols):
            problems.append(f"{name}: `{m.group(1)}` 括号内为空")

    print("\n".join(f"  - {p}" for p in problems) if problems else "\n结构检查通过")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
