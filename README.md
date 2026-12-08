# 高校智讯 CampusInsight

高校的通知散落在教务处、学工部、团委和各学院站点上，格式各异、期限又紧。学生要翻十几个网站、读几千字，还常常看错截止日期。

**高校智讯**把这件事收成三步：**采集 → 结构化解析 → 个性化匹配**。系统把一篇长通知解析成带原文依据的结构化字段（类别、报名截止、适用对象、资格条件、报名材料、报名方式），再结合学生的年级、专业和兴趣给出「符合 / 可能符合 / 暂不符合」的结论与理由，并提供只基于已收录通知的溯源问答。

第十一届华为 ICT 大赛 · 中国创新赛 · 赛题1：基于华为云产品打造 AI 创新应用。

工程规模约 24800 行源码（Python 19600 + 前端 5195）。

---

## 一、核心能力

| 模块 | 能力 |
| --- | --- |
| 通知中心 | 手动录入、链接采集、检索筛选、增删改查，`content_hash` 去重 |
| 采集中心 | 按栏目批量抓取、翻页、预览、勾选入库；抓取与解析解耦 |
| 文体判别 | 区分事务通知 / 公示公告 / 新闻资讯；新闻稿不抽报名类字段 |
| AI 智能解析 | 分类 + 14 类结构化字段 + 截止语义类型 + 原文依据 + 置信度 |
| 规则校验与审核 | C1—C11 共 11 项校验 + 通过 / 修正 / 驳回三态 |
| 个性化匹配 | 三级结论 + 七因子分项 + 逐条理由；专业年级走结构化硬条件 |
| 通知推荐 | 六路融合（权重和为 1）：内容 0.50 + 语义向量 0.20 + 行为偏好 0.11 + 浏览偏好 0.11 + 同侪协同 0.04 + 全站热度 0.04 |
| 智能问答 | 意图识别 + 结构化字段 + 原文出处；支持多意图与追问 |
| 时间管理 | 待办、截止提醒、30 天议程 |
| 数据看板 | 分类分布、解析质量、截止预警、采集渠道、录入趋势 |
| 界面与体验 | 9 视图学生端闭环 + 24 张界面截图 |

界面用自己做的 **Arctic Glass** 视觉语言：浅灰白底、白卡片、蓝色只用于操作、紫色只用于 AI，三档响应式，规范见 `docs/ui_design.md`。

解析这条链路的底线是 **四层保护 + 规则校验**：结构校验 / 文体闸门 / 原文接地 / 规则兜底，加上 C1—C11 统一校验出口。大模型最容易把「发布时间」「活动时间」当成「报名截止」，所以每个抽出的日期都必须在原文里定位到对应表述，定位不到就置空并标记待人工复核（`app/services/analyzer.py` 的 `date_grounded()`）。

---

## 二、技术架构

```
浏览器（原生 HTML/CSS/JS，无构建）
        │ REST / JSON
        ▼
FastAPI（app/main.py）
  routers: notices / sources / users / ai / dashboard
        │
  ├── 业务服务层：crawler / cleaner / matcher / recommender / qa
  ├── AI 服务层：llm_client / analyzer / classifier / extractor
  └── 数据访问层：SQLAlchemy ORM（notices / notice_analysis / users / tasks）
        │
  ├── 华为云 MaaS（OpenAI 兼容）→ 未配置时降级为规则引擎
  ├── 华为云 RDS for MySQL → 未配置时用本地 SQLite
  └── 华为云 DCS for Redis → 未配置时用进程内缓存
```

选型只围绕一件事：**七天能交付**。

- 前端原生 HTML/CSS/JS，单文件即可演示，不需要 Node 和打包；
- FastAPI 同一进程同时提供页面与接口，部署只有一个进程；
- SQLAlchemy 抽象数据库，本地 SQLite 起步，改一个环境变量切到 RDS for MySQL，业务代码不动；
- AI 层只有 `llm_client.chat()` 一个入口，换模型不碰业务代码。

---

## 三、目录结构

