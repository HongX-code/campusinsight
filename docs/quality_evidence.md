# 高校智讯 · 质量证据报告

> 现场采集时间：**2026-12-13 17:35:54**（Python 3.12）　|　数据来源：`docs/metrics.json`　|　复现：`python scripts/evidence.py --collect`

本报告中的数字全部来自本次现场执行的退出码与标准输出，不引用历史结论；未验证事项在文末单独列出，不计入已验证范围。

## 1. 验证概览

| 指标 | 现场结果 | 证据 |
| --- | --- | --- |
| 端到端自检 | 373 项通过 / 0 失败 | E1 |
| 自检变异检出率 | 16/16 | E2 |
| 构建门禁 | 13/13 阶段 | E3 |
| 交付件体检 | 49 项 / 失败 0 / 跳过 0 | E4 |
| 提示词 / 提交骨架 | 11 份 / 18 文件 | E5、E6 |
| 本地 HTTP 端点 | 0/8 返回 200 | E9 |

**变异测试为什么重要**：「N 项全通过」只能说明断言没报错，不能说明断言有效。E2 在临时副本里注入真实业务缺陷（日期容错放宽、规则校验恒通过、top_k 不透传、去重指纹失效、自检框架恒真化等），每组都必须让自检变红。本次 16/16 全部检出，E1 的项数才具备可信度。

## 2. 证据清单

| 编号 | 证据 | 复现命令 | 退出码 | 关键结果 | 层级 |
| --- | --- | --- | --- | --- | --- |
| E1 | 端到端业务自检 | `python tests/test_smoke.py` | 0 | 373 项通过 / 0 失败 | L1 |
| E2 | 自检变异检出率 | `python scripts/mutation_audit.py --json` | 0 | 16/16 组缺陷被检出 | L3 |
| E2b | 端到端推荐质量 | `python scripts/eval_e2e.py --json` | 0 | 5 个画像 recall@5 0.920 / 过期 0 条 | L2 |
| E2c | 接口并发时延 | `python scripts/loadtest.py --json --write-doc` | 0 | 200 次请求 p50 142.4ms / p95 306.5ms / 错误 0 | L2 |
| E3 | 构建与质量门禁 | `python scripts/ci_gate.py` | 0 | 13/13 阶段 | L1 |
| E4 | 交付件口径体检 | `python scripts/codearts_tools.py verify --strict` | 0 | 49 项 / 失败 0 / 跳过 0 | L2 |
| E5 | 提示词单一数据源 | `python scripts/codearts_tools.py split --check` | 0 | 11 份逐字一致 | L2 |
| E6 | 提交骨架完整性 | `python scripts/codearts_tools.py bootstrap --check` | 0 | 18 个文件齐全 | L2 |
| E7 | 实测指标回灌 | `python scripts/sync_metrics.py` | 0 | 共同步 14 处 | L2 |
| E8 | 启动前环境体检 | `python run.py --check` | 0 | 通过 | L1 |
| E9 | 本地 HTTP 端点巡检 | `python run.py 后逐路径 HTTP GET` | -1 | 服务未运行（离线可跳过） | L1 |

三层证据：**L1 可复现**（命令 + 退出码，任何人可重跑）、**L2 可追溯**（产出与提示词 / 数据源一一对上）、**L3 可核验**（用反向缺陷验证检查本身没失效）。

## 3. 工程规模（现场统计）

| 项目 | 行数 / 数量 |
| --- | --- |
| Python（app + scripts + tests） | 21184 行 |
| 前端（HTML 648 / JS 2795 / CSS 1837） | 5280 行 |
| 合计 | 26464 行 |
| 路由端点 | 53 个 |
| Markdown 文档 | docs 下 21 份 + 根目录 README |
| 界面截图 / 视图 | 24 张 / 9 个 |

材料中的「约 N 行」是上述精确值按百位取整的概数；精确值、自检项数与端点数由 `scripts/scale_sync.py` 从 `docs/metrics.json` 自动回灌，避免人工同步漂移。

## 4. 未覆盖边界（不计入已验证）

- 华为云 RDS for MySQL / DCS for Redis / MaaS 的真实开通与连通（当前仅 ECS/EIP/VPC 已部署，运行态为 SQLite + 规则引擎；Terraform 定义与代码适配已就绪但实测待补）
- 域名访问与云上并发容量（本机单进程压测已做，见 docs/benchmark.md 第 6 节；ECS 公网 IP 访问已验证；域名、云上 RDS 规格下的并发上限未做）
- CodeArts 客户端会话导出与七类编号过程截图（当前有 auto-deploy 真实排错记录与云上截图，但非客户端会话导出，仍属待补齐）
- 人工阅读对照实验（因此材料不写任何效率提升百分比）
- Android / HarmonyOS 真机安装为应用、断网离线壳表现与两档视口真机截图（桌面浏览器巡检已通过，但不替代真机结论；见 docs/deployment.md 第 7.5 节清单）

方案、模板、工具与空骨架就绪，不等于对应实操已经完成；上述事项在材料与答辩 PPT 中均保持「待补齐」状态。
