# -*- coding: utf-8 -*-
"""校验 app/database/init.sql 与 SQLAlchemy ORM 的表结构是否一致。

背景：init.sql 的注释写着「与 ORM 完全一致的表结构」，但它曾经只建了 4 张表，
而 models.py 有 9 张——照着 init.sql 在 RDS 上建库，微信绑定、订阅消息、
冲突治理、浏览足迹、办理清单这五块会直接报「表不存在」。这类缺口靠人眼
比对两个文件一定会漏，所以做成脚本放进自检。

检查三件事：
  1. 表名集合完全一致（两边都不能多、不能少）
  2. 每张表的列名集合完全一致
  3. 列类型大致对应（INT / VARCHAR(n) / TEXT / DATETIME / FLOAT / TINYINT）

用法：python tools/check_schema.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SQL_FILE = ROOT / "app" / "database" / "init.sql"
MODEL_FILE = ROOT / "app" / "database" / "models.py"

CREATE = re.compile(r"CREATE TABLE IF NOT EXISTS `(\w+)`\s*\((.*?)\n\)\s*ENGINE", re.S)
COLUMN = re.compile(r"^\s*`(\w+)`\s+([A-Za-z]+(?:\(\d+(?:,\d+)?\))?)", re.M)
CONSTRAINT_HEAD = re.compile(
    r"^\s*(PRIMARY KEY|UNIQUE KEY|KEY|CONSTRAINT|INDEX)\b", re.I
)


def parse_sql(text: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for name, body in CREATE.findall(text):
        cols: dict[str, str] = {}
        for line in body.splitlines():
            if CONSTRAINT_HEAD.match(line):
                continue
            m = COLUMN.match(line)
            if m:
                cols[m.group(1)] = m.group(2).upper()
        out[name] = cols
    return out


def parse_orm(text: str) -> dict[str, dict[str, str]]:
    """从 models.py 里读 __tablename__ 与 mapped_column(...) 的类型。

    注意 mapped_column 的实参常常跨行（类型在第一行、comment 在第二行），
    所以先把整个 class 块的续行折叠成一行再匹配，否则会漏掉一大半列。
    """
    tables: dict[str, dict[str, str]] = {}
    blocks = re.split(r"\nclass ", text)
    for blk in blocks:
        t = re.search(r'__tablename__\s*=\s*"(\w+)"', blk)
        if not t:
            continue
        # 折叠续行：行尾没有逗号闭合就与下一行拼接
        flat = re.sub(r"\(\s*\n\s*", "(", blk)
        flat = re.sub(r",\s*\n\s+", ", ", flat)
        cols: dict[str, str] = {}
        for m in re.finditer(
            r"^[ ]{4}(\w+):\s*Mapped\[[^\]]+\]\s*=\s*mapped_column\((.*)$",
            flat,
            re.M,
        ):
            name, args = m.group(1), m.group(2)
            if "primary_key=True" in args:
                cols[name] = "INT"
            elif "String(" in args:
                cols[name] = "VARCHAR"
            elif "Text" in args:
                cols[name] = "TEXT"
            elif "DateTime" in args:
                cols[name] = "DATETIME"
            elif "Float" in args:
                cols[name] = "FLOAT"
            elif "Boolean" in args:
                cols[name] = "TINYINT"
            elif "Integer" in args:
                cols[name] = "INT"
            else:
                cols[name] = "?"
        tables[t.group(1)] = cols
    return tables


def compatible(sql_type: str, orm_type: str) -> bool:
    if orm_type == "?":
        return True
    if orm_type == "INT":
        return sql_type.startswith(("INT", "BIGINT", "SMALLINT"))
    if orm_type == "VARCHAR":
        return sql_type.startswith(("VARCHAR", "CHAR"))
    if orm_type == "TEXT":
        # TEXT / MEDIUMTEXT / LONGTEXT 都在同一个语义档：不定长文本
        return sql_type.endswith("TEXT")
    return sql_type.startswith(orm_type)


def main() -> int:
    sql = parse_sql(SQL_FILE.read_text(encoding="utf-8"))
    orm = parse_orm(MODEL_FILE.read_text(encoding="utf-8"))

    problems: list[str] = []

    only_sql = sorted(set(sql) - set(orm))
    only_orm = sorted(set(orm) - set(sql))
    if only_orm:
        problems.append(f"init.sql 缺表：{only_orm}")
    if only_sql:
        problems.append(f"init.sql 多表：{only_sql}")

    for name in sorted(set(sql) & set(orm)):
        missing = sorted(set(orm[name]) - set(sql[name]))
        extra = sorted(set(sql[name]) - set(orm[name]))
        if missing:
            problems.append(f"{name} 缺列：{missing}")
        if extra:
            problems.append(f"{name} 多列：{extra}")
        for col in sorted(set(sql[name]) & set(orm[name])):
            if not compatible(sql[name][col], orm[name][col]):
                problems.append(
                    f"{name}.{col} 类型不符：SQL={sql[name][col]} ORM={orm[name][col]}"
                )

    print(f"SQL 表 {len(sql)} 张 / ORM 表 {len(orm)} 张")
    if problems:
        print(f"\n发现 {len(problems)} 处不一致：")
        for p in problems:
            print(" -", p)
        return 1
    print("表名、列名、列类型：全部一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