```
gaoxiao-zhixun/
├── app/
│   ├── main.py             # 入口、路由装配、异常兜底
│   ├── config.py           # 配置与分类枚举
│   ├── serializers.py      # 请求模型 + 序列化
│   ├── routers/            # notices / sources / users / ai / dashboard
│   ├── services/           # 采集、清洗、解析、匹配、推荐、问答
│   ├── database/           # models / connection / init.sql（9 张表，与 ORM 逐列对齐）
│   ├── templates/index.html  # 单页应用（9 视图骨架 + 线性图标 sprite）
│   └── static/             # style.css / app.js（Arctic Glass）
├── config/sources.json     # 采集源与选择器（换学校只改这里）
├── data/                   # 构造样本、真实快照、评测集
├── docs/                   # 需求、架构、接口、测试报告、界面规范等（份数以 docs/metrics.json 为准）
├── codearts/               # CodeArts 提示词与模板资产
├── miniprogram/            # 微信小程序端（87 项检查，共用同一套后端接口）
├── scripts/                # 采集、导入、评测、截图、门禁、证据链
├── tools/                  # 结构体检：check_schema / lint_sql / scan_secrets
├── tests/test_smoke.py     # 端到端自检（344 项，采集用例离线可跑）
├── requirements.txt
├── run.py                  # 本地启动器（--check 体检 / --open 打开浏览器）
└── start_server.sh / .bat  # 一键启动
```

---

## 四、快速开始

```bash
# 1. 安装依赖（Python 3.10+）
pip install -r requirements.txt

# 2. 配置（可跳过，默认本地 SQLite + 规则引擎）
copy .env.example .env

# 3. 建表并导入演示数据
python scripts/import_samples.py

# 4. 启动
python run.py            # 先体检再启动，打印可点击地址
python run.py --open     # 启动后自动开浏览器
./start_server.sh        # Linux / macOS / WSL
```

浏览器固定打开 `http://127.0.0.1:8000/`。

> 不要访问 `http://0.0.0.0:8000/`。`0.0.0.0` 是「监听所有网卡」的通配地址，不是网址。项目默认只监听 `127.0.0.1`，需要对外暴露时才显式设 `APP_HOST=0.0.0.0`。

### 4.0 在线 Demo（免安装，评委可直接打开）

不装任何依赖，浏览器打开即可交互：

**https://excited-liberty-kings-covering.trycloudflare.com**

若该临时隧道已过期（免费隧道不保证长期有效），按下面三步在本地复现，界面与数据完全一致：

```bash
pip install -r requirements.txt
python scripts/import_samples.py     # 建表 + 导入演示数据
python run.py --open                 # 打开 http://127.0.0.1:8000/
```

在线地址每次交付前都用真实浏览器复验，而不是只 curl 接口：

```bash
python scripts/e2e_public.py --url https://excited-liberty-kings-covering.trycloudflare.com
# 7 项断言：标题含作品名 / 首屏渲染 / 0 console 错误 / 0 失败请求 /
# 浏览器内 ≥3 个接口成功 / 问答返回命中且带引用 / 390px 视口无横向溢出
```

> 该作品曾于 2026-11-23 真实部署至华为云 ECS + EIP + VPC，公网 21 项断言通过（见 `docs/华为云ECS部署报告.md`）；其后实例被账号侧冻结（开机返回 `is freezed`），公网暂不可达。账号恢复后按该报告 §9.1—§9.3 三步即可切回 ECS 公网运行。

### 4.1 页面打不开时先跑体检

```bash
python run.py --check
```

不启动服务，只核对解释器版本、依赖、端口占用、数据库文件与通知条数、页面资源，并打印可直接复制的修复命令。常见现象：

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 无法访问 / 打开的是 0.0.0.0 | 把监听地址当网址 | 改用 `http://127.0.0.1:8000/` |
| ERR_CONNECTION_REFUSED | 服务没起或被 Ctrl+C 结束 | 跑 `python run.py`，保持窗口不关 |
| 端口被占用 | 另一进程占着 8000 | `APP_PORT=8001 python run.py` |
| `ModuleNotFoundError: fastapi` | 当前解释器没装依赖 | 换依赖齐全的解释器重装 |
| 页面能开但列表为空 | 没导入演示数据 | `python scripts/import_samples.py` |
| 页面能开但接口 404 | 直接双击了 HTML | 用 `python run.py` 经 `127.0.0.1:8000` 访问 |

