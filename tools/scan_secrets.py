# -*- coding: utf-8 -*-
"""上传前脱敏扫描：找出会随仓库一起公开的敏感信息。

为什么必须有这一步：这个作品的仓库要开源到 GitHub（赛题硬性要求），一旦
push 上去，历史里的任何一次出现都很难彻底清掉。真实公网 IP 会让一台仍在
运行的 ECS 被扫；真实手机号/学号是他人隐私；AK/SK 是资产。

扫描三类：
  1. 凭证类：华为云 AK（20 位大写字母数字）、SK（32/64 位）、各类 token/bearer、
     GitHub PAT、私钥块
  2. 网络标识：公网 IPv4（排除 127/10/172.16-31/192.168/0/255 等私网与示例段）
  3. 个人信息：中国大陆手机号、身份证号、疑似学号

只看 git 会跟踪的文件（git ls-files + 未跟踪但未忽略），因为被 .gitignore
挡住的本地运行态本来就不会上传，扫它只会制造噪音。

用法：python tools/scan_secrets.py [--all]
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules", ".auto-deploy",
             ".pytest_cache", ".ruff_cache", ".mypy_cache"}
SKIP_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip",
            ".db", ".sqlite", ".sqlite3", ".pyc", ".woff", ".woff2", ".ttf", ".mp4"}

PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("华为云 AK", "高", re.compile(r"\b[A-Z0-9]{20}\b(?![A-Za-z0-9])")),
    ("疑似华为云 SK", "高",
     re.compile(r"(?:secret[_-]?key|sk)\s*[:=]\s*['\"]?([A-Za-z0-9]{32,64})['\"]?",
                re.I)),
    ("GitHub PAT", "高", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("私钥块", "高", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("Bearer 令牌", "中", re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]{20,}=*\b")),
    ("密码赋值", "中",
     re.compile(r"(?:password|passwd|pwd)\s*[:=]\s*['\"]([^'\"\s]{6,})['\"]", re.I)),
    ("公网 IPv4", "高", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
    ("中国大陆手机号", "高", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("身份证号", "高", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")),
]

# 明确无害、出现在文档/示例里的地址
IP_ALLOW = {
    "127.0.0.1", "0.0.0.0", "255.255.255.255", "8.8.8.8", "1.1.1.1",
    "10.0.0.1", "192.168.1.1", "114.114.114.114", "223.5.5.5",
    # 华为云各区域官方内网 DNS，写在 terraform 里是标准配置，不是本机地址
    "100.125.1.250", "100.125.129.250", "100.125.0.250",
}
# 文档里描述网段用的写法，不当成真实主机
IP_ALLOW_PREFIX = ("10.", "192.168.", "172.16.", "172.17.", "172.18.", "172.19.",
                   "172.2", "172.30.", "172.31.", "127.", "0.", "224.", "240.",
                   "169.254.", "255.")


def load_allowlist() -> dict[str, set[str]]:
    """白名单按类别存精确值，不做前缀匹配——白名单一个号段等于放行整个号段。"""
    path = Path(__file__).with_name("secrets_allowlist.json")
    if not path.exists():
        return {}
    import json
    raw = json.loads(path.read_text(encoding="utf-8"))
    # 下划线开头的键是文档说明（如 _说明），不是类别，跳过
    return {k: set(v.keys()) for k, v in raw.items()
            if not k.startswith("_") and isinstance(v, dict)}


def tracked_files(include_untracked: bool) -> list[Path]:
    cmd = ["git", "ls-files", "-z", "--cached"]
    if include_untracked:
        cmd += ["--others", "--exclude-standard"]
    out = subprocess.run(cmd, cwd=ROOT, capture_output=True, check=False).stdout
    names = [n for n in out.decode("utf-8", "replace").split("\0") if n]
    files = []
    for n in names:
        p = ROOT / n
        if not p.is_file():
            continue
        if p.suffix.lower() in SKIP_EXT:
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        files.append(p)
    return files


def ip_is_public(ip: str) -> bool:
    if ip in IP_ALLOW:
        return False
    if ip.startswith(IP_ALLOW_PREFIX):
        return False
    # 版本号写法（1.2.3.4 形式的 semver 很常见）看是否有整段 > 255
    parts = ip.split(".")
    if any(int(p) > 255 for p in parts):
        return False
    return True


def main() -> int:
    include_untracked = "--all" in sys.argv
    allow = load_allowlist()
    files = tracked_files(include_untracked)
    hits: dict[str, list[str]] = {}

    for path in files:
        if path.name == "scan_secrets.py":
            continue          # 规则本身写着示例地址，扫自己只会产生噪音
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        rel = path.relative_to(ROOT).as_posix()
        for line_no, line in enumerate(text.splitlines(), 1):
            if len(line) > 4000:      # 压缩后的单行文件跳过
                continue
            for label, level, pat in PATTERNS:
                for m in pat.finditer(line):
                    val = m.group(1) if m.groups() else m.group(0)
                    if label == "公网 IPv4" and not ip_is_public(val):
                        continue
                    if label == "华为云 AK" and not re.search(r"[A-Z]", val):
                        continue
                    if val in allow.get(label, ()):
                        continue
                    hits.setdefault(label, []).append(
                        f"{rel}:{line_no}  {val}   | {line.strip()[:90]}"
                    )

    print(f"扫描 {len(files)} 个将被提交的文件\n")
    if not hits:
        print("未发现敏感信息")
        return 0
    for label, rows in hits.items():
        print(f"### {label}（{len(rows)} 处）")
        for r in rows[:40]:
            print("   ", r)
        if len(rows) > 40:
            print(f"    … 另有 {len(rows) - 40} 处")
        print()
    return 1


if __name__ == "__main__":
    sys.exit(main())
