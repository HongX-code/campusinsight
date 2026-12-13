# -*- coding: utf-8 -*-
"""接口并发压测（本机单进程）——把「能跑」量成「多快、稳不稳」。

为什么要有这个脚本
------------------
交付材料里最容易写成空话的一句是「响应快」。字段 F1 衡量抽得准不准，
端到端评测衡量首屏推得对不对，但两者都不说「一次请求要等多久」。
所以这里单独量接口层：起一个真实的 uvicorn 进程（不是 ASGI 内存调用，
否则会把网络栈与序列化的开销漏掉），用固定并发打几轮，输出 p50 / p95 / p99
与每秒请求数。

口径边界（必须和数字一起说，否则就是把实验室数字当生产数字）
----------------------------------------------------------
1. 本机、单进程、SQLite、规则引擎，无 Redis、无反向代理、无 TLS。
   它衡量的是**应用代码路径**的成本，不是云上并发能力。
   云上（ECS + RDS + 带宽 + 安全组）的并发结论只能在云上压，属
   docs/metrics.json 的 B2 边界，本脚本不替代它。
2. 打之前先预热固定轮次并丢弃，避免把「首次导入模块 / 建表 / 首次查询」
   的冷启动成本算进稳态延迟——那是启动耗时，不是接口耗时。
3. 断言只设宽松上限（p95 ≤ 1500ms、错误数 = 0）。压测在负载波动的机器上
   天然会抖，卡死阈值会让门禁变成掷骰子；真正的价值是**趋势**，
   所以数字进 docs/metrics.json 现场采集，不手写进文档。

用法：
    python scripts/loadtest.py               # 文本报表
    python scripts/loadtest.py --json        # 单行 JSON（给 evidence.py 采集）
    python scripts/loadtest.py --check       # 不达标时退出码 1（给 ci_gate.py 用）
    python scripts/loadtest.py --write-doc   # 把结果写进 docs/benchmark.md 第 6 节
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import httpx
except ImportError:  # pragma: no cover
    print("[SKIP] 未安装 httpx，无法压测")
    raise SystemExit(0)

# (方法, 路径, 请求体) —— 按首页真实调用分布挑：列表 + 推荐 + 日程 + 统计 + 问答。
# 推荐与日程必须带一个**真实存在**的用户 id：早先这里把 id 写死成 1，
# 在空库或换了演示数据的环境里整段 404，200 次请求报 80 个错误——那是数据
# 问题，不是接口慢，却会把门禁判红。所以用户 id 现场解析，见 resolve_user()。
def endpoints_for(user_id: int) -> list[tuple[str, str, dict | None]]:
    return [
        ("GET", "/api/notices?limit=6", None),
        ("GET", f"/api/users/{user_id}/recommendations", None),
        ("GET", f"/api/users/{user_id}/agenda", None),
        ("GET", "/api/dashboard/stats", None),
        ("POST", "/api/qa/ask", {"query": "国家奖学金什么时候截止，需要什么材料", "top_k": 3}),
    ]

CONCURRENCY = 8
ROUNDS = 40          # 每个端点 40 次，5 个端点共 200 次
WARMUP = 8
P95_LIMIT_MS = 1500.0
HEALTH_TIMEOUT = 40.0


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_health(base: str, proc: subprocess.Popen) -> bool:
    deadline = time.time() + HEALTH_TIMEOUT
    opener = httpx.Client(timeout=2.0, trust_env=False)
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        try:
            r = opener.get(base + "/api/health")
            if r.status_code == 200 and r.json().get("status") == "ok":
                return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return ordered[idx]


async def hammer(client: httpx.AsyncClient, base: str, method: str, path: str,
                 body, rounds: int, sem: asyncio.Semaphore):
    lat: list[float] = []
    errors = 0

    async def one() -> None:
        nonlocal errors
        async with sem:
            t0 = time.perf_counter()
            try:
                if method == "GET":
                    r = await client.get(base + path)
                else:
                    r = await client.post(base + path, json=body)
                if r.status_code >= 400:
                    errors += 1
            except Exception:
                errors += 1
            lat.append((time.perf_counter() - t0) * 1000.0)

    await asyncio.gather(*[one() for _ in range(rounds)])
    return lat, errors


async def resolve_user(client: httpx.AsyncClient, base: str) -> int | None:
    """取一个真实存在的用户 id；空库返回 None（由调用方决定是否补样例）。"""
    try:
        r = await client.get(base + "/api/users")
        if r.status_code == 200:
            rows = r.json()
            if isinstance(rows, dict):
                rows = rows.get("items") or []
            for row in rows or []:
                if isinstance(row, dict) and row.get("id") is not None:
                    return int(row["id"])
    except Exception:                                                # noqa: BLE001
        pass
    return None


def ensure_demo_data() -> str:
    """空库时按项目自带样例补一次演示数据（幂等），否则压测全是 404。"""
    try:
        subprocess.run([sys.executable, "scripts/init_db.py"], cwd=str(ROOT),
                       capture_output=True, timeout=180)
        out = subprocess.run([sys.executable, "scripts/import_samples.py"], cwd=str(ROOT),
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=300)
        tail = [ln for ln in (out.stdout or "").splitlines() if ln.strip()]
        return tail[-1].strip() if tail else "已导入演示数据"
    except Exception as exc:                                         # noqa: BLE001
        return f"导入失败：{type(exc).__name__}"


async def run(base: str) -> dict:
    sem = asyncio.Semaphore(CONCURRENCY)
    limits = httpx.Limits(max_connections=CONCURRENCY, max_keepalive_connections=CONCURRENCY)
    async with httpx.AsyncClient(timeout=20.0, limits=limits, trust_env=False) as client:
        user_id = await resolve_user(client, base)
        seeded = ""
        if user_id is None:
            seeded = ensure_demo_data()
            user_id = await resolve_user(client, base)
        if user_id is None:
            return {"concurrency": CONCURRENCY, "rounds_per_endpoint": ROUNDS,
                    "endpoints": [], "errors_total": -1,
                    "error": "数据库没有用户：先 python scripts/init_db.py && python scripts/import_samples.py"}
        endpoints = endpoints_for(user_id)

        # 预热：丢弃，只为把冷启动成本排除在稳态之外
        for method, path, body in endpoints:
            await hammer(client, base, method, path, body, WARMUP, sem)

        detail = []
        total_errors = 0
        for method, path, body in endpoints:
            lat, err = await hammer(client, base, method, path, body, ROUNDS, sem)
            total_errors += err
            detail.append({
                "endpoint": f"{method} {path}",
                "n": len(lat),
                "errors": err,
                "p50_ms": round(statistics.median(lat), 1) if lat else 0.0,
                "p95_ms": round(pct(lat, 0.95), 1),
                "p99_ms": round(pct(lat, 0.99), 1),
                "max_ms": round(max(lat), 1) if lat else 0.0,
            })
    return {"concurrency": CONCURRENCY, "rounds_per_endpoint": ROUNDS,
            "endpoints": detail, "errors_total": total_errors, "seeded": seeded}


def summarize(res: dict) -> dict:
    if not res["endpoints"]:
        return {"concurrency": res["concurrency"], "requests": 0, "errors": -1,
                "p50_ms": 0.0, "p95_ms": 0.0, "slowest": "—", "ok": False,
                "error": res.get("error") or "没有可压测的端点"}
    all_p95 = [e["p95_ms"] for e in res["endpoints"]]
    all_p50 = [e["p50_ms"] for e in res["endpoints"]]
    requests = sum(e["n"] for e in res["endpoints"])
    return {
        "concurrency": res["concurrency"],
        "requests": requests,
        "errors": res["errors_total"],
        "p50_ms": round(statistics.median(all_p50), 1),
        "p95_ms": round(max(all_p95), 1),          # 取最慢端点的 p95，报最差不要报平均
        "slowest": max(res["endpoints"], key=lambda e: e["p95_ms"])["endpoint"],
        "ok": res["errors_total"] == 0 and max(all_p95) <= P95_LIMIT_MS,
    }


BEGIN = "<!-- LOADTEST:BEGIN 由 scripts/loadtest.py --write-doc 生成，勿手改 -->"
END = "<!-- LOADTEST:END -->"


def doc_section(res: dict, s: dict) -> str:
    rows = "\n".join(
        f"| {e['endpoint']} | {e['p50_ms']:.1f} | {e['p95_ms']:.1f} | {e['p99_ms']:.1f} | {e['errors']} |"
        for e in res["endpoints"]
    )
    return "\n".join([
        BEGIN,
        "",
        "## 6. 接口并发压测（真实 uvicorn 进程）",
        "",
        "第 4 节用 TestClient 走的是进程内调用，不含网络与序列化开销。本节另起一个真实",
        "uvicorn 进程，用固定并发打稳态请求，量的是「一次请求多久回来」。",
        "",
        "| 项 | 值 |",
        "| --- | --- |",
        f"| 并发连接 | {res['concurrency']} |",
        f"| 请求总数 | {s['requests']}（每端点 {res['rounds_per_endpoint']} 次，另预热丢弃） |",
        f"| 总耗时 | {s['elapsed_s']} s |",
        f"| 错误数 | {s['errors']} |",
        f"| 最慢端点 | {s['slowest']} |",
        f"| 最慢端点 P95 | {s['p95_ms']:.1f} ms |",
        "",
        "| 端点 | P50 (ms) | P95 (ms) | P99 (ms) | 错误 |",
        "| --- | --- | --- | --- | --- |",
        rows,
        "",
        "> 口径：本机单机、单进程 uvicorn、SQLite、规则引擎，无 Redis / 反向代理 / TLS。",
        "> 它衡量应用代码路径的成本，**不是云上并发容量**——云上并发需在 ECS + RDS 规格下另压，",
        "> 属 `docs/metrics.json` 的边界项。预热轮次已从结果中剔除，避免把冷启动算成接口耗时。",
        "",
        END,
        "",
    ])


def write_doc(res: dict, s: dict) -> str:
    """幂等地重写 benchmark.md 的第 6 节：有标记就换段，没有就追加。"""
    path = ROOT / "docs" / "benchmark.md"
    text = path.read_text(encoding="utf-8") if path.exists() else "# 处理效率实测报告\n"
    block = doc_section(res, s)
    if BEGIN in text and END in text:
        head, rest = text.split(BEGIN, 1)
        _, tail = rest.split(END, 1)
        text = head + block + tail.lstrip("\n")
    else:
        text = text.rstrip("\n") + "\n\n" + block
    path.write_bytes(text.encode("utf-8"))
    return path.relative_to(ROOT).as_posix()


def main() -> int:
    global ROUNDS, CONCURRENCY
    ap = argparse.ArgumentParser(description="接口并发压测")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--write-doc", action="store_true")
    ap.add_argument("--rounds", type=int, default=ROUNDS)
    ap.add_argument("--concurrency", type=int, default=CONCURRENCY)
    args = ap.parse_args()

    ROUNDS, CONCURRENCY = args.rounds, args.concurrency

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ)
    env.setdefault("APP_HOST", "127.0.0.1")
    env.setdefault("APP_PORT", str(port))
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        if not wait_health(base, proc):
            msg = {"ok": False, "error": "服务未在超时内就绪"}
            print(json.dumps(msg, ensure_ascii=False) if args.json else f"[FAIL] {msg['error']}")
            return 1
        started = time.perf_counter()
        res = asyncio.run(run(base))
        elapsed = time.perf_counter() - started
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()

    s = summarize(res)
    s["elapsed_s"] = round(elapsed, 2)
    if res.get("seeded"):
        s["seeded"] = res["seeded"]

    if s.get("error"):
        if args.json:
            print(json.dumps(s, ensure_ascii=False))
        else:
            print(f"[FAIL] {s['error']}")
        return 1

    if args.write_doc:
        rel = write_doc(res, s)
        print(f"[OK] 已写入 {rel} 第 6 节")

    if args.json:
        print(json.dumps(s, ensure_ascii=False))
    else:
        print("=== 接口并发压测（本机单进程 · SQLite · 规则引擎）===")
        print(f"  并发 {s['concurrency']} · 共 {s['requests']} 次请求 · 用时 {s['elapsed_s']}s")
        print(f"  {'端点':<38}{'p50':>8}{'p95':>8}{'p99':>8}{'max':>8}  错误")
        for e in res["endpoints"]:
            print(f"  {e['endpoint']:<38}{e['p50_ms']:>8.1f}{e['p95_ms']:>8.1f}"
                  f"{e['p99_ms']:>8.1f}{e['max_ms']:>8.1f}  {e['errors']}")
        print(f"\n  最慢端点 {s['slowest']} 的 p95 = {s['p95_ms']}ms（阈值 {P95_LIMIT_MS:.0f}ms）")
        print("  说明：本机单进程结果，只代表应用代码路径成本；"
              "云上并发需在 ECS+RDS 上另压（见 docs/metrics.json B2）。")
        print(f"  结论：{'通过' if s['ok'] else '未通过'}")

    if args.check:
        return 0 if s["ok"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