### 4.2 多端访问

按「响应式 Web + PWA」交付，一套后端同时服务桌面与移动端，不额外打包 APK / HAP。

| 端 | 打开方式 | 安装为应用 |
| --- | --- | --- |
| Windows | Edge / Chrome 访问 `http://127.0.0.1:8000/` | 地址栏「安装」图标 |
| Android | 手机浏览器访问电脑局域网地址 | Chrome 菜单 → 添加到主屏幕 |
| HarmonyOS | 华为浏览器访问同一地址 | 菜单 → 添加到桌面 |
| iOS / macOS / Linux | Safari / Chrome | 分享 → 添加到主屏幕 |

让手机 / 平板访问（自动监听所有网卡并打印可访问地址）：

```bash
py -3.12 run.py --lan      # Windows，或双击 start_lan.bat
./start_lan.sh             # Linux / macOS / WSL / Termux
```

防火墙需放行 8000 端口；Service Worker 只在 HTTPS 或 `localhost` 下注册，用局域网 IP 访问时页面照常可用，离线壳不启用。

### 4.3 云上部署

```bash
# 1) 开通数据服务（需 Terraform，并 export HW_ACCESS_KEY / HW_SECRET_KEY）
cp deploy/cloud/terraform/terraform.tfvars.example deploy/cloud/terraform/terraform.tfvars
bash deploy/cloud/provision.sh

# 2) 部署应用（auto-deploy 技能，复用上一步的 VPC / 子网）
python .codeartsdoer/skills/auto-deploy/scripts/auto_deploy.py \
  --repo . --app-name gaoxiao-zhixun --region cn-north-4 \
  --network-mode reuse --existing-vpc-id <vpc_id> --existing-subnet-id <subnet_id> \
  --env-file deploy/cloud/cloud.env --yes

# 3) 验收
curl -s http://<ECS_IP>/api/health     # database.kind 应为 RDS
curl -s http://<ECS_IP>/api/ai/status  # cache.kind 应为 DCS
```

选型与成本对比见 `docs/cloud_services.md`，完整命令与清理见 `deploy/README.md`。AK/SK 只走环境变量，不提交。

### 4.4 质量证据链

「N 项自检全通过」只能说明断言没报错，不能说明断言有效。所以把验证过程也做成了可复现的东西：

| 命令 | 作用 |
| --- | --- |
| `python scripts/mutation_audit.py` | 在临时副本注入 11 组真实缺陷，每组都必须让自检变红；主工程只读 |
| `python scripts/evidence.py --collect` | 现场跑完校验，写 `docs/metrics.json`，回灌全部对外口径，生成证据总览 |
| `python scripts/evidence.py --check` | 只读核对文档口径与磁盘实测是否一致 |
| `python scripts/scale_sync.py --check` | 体检回灌规则的锚点是否仍然命中 |

源码行数、自检项数、文档份数都由 `evidence.py` 现场统计进 `docs/metrics.json`，再由 `scale_sync.py` 按结构锚点回灌到 README、技术文档与申报材料脚本，不手抄。`docs/质量证据总览.html` 可离线打开、可打印，每个数字都带复现命令与退出码，边界清单明确列出尚未验证的云资源连通、公网部署与人工对照实验。

### 4.5 常用命令

```bash
python scripts/crawl.py --all --limit 6 --save data/real_notices.json   # 抓真实通知（需联网）
python tests/test_smoke.py                  # 344 项端到端自检（无需联网）
python scripts/evaluate.py                  # 开发集评测（24 份）
python scripts/evaluate.py --set holdout    # 留出集评测（8 份）
python scripts/real_audit.py                # 真实集质量审计
python scripts/benchmark.py                 # 处理效率实测
python scripts/capture.py                   # 一键重生成 24 张界面截图
python scripts/reset_db.py                  # 改解析逻辑后重建演示数据
python scripts/ci_gate.py                   # 11 阶段构建与质量门禁
python scripts/check_a11y.py                # 版式与可访问性静态自检
python scripts/codearts_tools.py verify     # 交付件口径体检
```

