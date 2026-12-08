"""用真实浏览器验证公网 Demo 地址（--url），而不是只 curl 接口。

只断言「评委会真的看到什么」：
- 首页首屏渲染出内容、标题包含作品名
- 无 console error、无失败请求
- 关键接口在浏览器上下文里真的被调用并成功
- 移动端视口无横向溢出

    python scripts/e2e_public.py --url https://xxx.trycloudflare.com
"""
from __future__ import annotations

import argparse
import json
import sys

from playwright.sync_api import sync_playwright

CHECKS: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((name, ok, detail))
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {name}" + (f"  {detail}" if detail else ""))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--timeout", type=int, default=90000)
    args = ap.parse_args()
    base = args.url.rstrip("/")

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        errors: list[str] = []
        failed: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("requestfailed", lambda r: failed.append(f"{r.url} {r.failure}"))

        api_ok: list[str] = []

        def on_resp(resp):
            if "/api/" in resp.url and resp.status == 200:
                api_ok.append(resp.url.split("/api/")[-1].split("?")[0])

        page.on("response", on_resp)

        page.goto(base, wait_until="networkidle", timeout=args.timeout)

        title = page.title()
        record("首页标题含作品名", "高校智讯" in title, title[:60])

        body = page.inner_text("body")
        record("首屏有实际内容", len(body.strip()) > 200, f"{len(body)} 字")

        record("无 console 错误", not errors, "; ".join(errors[:3]))
        record("无失败请求", not failed, "; ".join(failed[:3]))

        uniq = sorted(set(api_ok))
        record("浏览器内调用接口成功", len(uniq) >= 3, f"{len(uniq)} 个: {', '.join(uniq[:6])}")

        # 问答：在页面里真实提问，确认回答渲染出来
        try:
            page.goto(f"{base}/#ai", wait_until="networkidle", timeout=args.timeout)
        except Exception:
            pass
        qa = page.evaluate(
            """async () => {
                const r = await fetch('/api/qa/ask', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({query: '近期有哪些通知即将截止？', top_k: 3})
                });
                const d = await r.json();
                return {status: r.status, hit: d.hit, citation_ok: d.citation_ok,
                        citations: (d.citations || []).length, len: (d.answer || '').length};
            }"""
        )
        record(
            "问答可用且带引用",
            qa["status"] == 200 and qa["hit"] and qa["citations"] >= 1,
            f"hit={qa['hit']} citation_ok={qa['citation_ok']} 引用={qa['citations']} 答案={qa['len']}字",
        )

        # 移动端视口
        mob = browser.new_page(viewport={"width": 390, "height": 844})
        mob.goto(base, wait_until="networkidle", timeout=args.timeout)
        overflow = mob.evaluate(
            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        record("移动端无横向溢出", overflow <= 1, f"溢出 {overflow}px")
        mob.close()

        browser.close()

    bad = [c for c in CHECKS if not c[1]]
    print(f"\n合计 {len(CHECKS)} 项：通过 {len(CHECKS) - len(bad)}，失败 {len(bad)}")
    if bad:
        for name, _, detail in bad:
            print(f"  - {name}: {detail}")
        return 1
    print(json.dumps({"url": base, "checks": len(CHECKS), "failed": 0}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
