"""内容清洗：网页正文抽取、导航噪声剔除、段落重组。"""
from __future__ import annotations

import re

from app.services.textutil import normalize_text

# 常见导航 / 版权 / 交互噪声
NOISE_PATTERNS = [
    r"^(首页|上一页|下一页|返回|打印|关闭|分享到|字体[:：]|收藏|更多)$",
    r"^(版权所有|Copyright|技术支持|地址[:：]|邮编[:：]|电话[:：])",
    r"^(浏览次数|点击量|阅读量|责任编辑)[:：]?\s*\d*",
    r"^(上一篇|下一篇)[:：]",
    r"^\s*[<>\-—_=·]{3,}\s*$",
]
_NOISE_RE = [re.compile(p) for p in NOISE_PATTERNS]

# 章节标题：一、 / （二） / 3. / 第四条
HEADING_RE = re.compile(r"^[（(]?[一二三四五六七八九十]+[、.）)]|^\d+[、.）)]|^第[一二三四五六七八九十]+[章节条款]")


# 表格行用 U+001F 分隔单元格（见 services/tables.py 与 collector._table_to_text）。
# 这类行必须原样保留：它们不是自然语言段落，任何「短行与下一行合并」「噪声行丢弃」
# 的处理都会改变列数，而列数一旦变了，整张表的列语义就全错位。
CELL_SEP = "\x1f"


def clean_text(raw: str) -> str:
    """逐行清洗：丢弃导航行、超短行与重复空行。"""
    text = normalize_text(raw)
    kept: list[str] = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            if kept and kept[-1] != "":
                kept.append("")
            continue
        if CELL_SEP in line:
            # 表格行：跳过全部启发式清洗，只保留结构
            kept.append(line)
            continue
        if len(line) <= 2 and not re.search(r"[\u4e00-\u9fa5]", line):
            continue
        if any(rx.search(line) for rx in _NOISE_RE):
            continue
        kept.append(line)
    # 合并"正文被拆成多行"的情况：短行且不是章节标题时与下一行拼接
    merged: list[str] = []
    for line in kept:
        prev = merged[-1] if merged else ""
        if (
            prev
            and CELL_SEP not in prev
            and CELL_SEP not in line
            and len(prev) < 12
            and not prev.endswith(("。", "：", ":", "！", "？"))
            and not HEADING_RE.match(prev)
            # 下一行本身是小标题时绝不能并进来。只判上一行是不够的：
            # 「二、活动地点 / 南湖校区副田径场 / 三、活动对象」里
            # 上一行「南湖校区副田径场」只有 8 个字、不以句号结尾、也不是标题，
            # 于是它被并进下一行，地点字段直接变成
            # 「南湖校区副田径场三、活动对象」——把下一个章节名当地点的一部分。
            # 真正的知识：短行后面若是小标题，短行是一个完整的取值，不是被拆断的句子。
            and not HEADING_RE.match(line)
        ):
            merged[-1] = prev + line
        else:
            merged.append(line)
    out = "\n".join(merged).strip()
    return re.sub(r"\n{3,}", "\n\n", out)


def split_title_body(article_text: str, fallback_title: str = "") -> tuple[str, str]:
    """网页正文首行通常就是标题，其余为正文。"""
    lines = [ln for ln in article_text.split("\n") if ln.strip()]
    if not lines:
        return fallback_title, ""
    if fallback_title and len(lines) > 1:
        return fallback_title.strip(), "\n".join(lines[1:]).strip()
    first = lines[0].strip()
    if len(first) <= 60 and len(lines) > 1:
        return first, "\n".join(lines[1:]).strip()
    return fallback_title or first[:40], article_text