> 完整验收要用依赖齐全的解释器：缺 `python-pptx / pypdf / python-docx` 时 `verify` 会把 PPTX/PDF/DOCX 检查记为 SKIP，看着是「失败 0」其实没验。此时 `verify --strict` 与 `ci_gate.py` 会直接判失败。

文档索引：

| 文档 | 内容 |
| --- | --- |
| `docs/requirements.md` | 需求与功能边界 |
| `docs/architecture.md` | 技术架构与模块划分 |
| `docs/database.md` | 数据表设计 |
| `docs/api.md` | 接口说明 |
| `docs/dataset.md` | 数据集与标注口径 |
| `docs/test_report.md` | 测试报告与缺陷复盘 |
| `docs/deployment.md` | 部署与华为云接入 |
| `docs/ui_design.md` | 界面规范：Design DNA / 设计变量 / 9 视图 / 组件规范 / 三级可信链路 / 24 张截图清单 |
| `docs/codearts_prompts.md` | CodeArts 提示词体系（P0—P10 + Day 1—Day 7） |
| `docs/codearts_prompts_advanced.md` | v2.0 进阶提示词与执行契约（B0 / A0 / A1—A10） |
| `codearts/README.md` | CodeArts 资产说明（模板非实操证据） |

---

## 五、配置说明

配置都在 `.env`，三项可选能力都是「配置即启用、不配置即降级」。

**数据库**：`DATABASE_URL=mysql+pymysql://user:password@<rds-host>:3306/gaoxiao_zhixun?charset=utf8mb4`。云端首次部署先执行 `app/database/init.sql`，或让应用自动建表。未配置时用 `data/gaoxiao_zhixun.db`。

**大模型**：`LLM_PROVIDER=maas`、`LLM_BASE_URL=https://api.modelarts-maas.com/v1`、`LLM_API_KEY=<密钥>`、`LLM_MODEL=DeepSeek-V3`。走 OpenAI 兼容协议，也支持其他兼容服务。未配置密钥时降级为内置规则引擎，并在界面与 `/api/ai/status` 如实标注当前引擎。

**缓存**：`REDIS_URL=redis://:<password>@<dcs-host>:6379/0`。用于缓存重复解析结果与问答结果，未配置时用进程内缓存。

**采集白名单**：`CRAWL_ALLOWED_DOMAINS=whut.edu.cn,edu.cn,ac.cn`。采集器只访问白名单域名，显式拒绝内网地址与 localhost（防 SSRF）。

**数据脱敏**：`data/real_notices.json` 是真实站点快照，原文里带着工作人员的**个人手机号、个人邮箱、联系人姓名与内网 IP**。这些内容在校内页面上是正常的，随仓库公开就等于把别人的联系方式再发布一次，所以入库前换成占位值：

| 类别 | 占位规则 |
| --- | --- |
| 个人手机号 | `1380000XXXX` |
| 个人邮箱（qq/126/163 等） | `exampleN@example.com` |
| 联系人姓名 | 「姓 + 老师」 |
| 内网 IP | `host-NNNN.example.edu.cn` |

不改三类：校名与机构名（作品的问题域）、机构角色邮箱（部门对外信箱）、带区号的办公电话（单位总机）。替换规则在 `scripts/sanitize_data.py`，具体替换谁放在工作区根的 `.sanitize_map.json`（已 gitignore）——否则脱敏就成了「先把真号抄进脚本，再用它替换真号」。演示库同样要跑 `sanitize_demo_db.py`，因为它是截图与演示的数据来源。

```bash
python scripts/sanitize_data.py --check      # 只检查，有残留退出码 1
python scripts/sanitize_data.py              # 就地脱敏（幂等）
python scripts/sanitize_demo_db.py --check
```

---

## 六、解析效果

### 6.1 开发集（24 份人工标注）

| 指标 | 规则引擎（离线基线） |
| --- | --- |
| 分类准确率 | 100.0% |
| 截止日期准确率（含空值判定） | 100.0% |
| 截止日期召回率（仅非空样本） | 100.0% |
| 适用对象 F1 | 91.2% |
| 资格条件 F1 | 94.3% |
| 报名材料 F1 | 94.5% |
| 平均置信度 | 0.82 |
| 需人工复核比例 | 16.7% |

### 6.2 留出集（8 份，未参与调参）

另建一组开发时没见过的通知，涵盖学术会议征稿、学生组织换届、实验室开放日、企业实习、教师教学竞赛、无门槛讲座 6 种新体裁。

| 指标 | 首次测量（规则未改） | 修正结构缺陷后 | 接入真实站点后再补规则 |
| --- | --- | --- | --- |
| 分类准确率 | 50.0% | 100.0% | 100.0% |
| 截止日期准确率 | 87.5% | 100.0% | 100.0% |
| 适用对象 F1 | 81.5% | 89.7% | 89.7% |
| 资格条件 F1 | 53.3% | 72.7% | 84.2% |
| 报名材料 F1 | 72.7% | 72.7% | 92.3% |

两轮数字都保留。首轮 50% 暴露的是真实缺陷：文体强信号会无视「讲座」改写类别、日期上下文按字符数开窗会跨行串味——这两个问题在开发集上看不出来，因为样本已被规则「喂熟」。修正后剩余误差集中在极自由的表述上，这是规则引擎在新体裁上的真实边界，也是保留大模型通道的直接原因。

### 6.3 真实站点回归（42 份）

从武汉理工大学 7 个公开栏目抓取 42 份真实通知：

| 指标 | 数值 |
| --- | --- |
| 栏目抓取成功率 | 7/7 = 100% |
| 详情页抓取成功率 | 42/42 = 100% |
| 平均正文长度 | 1377 字（最短 218，最长 4419） |
| 带附件的通知 | 15 份 / 36 个附件 |
| 文体构成 | 事务通知 21 / 公示公告 3 / 新闻资讯 18 |
| 事务与公示类办理截止覆盖 | 20/24 = 83.3% |
| 新闻资讯报名类字段误报 | 0/18 |

这里不再用「截止日期抽取率 55%」那种说法：42 份里 18 份是新闻稿，本来没有报名截止，把「正确留空」记成「没抽到」既低估系统，也掩盖了更严重的问题——当时系统反过来在新闻稿上硬造字段（把赛事会期当报名截止、把学科名「材料」当报名材料）。所以改成两把尺子：事务类看办理截止覆盖，新闻类看不误报率。

这批真实数据暴露出 4 类构造样本测不出来的缺陷：正文数字被拆成碎片、条目编号被当章节标题、材料词表泛义化、新闻稿不该套报名类字段。第 4 类同时把开发集截止准确率从 91.7% 推到 100%。细节见 `docs/test_report.md`。

### 6.4 处理效率

`python scripts/benchmark.py` 现场计时（74 份语料、单条重复 3 轮共 222 次采样）：

| 项目 | 实测值 |
| --- | --- |
| 单条解析中位数 / 平均 / P95 | 1.86 ms / 2.63 ms / 7.21 ms |
| 100 条连续解析 | 0.202 s，吞吐 495.5 条/秒 |
| API（TestClient 进程内） | `/api/health` 6.72 ms、`/api/notices?size=20` 25.05 ms、`/api/dashboard/stats` 51.35 ms |
| 数据库 `SELECT COUNT(*)` | 0.26 ms |

含归一化、文体判别、分类、日期打分、字段抽取、证据接地与规则校验，不含数据库写入与网络 I/O。数值会随开发机负载波动，**`docs/benchmark.md` 是唯一数据源**：复跑后执行 `sync_metrics.py` 即可回灌三个文档。

人工阅读整理耗时未组织真人实验，因此不填人工耗时、不写「效率提升百分比」；云端 RDS、公网 API、并发与大模型链路的耗时都列在未覆盖清单里。

### 6.5 界面与体验

本轮做完了 **Arctic Glass Design System** 的整体重构。

- **Design DNA**：冷感极简 + Apple HIG 留白 + Material 3 组件 + Linear / Notion 的信息组织。浅灰白底 `#F6F8FC`、白卡片、深灰文字；蓝色 `#2563EB` 只给品牌与核心操作，紫色 `#7C3AED` 只给 AI 能力，绿 / 橙 / 红表达正常 / 临近 / 紧急截止。全站无 Emoji，统一线性图标。
- **9 视图学生端闭环**：`home` 智能工作台（默认视图）、`dashboard` 数据总览、`notices` 通知中心、`sources` 采集中心、`match` 我的匹配、`qa` AI 助手、`tasks` 我的任务等；248px 侧栏 + 64px 毛玻璃顶栏 + 1280px 内容区，三档响应式（≥1200 完整侧栏 / 768–1199 Icon Rail / <768 底部导航）。
- **三级可信链路**：详情抽屉把 `checks` 渲染成 `.check-panel`，字段与原文依据绑定，点「原文依据」在原文中高亮定位，形成「AI 结论 → 结构化信息 → 原文证据」的闭环。
- **24 张界面截图**：由 `python scripts/capture.py` 一键重生成。

匹配分是 5–98 的可解释加权分，界面标注「规则加权匹配度（非录取概率）」，不冒充录取概率。完整规范见 `docs/ui_design.md`。

### 6.6 匹配与推荐

**匹配**（`app/services/matcher.py`）已从一串加法魔数换成七因子加权：

| 因子 | 权重 | 说明 |
| --- | --- | --- |
| 适用对象 | 0.28 | 学历 / 年级 / 身份是否覆盖当前用户 |
| 兴趣方向 | 0.20 | 命中 1.0、相邻主题 0.6、不相关 0.15、未填兴趣 0.5 中性 |
| 专业限制 | 0.14 | 词级双向包含，避免「信息管理」被「电子信息」假命中 |
| 时效紧迫 | 0.12 | 当天 / 3 天内 1.0 → 60 天外 0.22，已截止 0.0 |
| 信息可执行度 | 0.10 | 6 个关键字段填充率 × 0.7 + 置信度 × 0.3 |
| 硬性条件 | 0.08 | 成绩 / 排名 / 四六级 / 无违纪 |
| 内容新鲜 | 0.08 | 按发布时间衰减，缺失时取 0.5 中性 |

七权重和为 1，加权和即 `fit`，再线性映射到 5—98 分。硬冲突（学历 / 年级 / 专业明确不符）不给低分，而是**否决 + 压分**：直接判「暂不符合」，同时把分数压到阈值以下，避免出现「84 分却暂不符合」的卡片。每条结论带 `factors[]`（raw / weight / contribution / state / note）。

**推荐位**（`app/services/recommender.py`，接口 `GET /api/users/{id}/recommendations`）是独立的六路编排：

```
召回：剔除未解析 / 新闻稿 / 已加入待办 / 已截止 / 硬冲突 / 同标题重复副本
画像：用待办与浏览记录分别建语义质心（待办 0.6 / 浏览 0.4），再与兴趣词向量混合
融合：六路信号按自适应权重加权
探索：按「用户+日期」确定性种子给兴趣外类目加小加成
重排：MMR 多样性打散（同类上限 2），折扣只用来打破近似同分平局
精排：模型在前 8 条候选上重排并写理由，不可用时退回规则
```

| 信号 | 技术 | 为什么这样设计 |
| --- | --- | --- |
| 内容匹配 | 七因子加权 `fit` | 资格与硬条件始终第一优先 |
| 语义相近 | 纯标准库 TF-IDF + 稀疏余弦 | 中文双字切分、滤掉「通知 / 关于 / 举办」；无 numpy、无 embedding 服务 |
| 历史偏好 | 待办行为的 90 天半衰期衰减 | 用户真正点过的比自填兴趣可信，但半年前的兴趣不该跟今天等权 |
| 浏览偏好 | 点开次数 × 停留时长，45 天半衰期 | 看过却没加待办＝感兴趣但犹豫，正是值得再推的；停留 <5 秒只算扫过，回看增益封顶 1.6 |
| 同侪协同 | 其他用户待办集合的交集计数 | 同专业同学在看的通常也相关 |
| 全站热度 | 加入待办人数做对数平滑 | 线性归一在「全站只有 1 人加入」时也给满分 |

浏览信号单独算一路，是因为待办是强意愿但一学期加不了几条，只靠待办做画像大部分人永远停在冷启动；浏览才是每天都在发生的行为。同一通知只存一行、累加次数与停留时长，表不随点击膨胀。前端在详情抽屉关闭时上报停留时长，只上报不阻塞，失败静默。

**画像自适应**（`services/persona.py`）是第二层个性化：同一套权重不可能同时适合「刚注册没填兴趣」和「已经加过 5 条待办」，所以按证据量级分五档，每路裁剪到基准的 40%~160% 后重新归一化（并对四舍五入补 `drift`，保证和严格为 1）。

| 阶段 | 判定 | 权重倾向 |
| --- | --- | --- |
| 冷启动 | 无兴趣、无待办、无浏览 | 语义 1.1×、热度 1.45×、行为 0.4×、浏览 0.4× |
| 兴趣驱动 | 只填了兴趣 | 内容 1.12×、语义 1.15×、行为 0.55×、浏览 0.55× |
| 浏览驱动 | 无待办但有浏览记录 | 浏览 1.6×、语义 1.15×、内容 0.95×、行为 0.45× |
| 综合画像 | 1~2 条待办 | 行为 1.25×、浏览 1.2×、同学 1.1×、内容 0.95× |
| 行为驱动 | ≥3 条待办 | 行为 1.6×、同学 1.35×、内容 0.82×、热度 0.7× |

**AI 精排**（`services/rerank.py`）只做一件事：在已算好的前 8 条候选上调整顺序并写一句「为什么推给你」。三条硬守卫——模型不可用时整段退回规则理由并在界面标注「规则排序」；返回编号不在候选集合内整段丢弃并注明疑似幻觉；返回条数不足候选半数也整段丢弃。规则理由的措辞与信号来源严格对应：没有待办行为时不会说「你处理过的通知」，只有浏览时会说「你最近看过的通知」。

三处取舍：语义余弦除以参照值 0.30 再截断到 1.0（中文短文本余弦普遍 0.05~0.3，不放大等于没贡献）；计数信号用对数平滑；探索用确定性种子 `sha256(用户id|日期|算法版本)`，否则每次刷新都换一批，看起来像随机。

界面上的分数是 `rank_index`——把六路融合分换算成百分制，并以上一条为上限压平，所以列表一定自上而下不升；括号里的「内容契合」是七因子内容分，只看资格与条件。综合分通常低于内容分，因为行为、浏览、热度等信号会摊薄它。

### 6.7 问答检索

1. **IDF 加权**：`0.5 + ln(1 + (N+1)/(df+1))` 压制「通知」「报名」这类高频虚词，避免它们主导排序；
2. **长度归一**：正文命中分乘 `1/√len`，长通知不会仅因为字多就排前面；
3. **标题去重**：同一通知的多来源副本按归一化标题合并，只占一个引用位；
4. **能报 / 已截止分口径**：清单类先剔新闻稿，未截止的排前面；一条都没剩时如实说「都已过报名截止」，不套「尚未截止」的模板。引用卡片带 `deadline`，前端直接标出是否已截止；
5. **多意图与追问**：`detect_intents()` 按问句中出现先后排多个意图，主意图定结构、其余补一句短字段（按字段去重）；`answer(..., context=...)` 接受上一轮问题，把「那材料呢」这类只含指代词的追问拼进检索式，界面提示「回答范围沿用那条通知」。没有上下文时不猜，直接请用户点名通知。

### 6.8 交互流畅与一致性

这一类问题不报错，但能感觉到：

1. **短 TTL 缓存**：GET 命中 12 秒窗口内的同路径直接复用；写请求成功后整体 `cacheFlush()`，避免「点了没反应」；
2. **同一视图重复点击不重取数**：记下每个视图最后取数时刻，15 秒内再点同一项只做滚动复位——连点导航的用意通常是「回到这一页」，不是刷新；
3. **加载态统一为骨架**：八个取数视图在取数期间都先摆同形灰块，内容到位原地替换，不会出现「空列表 → 满列表」的高度突变；
4. **写操作统一走 `withBusy()`**：八个写入口共用忙碌态，进入时按钮禁用并显示 spinner，`dataset.busy` 拦重复点击，`finally` 恢复。连点「加入待办」只会发一个 `POST`；
5. **失败态统一为「原因 + 重试」**：失败时渲染带图标的失败卡片和「重试」按钮，同时把该视图取数时刻清零，点重试或再点导航都能立刻重来；多区块视图会连统计条与骨架一起收掉，不留半截灰块。

骨架与忙碌态都遵守 `prefers-reduced-motion`：系统要求减少动效时 shimmer 与过渡被压到最低，但灰块占位保留——它是信息结构，不是装饰。

---

## 七、华为云接入清单

| 要求 | 当前状态 | 说明 |
| --- | --- | --- |
| 使用华为云 CodeArts 代码智能体 | 工具链就绪，待实操留痕 | 提示词体系、逐日排期、独立提示词、留痕模板、单页作战台、环境体检、11 阶段门禁齐备；投喂前先跑 `codearts_tools.py doctor` 与 `index` |
| 关联 RDS 快速开通创建 | 已实现 | 改 `DATABASE_URL` 即切换 |
| 关联 Redis 快速开通创建 | 已实现 | 改 `REDIS_URL` 即启用，未配置自动降级 |
| 调用 MaaS 大模型 | 已实现 | OpenAI 兼容适配，未配密钥自动降级 |
| 云端部署与在线演示 | 已部署（当前实例被冻结） | ECS + EIP + VPC + 安全组已由 Terraform 真实开通，公网健康检查、首页、REST 接口与浏览器端到端均验证通过，记录见 `docs/华为云ECS部署报告.md`（已脱敏）。当前实例为 SHUTOFF 且开机返回 `is freezed`，属账号侧限制，需在控制台处理 |
| 开源至 Gitee / GitHub | 已完成 GitHub 公开 | `https://github.com/HongX-code/campusinsight`。推前用 `tools/scan_secrets.py` 按 git 跟踪范围扫过凭证 / 公网 IP / 手机号 / 学号，报告中的真实 IP / 实例 ID / VPC ID 均替换为占位符；`.env`、`*.db`、Terraform 状态与私钥全部在 `.gitignore` 内 |

---

## 八、已知限制

1. 规则引擎在未见过的体裁上条件召回约 80%（留出集实测），自由表述需大模型补足；
2. 采集只支持静态 HTML，不处理 JS 渲染、登录态与需 VPN 的校内门户；
3. 附件只记录链接，不解析 PDF / Word 内容；图片型通知需后续接入 OCR；
4. 问答是关键词检索而非向量检索，语义泛化有限，换来零依赖、可解释、可离线；
5. 当前为单用户演示模式，尚无账号体系与多租户隔离；
6. 华为云 RDS / Redis / MaaS 的真实连通性与跨设备访问仍待资源到位后回归；
7. 处理效率仅在本地开发机、规则引擎、进程内 TestClient 下实测，人工阅读耗时、云端 RDS、公网 API、并发与大模型链路耗时均未测。

## 九、开源与凭证

仓库已公开：<https://github.com/HongX-code/campusinsight>（MIT）。

![GitHub 仓库页](docs/opensource-github.png)

上图取自仓库公开页；仓库的公开状态也可由 GitHub REST API 单点核对（`private: false`）：

![GitHub API 返回](docs/opensource-api.png)

**公开前做了什么**（不是「扫了一眼」，而是四道可复跑的检查）：

1. `python tools/scan_secrets.py --all`：按 git 跟踪范围扫凭证 / AK-SK / 私钥 / 公网 IP / 手机号 / 学号，结果「未发现敏感信息」；
2. 全历史扫描：遍历全部提交与全部唯一 blob，命中的只有 `13800000001/2/3` 这类占位号与注释里的示例 IP，无真实号码进入过历史；
3. 数据快照脱敏：`scripts/sanitize_data.py` 把真实采集快照里的个人手机号、个人邮箱、联系人姓名、内网 IP 换成占位值，同时刻意保留校名、机构公开信箱与单位总机——抹掉这些就看不懂场景了。真值映射放 `.sanitize_map.json` 且已 gitignore，理由是映射表若写真实号码，脱敏就变成「先把真号抄进代码，再用它去替换真号」；
4. 不进仓库的东西：`.env`、`*.db`、`data/` 下真实快照的原始副本、Terraform 状态与私钥、以及**含队长真实联系方式的作品登记表 / 答辩 PPT**——三件套作为赛题提交材料单独打包，不随代码公开。

## 十、开源协议

MIT License，见 `LICENSE`。
