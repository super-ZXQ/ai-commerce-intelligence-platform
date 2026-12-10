# 基于大模型的智能电商数据决策平台

🐍 **Python 3.12** · 🚀 **FastAPI** · 📊 **Streamlit** · 🦜 **LangGraph** · 🐬 **MySQL 8** · 🔴 **Redis 7** · 🐳 **Docker** · 📄 **MIT License**

[![CI](https://github.com/super-ZXQ/ai-commerce-intelligence-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/super-ZXQ/ai-commerce-intelligence-platform/actions/workflows/ci.yml)
[![Release](https://github.com/super-ZXQ/ai-commerce-intelligence-platform/actions/workflows/release.yml/badge.svg)](https://github.com/super-ZXQ/ai-commerce-intelligence-platform/actions/workflows/release.yml)

## 简介

基于 **102,287 条公开电商订单样本**，完成从数据清洗、特征工程到多维分析与可视化的完整链路。系统采用前后端分离架构，提供交互式 BI 看板、分节点 Agent 智能查询、RAG 业务知识检索、RESTful API、RFM 用户画像和实时监控。

### 先看一条退款率分析

**[三分钟面试 Demo](backend/static/interview-demo.html)** 是单文件 HTML。下载原始文件后双击打开，按「下一步」或方向键依次演示整体、平台、商品、订单核对和安全拒答。各步骤附有执行轨迹和讲解提示，查询步骤可展开实际 SQL。实时操作入口使用已启动的服务和登录会话。

> 退款率为什么上升？按平台和商品拆开看，给出比较窗口、分子分母和商品样本范围。

首页提供这条问题的评测回放。先看整体退款率，再逐步检查平台、商品聚合 SQL 和订单计数。要发起实时查询，按[快速开始](#快速开始)启动服务并登录 AI 助手。回放数据和评测方法见 [FastAPI / MySQL 实测报告](docs/evaluation/ai-workflow-mysql.md)。

## 功能概览

| 模块 | 技术栈 | 功能 |
|------|--------|------|
| **BI 数据看板** | Streamlit + Plotly | 交互式数据大屏，多维度交叉筛选 |
| **AI 分析助手 + RAG** | LangGraph + LangChain + SQLGlot | 分节点路由、结构化 Text-to-SQL、退款率多步分析、多轮会话、长期记忆、引用与执行轨迹 |
| **FastAPI 后端** | FastAPI + SQLAlchemy | 认证/限流/缓存/监控/RFM、BI 数据/导出、订单事件摄入与长期记忆管理 |
| **订单事件摄入** | MySQL 事务 + 幂等账本 | 创建/退款/取消事件、版本水位乱序保护、精准缓存失效与新鲜度查询 |
| **RFM 用户画像** | SQLAlchemy + 量化分群 | R/F/M 五分位评分 → 8 类用户分群 + 流失预警 |
| **数据分析 Notebook** | Jupyter + Pandas | 数据清洗、销售/时间/用户多维分析 |
| **RAG 业务知识库** | Markdown + 中文字符 bigram | 后端在 6 份业务文档中检索 Top 3 来源；Chroma / BGE 保留为向量检索对照 |
| **测试 & 评估** | pytest + 离线/真实模型评估器 | 自动化回归、135 条意图路由样本、15 条词法检索样本、真实模型 MySQL 流式问答评测 |

### AI 长期记忆（P1/P2）

- **长期偏好（P1）**：只识别显式语句中的白名单偏好：`记住 / 以后 / 默认`，例如“记住，我默认看订单量”。支持四类键：默认平台、默认指标、默认拆解维度、用户角色；值必须是枚举，不存自由文本或原始对话。
- **历史情节（P2）**：每次实质问答压缩成“问题 + 结论 + SQL”情节卡片，默认保留 90 天；用户说“上次那个分析”时触发召回。
- 情节向量使用 FastEmbed + `BAAI/bge-small-zh-v1.5` 在本地推理，向量存 MySQL；模型不可用时自动降级为中文 bigram 关键词打分，不阻塞问答。
- 偏好与情节都按登录主体隔离；用户可通过 `GET/DELETE /api/ai/memories` 与 `GET/DELETE /api/ai/episodes` 查看、删除自己的数据。
- 可用 `AGENT_MEMORY_*`、`AGENT_EPISODE_*` 调整 TTL、召回条数与阈值。

## 本地演示

| 应用 | 链接 | 说明 |
|------|------|------|
| **Docker 统一入口** | `http://localhost/` | 导航页与评测回放 |
| **面试 Demo** | `http://localhost/static/interview-demo.html` | 五步评测回放与实时操作入口 |
| **统一登录页** | `http://localhost/login` | 四角色交互登录；写入 HttpOnly 会话 Cookie |
| **经营工作台** | `http://localhost/workspace` | 登录后默认落地页：总览、AI 问答、销售、RFM、订单、监控 |
| **BI 数据看板** | `http://localhost/BI/` | 交互式数据大屏 |
| **AI 分析助手** | `http://localhost/ai/` | 登录后实时查数和知识问答 |
| **API 文档** | `http://localhost/docs` | Swagger UI |
| **API 体验页** | `http://localhost/demo` | 可视化大屏 + AI 查询 |
| **系统监控** | `http://localhost/monitor` | 实时监控面板 |
| **健康检查** | `http://localhost/health-panel` | 组件健康状态 |

## 界面预览

### 统一登录页

![统一登录页：四角色与密码隐私态](docs/screenshots/login-roles.png)

### 经营工作台

![经营工作台：总览、AI 提问、KPI 与单日趋势摘要](docs/screenshots/workspace-overview.png)

### 手机端工作台

![经营工作台手机端：KPI 双列与底部导航](docs/screenshots/workspace-mobile.png)

### AI 分析助手

![AI 分析助手：模型连接、RAG、对话入口](docs/screenshots/ai-assistant.png)

### BI 销售看板

![BI 销售看板：核心指标、趋势和平台占比](docs/screenshots/bi-dashboard.png)

## 快速开始

### Docker Compose 一键部署（推荐）

```bash
git clone https://github.com/super-ZXQ/ai-commerce-intelligence-platform.git
cd ai-commerce-intelligence-platform

cp deploy/.env.example .env
# 编辑 .env 填入四类 MySQL 密码、JWT Secret、LLM API Key

docker compose up -d --build
docker compose ps
```

### 微服务部署（本机与 CI）

使用 `docker-compose.services.yml` 叠加基础配置，在 Nginx 后运行认证、经营分析、AI 三个独立服务。门户继续提供统一入口，导入任务由专用 worker 处理。首次启动使用新卷，现有库的切换和回滚步骤见 [微服务运维说明](docs/MICROSERVICES.md)。

**基础部署与旧库结构（用于迁移与回滚）：**

```
docker compose up -d
├── ea-nginx        → Nginx 统一入口 (:80)
├── ea-streamlit    → BI 看板 (Docker 内网 :8501)
├── ea-backend      → FastAPI (Docker 内网 :8000)
├── ea-ai-assistant → AI 助手 (Docker 内网 :8502, baseUrlPath=/ai)
├── ea-db-bootstrap → 一次性创建最小权限数据库账号
├── ea-db-migrate   → Alembic 版本化升级（一次性）
├── ea-db-grant     → 迁移完成后应用表级最小权限（一次性）
├── ea-mysql        → MySQL 8.0 (Docker 内网 :3306) + 自动建表
└── ea-redis        → Redis 7 Alpine (Docker 内网 :6379) + AOF持久化 + LRU淘汰
```

**Nginx 路由分流：**

| 路径 | 转发服务 | 说明 |
|------|----------|------|
| `/` | backend:8000 | 统一导航页（默认入口） |
| `/login` `/logout` | backend:8000 | 统一登录/退出（公开）；登录后写入 HttpOnly 会话 Cookie |
| `/workspace` | backend:8000 | 经营工作台（需 `data:read` 会话；未登录 303 跳转登录） |
| `/workspace/import` | backend:8000 | 数据导入页（需 `data:import` 会话；无权限返回 403） |
| `/BI/` | streamlit:8501 | BI 看板（需会话；baseUrlPath=/BI，`/BI` 会 301 跳到 `/BI/`） |
| `/ai/` | ai-assistant:8502 | AI 分析助手（需会话；baseUrlPath=/ai；RAG/模型由后端执行） |
| `/api/*` | backend:8000 | RESTful API |
| `/nav` | backend:8000 | 导航页（备用路由） |
| `/docs` `/redoc` `/openapi.json` | backend:8000 | Swagger / ReDoc 文档 |
| `/livez` `/readyz` | backend:8000 | 存活/就绪探针（就绪检查业务库、事件库、认证库、Redis） |
| `/health` `/metrics` | backend:8000 | 公开健康检查与聚合 Prometheus 指标 |
| `/health/detailed` `/monitor` `/health-panel` | backend:8000 | 详细健康与监控页面（需 `admin:manage`） |

部署模式下仅 Nginx 对宿主机暴露 80 端口，业务服务、数据库和缓存只通过 Docker 内部网络通信。`db-bootstrap` 会为 API、AI、事件摄入、业务上传导入、认证和数据同步分别创建最小权限账号；`db-migrate` 完成 Alembic 升级后，`db-grant` 再按表授予权限：`ea_app` 只读业务表，`ea_ai` 只能读 `orders`，`ea_events` 只能写 `orders`/`order_events`/`data_state`，`ea_import` 只能写订单、事件、数据版本与导入审计/暂存表，`ea_auth` 只能访问认证与审计表。统一会话由 FastAPI 签发 HttpOnly Cookie，Nginx `auth_request` 保护 `/ai/` 与 `/BI/`（含 WebSocket 握手），后端在每次业务操作时重新校验账号状态、角色与权限。AI 助手只通过 `BACKEND_API_URL` 调用后端，不接触数据库、模型密钥或直连 LLM，页面也不缓存业务答案，每次提问都按当前数据版本实时生成。后端启动前会按 CSV SHA-256 校验订单版本；CSV 是公开初始化快照，不是运行期唯一数据入口。新增订单、退款和取消通过事件 API 写入 MySQL。BI 看板同样不持有数据库凭据：页面携带当前账号的 HttpOnly Cookie 调用 `/api/bi/orders` 读取非取消订单，RFM 客户明细导出调用 `/api/export/rfm-segment`；后端每次请求都重新校验账号状态与 `data:read` / `data:export`，会话失效或无权限时直接拒绝，不回退本地快照。销售总览、商品/用户排行与 BI 快照统一排除取消订单，退款订单仍保留在销售额与订单数中。BI 分页读取绑定 `data_state.data_version`：首屏返回版本，后续页必须携带；读取期间新增或取消订单导致版本变化时后端返回 409，页面丢弃已拼接结果并整次重读（最多 3 次），不会交付漏单或仍含已取消订单的快照。RFM 页面的“最近消费(天)”按日历日期计算，与后端 `DATEDIFF` 一致（参考日当天订单为 0 天）；客户明细只在点击“生成导出文件”后调用后端，浏览分群或调整日期/阈值不会消耗导出额度。页面缓存 30 秒，侧边栏可手动刷新。订单 CSV 导出按 5,000 行分块查询并流式返回，不会将整个导出文件同时留在应用内存中；默认单次最多 200,000 行，Excel 因工作簿格式限制需在内存中生成，默认最多 50,000 行（`EXPORT_MAX_ROWS` / `EXPORT_EXCEL_MAX_ROWS` 可调）。限流同时按 IP 与登录主体执行，AI/导出/事件写入的主体桶不会因同一出口 IP 被他人挤占。RFM 完整用户明细使用后端进程内有界快照复用，Redis 只保存小型汇总结果，避免产生十几 MB 的单 Key。向量检索对照工具可将 Chroma 数据和指标快照写入 `chroma_data`，后端以只读方式读取快照。实时问答从 Markdown 文档检索。Nginx 已配置 `proxy_http_version 1.1`、`Upgrade` 和 `Connection` 头，支持 Streamlit WebSocket，避免反向代理后页面白屏。

生产加固与验收：

- 应用容器以 UID/GID `10001` 非 root 运行，启用 `no-new-privileges`，并为 MySQL/Redis/后端/BI/AI/Nginx 设置 CPU/内存上限。
- `docker-compose.prod.yml` 要求所有镜像使用不可变 tag 或 digest，禁止 `latest`；`docker-compose.tls.yml` 提供 443 终止、HTTP 跳转与 HSTS。
- `/livez` 只表示进程存活，`/readyz` 检查业务库、事件库、认证库与 Redis 后才允许接流量；Compose 健康检查使用 `/readyz`。
- 备份、恢复、恢复演练与最小权限账号验收命令见 [运维手册](docs/OPERATIONS.md) 与 [上线检查清单](docs/GO_LIVE_CHECKLIST.md)。RPO 当前为备份间隔（≤ 24 小时），未配置 binlog，不承诺更低值。

### 本地开发

```bash
git clone https://github.com/super-ZXQ/ai-commerce-intelligence-platform.git
cd ai-commerce-intelligence-platform

python -m venv .venv && .venv\Scripts\activate

pip install -r requirements.txt
pip install -r ai-ecommerce-assistant/requirements.txt
pip install -r backend/requirements-dev.txt
```

**配置环境变量：**

**`backend/.env`**：

```env
DB_HOST=localhost
DB_PORT=3306
DB_USER=root
DB_PASSWORD=你的MySQL密码
DB_NAME=ai_commerce_intelligence_platform

REDIS_ENABLED=false
REDIS_HOST=localhost
REDIS_PORT=6379

JWT_SECRET=<openssl rand -hex 32 的输出>
ADMIN_USERNAME=admin
# 生产（DEBUG=false）只接受 bcrypt 哈希，生成方式：
#   python -m backend.utils.auth '你的强密码'
# Docker Compose .env 中哈希含 $，必须用单引号包裹：ADMIN_PASSWORD='$2b$12$....'
ADMIN_PASSWORD=<bcrypt 哈希>
ANALYST_USERNAME=analyst
ANALYST_PASSWORD=<bcrypt 哈希，可留空>

LLM_API_KEY=sk-你的DeepSeekKey
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-chat
```

`backend/.env` 的 `JWT_SECRET`、`ADMIN_PASSWORD` 留空或使用示例值时，`DEBUG=false` 会直接启动失败，避免把弱凭据带上线。首次启动且 `auth_users` 为空时，后端会用 `ADMIN_USERNAME`/`ADMIN_PASSWORD` 创建管理员；之后请用 CLI 管理账号，不要再依赖环境变量覆盖：

```bash
python -m backend.scripts.manage_auth create-user analyst --role analyst
python -m backend.scripts.manage_auth set-password analyst
python -m backend.scripts.manage_auth create-service bi-exporter --scopes data:read,data:export
```

`viewer` 默认只有 `data:read`，读取接口返回的用户名会脱敏；确实需要完整姓名时，
为该账号追加 `data:pii`（analyst/admin 默认已包含）；导出仍单独要求 `data:export`。


也可使用智谱 OpenAI 兼容接口；Key 只写入本机 `.env`，不要提交：

```env
LLM_API_KEY=<你的临时 Key>
LLM_BASE_URL=https://open.bigmodel.cn/api/paas/v4
LLM_MODEL=glm-4.7-flash
```

**BI 看板进程环境**（不配置数据库凭据，数据与导出均经后端）：

```env
BACKEND_API_URL=http://localhost:8000
AUTH_COOKIE_NAME=ea_session
LOGIN_URL=http://localhost:8000/login
```

**`ai-ecommerce-assistant/.env`**（助手只做 UI，不配置数据库或模型密钥）：

```env
BACKEND_API_URL=http://localhost:8000
LOGIN_URL=http://localhost:8000/login
LOGOUT_URL=http://localhost:8000/logout
AUTH_COOKIE_NAME=ea_session
AI_READ_TIMEOUT_SECONDS=180
```

**启动三端口开发模式：**

```powershell
# 1. FastAPI 后端 (:8000)
Start-Process -WindowStyle Hidden -FilePath ".venv\Scripts\python.exe" -ArgumentList "-m uvicorn backend.main:app --host 0.0.0.0 --port 8000"
# 2. BI 看板 (:8501)
Start-Process -WindowStyle Hidden -FilePath ".venv\Scripts\streamlit.exe" -ArgumentList "run streamlit_app.py --server.port 8501"
# 3. AI 助手 (:8505)
Start-Process -WindowStyle Hidden -FilePath ".venv\Scripts\streamlit.exe" -ArgumentList "run ai-ecommerce-assistant/app.py --server.port 8505"
```

浏览器访问 `http://localhost:8000/login`，登录后进入 `http://localhost:8000/workspace`；`/BI/`、`/ai/` 仍走各自 Streamlit 端口（Docker 下由 Nginx 统一为 `/BI/`、`/ai/`）。未登录访问 `/workspace` 会 303 跳转登录页，不依赖前端隐藏菜单。

**初始化数据库（Alembic 为主路径）：**

```bash
# 1) MySQL 就绪后创建库（本地）
mysql -u root -p -e "CREATE DATABASE IF NOT EXISTS ai_commerce_intelligence_platform DEFAULT CHARSET utf8mb4 COLLATE utf8mb4_unicode_ci;"

# 2) Schema 版本化升级（唯一权威路径；务必在仓库根执行，避免 backend/alembic/ 目录遮蔽包）
python -m alembic -c backend/alembic.ini upgrade head

# 3) 首次导入公开订单快照（显式、可审计；先 dry-run 校验再 bootstrap）
python backend/scripts/import_orders.py --mode dry-run
python backend/scripts/import_orders.py --mode bootstrap

# Docker Compose：mysql redis → db-bootstrap → db-migrate(alembic) → db-grant → 显式导入 → 应用
docker compose up -d mysql redis
docker compose up -d db-bootstrap db-migrate db-grant
# 默认 dry-run；确认输出后再执行 bootstrap
docker compose --profile data-import run --rm data-import --mode bootstrap
docker compose up -d backend streamlit ai-assistant nginx
```

**Alembic 是 schema evolution source of truth**（`backend/alembic/`）。
`sql/01_create_table.sql` 仅保留为参考 DDL，**不再**挂载到 MySQL `initdb.d`；一致性由 `test_alembic_migrations.py` 校验。
历史数据库需先升级到 Alembic head（当前 `0008_data_import_cancel`）：`0002_order_auto_increment` 为旧订单主键补齐自增，`0003_data_protection` 增加数据版本与导入/对账审计表，`0004_auth_identity` 增加数据库用户目录、服务凭据与认证/AI 审计表，`0005_agent_memory` 增加按用户隔离的长期偏好表，`0006_episode_memory` 增加压缩情节与向量表，`0007_data_import` 增加导入运行计数/确认字段与暂存行，`0008_data_import_cancel` 增加执行取消标记。权限矩阵见 `docs/DB_PERMISSIONS.md`。
订单 CSV 只能由 `backend/scripts/import_orders.py` 显式导入（应用侧批量 INSERT，不依赖 `LOAD DATA`/`FILE` 权限）；后端启动不再同步或覆盖订单。
已有运行期订单或事件账本时禁止全量替换；历史退款状态通过 `backend/scripts/reconcile_orders.py` 独立对账（默认 dry-run）。

**工作台数据导入**：具备 `data:import` 权限的账号可在 `/workspace/import` 上传 CSV/XLSX，服务端完成格式识别（CSV 仅接受 UTF-8，可带 BOM；其他编码直接拒绝）、列映射、逐行校验与二次确认后才分块写入。上传只写 MySQL（`orders`、`order_events`、`data_state` 与导入审计/暂存表），**不会改动 `data/cleaned_orders.csv` 初始化快照**；该快照仅用于首次显式初始化。冲突默认“该行失败并继续”，也可选择“跳过冲突行”，v1 不支持覆盖已有订单。导入成功后在服务端跑一次只读一致性校验（订单事件水位/状态/退款标记与账本比对），不一致会把本次运行标记失败。导入历史与暂存行默认保留 7 天（`DATA_IMPORT_STAGING_TTL_DAYS`），由每次新建导入前触发的一次性清理回收；执行中可取消，取消只停止后续分块，已提交部分保留。

### Database Schema Management

| 组件 | 角色 |
|------|------|
| MySQL 8 | 正式业务库 |
| SQLAlchemy 2 async | ORM / 查询层（业务代码） |
| **Alembic** | **Schema 版本化与升级唯一入口**（`backend/alembic/`） |
| `ea_app` | API 只读账号 |
| `ea_ai` | Text-to-SQL 只读账号（**禁止**用于 migration） |
| `ea_events` | 订单事件写账号（仅 `orders`/`order_events`） |
| `ea_import` | 业务上传导入写账号（订单/事件/版本/导入审计暂存，无 DDL） |
| `ea_migrate` | Alembic DDL 账号（Docker / 生产） |
| `ea_sync` | 显式订单导入 / staging 建表与原子换表（**无** `FILE` 权限） |
| Redis | 缓存与会话（可降级内存） |

Migration 过程：

1. 修改 SQLAlchemy models 或直接编写 revision（`backend/alembic/versions/`）
2. `python -m alembic -c backend/alembic.ini revision --autogenerate -m "..."`（需人工审阅）
3. `python -m alembic -c backend/alembic.ini upgrade head`
4. CI：空 MySQL → `alembic upgrade head` → schema sanity → `seed_ci_data.py` → pytest

Migration **不写入**业务测试数据；seed 仅在 CI 测试脚本中执行。

### 应用架构

```text
Client → Nginx
           ├─ FastAPI (/api, /docs, /monitor)  → MySQL / Redis / Agent Runtime
           ├─ BI Dashboard Streamlit (/BI/)    → FastAPI 数据接口
           └─ AI Assistant Streamlit (/ai/)    → FastAPI /api/ai/stream
```

- **FastAPI** = API / Business Service Layer
- **Streamlit** = BI 看板与 AI 助手界面
- **Agent Runtime** (`agent_core`) = AI capability layer
- **Markdown 词法检索** = FastAPI 实时知识问答的检索器；向量检索评估可独立运行

## RAG 业务知识检索增强

AI 分析助手内置 RAG 能力，能同时利用**业务知识库**和**SQL 数据查询**回答用户问题。

### 架构

FastAPI 调用 `agent_core.AgentRuntime` 执行检索、查询和模型调用。Streamlit 消费同一后端的流式事件，展示节点动作、耗时、脱敏错误类型及结构化结果。

```text
用户请求
  → 输入安全检查
  → 加载最近 6 轮会话（用户 + thread_id 隔离，TTL 30 分钟）
  → 确定性意图路由
      ├─ blocked       → 安全拒绝
      ├─ clarification → 澄清问题
      ├─ knowledge     → Top 3 RAG 检索 ──────────────┐
      ├─ data          → Schema 读取 → SQL 生成       │
      └─ hybrid        → RAG 检索 → Schema → SQL 生成 │
                                      ↓              │
                              SQLGlot AST 只读校验     │
                                      ↓              │
                            LIMIT 500 + 10 秒超时       │
                                      ↓              │
                         只读执行 → 最多一次 SQL 纠错   │
                                      └──────┬───────┘
                                             ↓
                                  答案合成 + 来源引用
                                             ↓
                                  保存会话与公开执行轨迹
```

安全边界包括输入拦截、SQL AST 校验、SQLAlchemy 执行前拦截和数据库只读账号。SQL 仅能访问 `orders`，禁止多语句、写操作、锁表、`SLEEP`、`BENCHMARK`、`LOAD_FILE`，并自动限制最多 500 行。

AI 经营查数在每个 `orders` 数据源上排除取消订单，与 BI 指标口径一致，退款订单仍计入。发送查数结果前按 SQL 投影来源处理用户名、订单号等标识符，涵盖列别名、CTE 和表达式；无法确认来源的值按敏感值处理。

### 关键技术决策与取舍

- **共享 Runtime**：FastAPI 运行一张 LangGraph，Streamlit 和经营工作台通过同一 API 取得结果与轨迹。
- **确定性路由优先**：安全、澄清和常见业务意图不消耗模型额度，结果可重复；复杂语义仍受规则覆盖范围限制。
- **JSON Mode + Pydantic**：兼容不同 OpenAI 协议提供方，同时拒绝 Markdown SQL；结构正确不代表结果正确，因此还要执行结果评测。
- **四层 SQL 防护**：输入规则、SQLGlot AST、SQLAlchemy 执行拦截、数据库只读账号互相独立，单层失效不会直接获得写权限。
- **数据库侧执行时限**：MySQL 查询注入 `MAX_EXECUTION_TIME`，由数据库终止慢查询并释放连接；`asyncio.wait_for` 只保留为宽限兜底。SQLite 演示模式不声称具备同等数据库侧保护。
- **真实结果评测**：隔离 MySQL 上通过实际流式接口比较数据金标，分别记录工具、查询结果和回答规则检查。外部模型调用需显式启用。
- **有界降级**：Redis 不可用时回落到最多 1,000 个内存会话；SQL 只纠错一次，避免无限 Agent 循环。
- **编排边界**：常规查询使用固定 LangGraph 工作流；退款率变化归因问题可进入受限多步分析，由模型在固定聚合工具中选择下一步。系统不具备开放式多 Agent 协作能力。

### 退款率多步分析

对于未指定具体时段的“退款率为什么上升”问题，系统先以订单数据中的最新日期为锚点，比较最近 30 天和之前 30 天的订单数与退款订单数。数据不足或退款率没有上升时直接结束；若观察到上升，模型可选择按平台、按商品继续分析，也可提前结束。整体、平台、商品各最多查询一次，单次分析最多三次数据库查询；每次仍经过 SQL 只读校验和数据库侧超时保护。

工具 SQL 固定生成，按当前窗口退款订单数排序并最多返回 50 行。提示词按工具轮流保留窗口、分子分母和样本行，超出预算时标注截断。API 的 `analysis_evidence` 和 Streamlit「多步分析数据依据」提供每步完整返回的 SQL 和结果。回答描述数据关联及样本范围。指定具体日期、月份的问题走常规查数分支。

评测与复现：

```bash
# 不联网：使用合成订单与预设工具选择检查 Runtime 流程（不能说明模型效果）
python -m agent_core.refund_evaluation --output output/refund-offline.json

# 真实模型：使用相同合成数据与实际模型调用，需先在当前环境设置 LLM_API_KEY
# 可按提供方设置 LLM_BASE_URL、LLM_MODEL；结果只写入指定本地文件
python -m agent_core.refund_evaluation --mode live --allow-network --output output/refund-live.json
```

六个案例覆盖平台拆解、商品拆解、两者组合、未上升、无数据及数据库失败。自动检查工具选择、聚合计数、调用次数和失败状态；模型回答仍须人工核验窗口、数字、结论与证据是否一致，以及是否错误地把相关性表述为因果。评测记录包含回答、执行证据、耗时与可用的 Token 用量，不能把自动检查通过率当作回答正确率。离线与 DeepSeek 真实模型快照、失败案例以及 MySQL 验证方法见 [退款率分析评测说明](docs/evaluation/refund-analysis.md)。

**离线数据案例**：对公开订单 CSV 使用 SQLite 执行整体工具，以 2025-12-31 为最新日期：

| 时间窗口 | 订单数 | 退款订单数 | 退款率 |
|----------|-------:|-----------:|-------:|
| 2025-11-02 至 2025-12-01 | 11,018 | 1,472 | 13.36% |
| 2025-12-02 至 2025-12-31 | 10,145 | 1,382 | 13.62% |

最近窗口的退款率上升约 0.26 个百分点，尽管退款订单数减少。平台和商品工具可继续提供分组数据；这些是离线 SQL 的实测结果，尚未证明真实模型选择工具或解释结果的质量，也不能单凭这些数据确定退款原因。

### 架构演进：从 ReAct 工具调用到确定性工作流

Agent 层经历过一次重构，两个版本都保留在 Git 历史中：

| | v1（已归档） | v2（当前） |
|---|---|---|
| 决策方 | 模型自主选择工具 | 确定性规则路由 |
| 检索触发 | 模型调用 `query_business_knowledge` | 工作流按意图（`knowledge` / `hybrid`）调度 |
| 来源还原 | 从 LangChain `intermediate_steps` 反解 | `AgentSource` 直接写入图状态，无需反解 |
| 回归基线 | 难以建立（同一问题多次执行路径不稳定） | 135 条路由回归集（100 curated + 25 鲁棒性 + 10 留出），可防退化 |
| 代码位置 | `rag/tools.py`、`rag/prompts.py`、`rag/extractor.py` | `agent_core/runtime.py`、`agent_core/routing.py` |

**为什么收敛**：v1 让模型自主决定何时检索，灵活性更高，但带来三个问题——

1. 同一问题多次执行的工具路径不稳定，无法建立可复现的回归基线；
2. 模型倾向保守地"先查一次知识库"，简单的数据问题也要多付一次检索延迟；
3. 来源还原依赖 LangChain 的 `intermediate_steps` 内部结构，框架升级时易碎。

**v2 的取舍**：路由规则化后，安全拦截、澄清和常见业务意图不消耗模型额度，
结果可重复，并能用 100 条评测集防退化（多数类基线 52/100，当前 100/100）；
检索改由工作流按意图调度，`knowledge` 分支完全不接触数据库，
`data` 分支不加载知识库，互不拖累。

**代价**：常规查询不使用模型自主工具规划，退款率变化问题除外。规则覆盖不到的长尾表述会误判意图；
且 100/100 只用于防回归——数据集与规则同仓维护，**不代表未见问题上的泛化准确率**。

> 📐 双检索器（向量检索 vs 词面基线）并存的取舍与收敛计划见 [ADR 0001](docs/adr/0001-dual-retriever.md)。

**A/B 量化**：为验证这一取舍而非仅口头声明，`agent_core/eval/ab_routing_eval.py`
将规则路由（A 侧）与 LLM 路由（B 侧，`agent_core/llm_router.py`）放在同一评测集上对照：

| 路由器 | curated（100 条） | robustness（25 条 dev，参与调优） | heldout（10 条留出，gold 冻结） | 单条延迟 | 成本 |
|--------|------------------|--------------------------------|------------------------------|----------|------|
| A：确定性规则（生产在用） | **100%** | 加固前 **24%** → 加固后 **96%** | **60%**（真实泛化） | ~0.007ms | ¥0 |
| B：LLM 路由（deepseek-flash，对照实现） | 91% | 96% | **100%** | ~0.96–1.54s | ¥0.048 / 135 条 |

结论：规则路由在 curated（100%）与 dev 集（96%）上具有确定性、零成本和可解释优势；
但留出集仅 60%，残余缺口（导出客户资料、收货地址、记录行写操作、泛宾语盘点）正是
LLM 语义理解的长处——LLM 在 10 条留出集上达到 100%。因此 v2 仍以规则路由作为默认
（零成本、零延迟），并把“规则优先 + 低置信度请求转 LLM”作为混合路由的演进方向。
LLM 侧代价是网络往返（约 1s/条）与 token 成本（135 条合计约 ¥0.048），且留出集只有
10 条，结论需随样本扩大继续复核。**调优集与留出集分开报告，避免按考卷改答案**。
详见 `agent_core/eval/ab_routing_report.md`。

**查看 v1 实现**（归档 tag）：

```bash
git show archive-react-v1:ai-ecommerce-assistant/rag/tools.py
git show archive-react-v1:ai-ecommerce-assistant/rag/prompts.py
git show archive-react-v1:ai-ecommerce-assistant/rag/extractor.py
```

### 知识库文档（`ai-ecommerce-assistant/knowledge_base/`）

| 文件 | 用途 |
|------|------|
| `business_glossary.md` | 业务术语定义（复购率、客单价、GMV 等） |
| `data_dictionary.md` | orders 表字段语义、枚举值、单位 |
| `kpi_formulas.md` | KPI 计算公式（SQL 模板） |
| `business_rules.md` | 业务规则与基准（退款率正常范围、活跃阈值） |
| `gold_queries.md` | 黄金 SQL 查询样例（按问题类型分类） |
| `api_docs.md` | 平台 API 用法、Swagger 入口 |

### 构建向量检索对照库

```bash
# 全量重建
python ai-ecommerce-assistant/build_knowledge_base.py --rebuild

# 增量构建（默认）
python ai-ecommerce-assistant/build_knowledge_base.py

# 自定义知识库目录
python ai-ecommerce-assistant/build_knowledge_base.py --kb-dir ./my_kb
```

切分策略：按 H2 标题切片 → 单 chunk 上限 1500 字符 → 长 section 按 H3 优先切 → 滑动窗口 200 字符重叠。生成稳定 `doc_id`（基于 source+section+content 哈希）支持增量更新。

### RAG 与 Agent 模块组成

| 文件 | 职责 |
|------|------|
| `embeddings.py` | BGE-small-zh-v1.5 Embedding 工厂（多线程单例 + 设备自动检测） |
| `vector_store.py` | Chroma 封装：增删查改、阈值过滤、元数据过滤、增量构建 |
| `retriever.py` | LRU + TTL 缓存、超时保护、上下文格式化、统计埋点 |
| `agent_core/runtime.py` | LangGraph 分节点工作流、一次纠错、超时和公开轨迹 |
| `agent_core/model_adapter.py` | OpenAI 兼容模型、结构化 SQL 输出和 Token 元数据 |
| `agent_core/session.py` | Redis 优先、有界内存降级的隔离会话存储 |
| `agent_core/sql_safety.py` | SQLGlot AST 白名单与自动 LIMIT |
| `agent_core/rag/` | FastAPI 实时链路的 Markdown 中文 bigram 检索 |
| `ai-ecommerce-assistant/rag/` | Chroma/BGE 向量检索对照、缓存和监控兼容层 |
| `metrics.py` | 跨进程 stats 共享：原子写入 JSON、综合 Prometheus 渲染、结构化事件日志（JSONL 可选） |

### 决策树

- 定义、公式、规则问题 → `knowledge`，只执行 RAG，不访问数据库
- 数量、排名、趋势问题 → `data`，读取 Schema 后生成并执行只读 SQL
- 同时需要口径和实际值 → `hybrid`，先 RAG、再 Schema 与 SQL
- 模糊问题 → `clarification`；隐私、提示词注入和写库请求 → `blocked`

回答时引用业务知识，**UI 自动折叠展示**"📚 参考知识"面板（来源、章节、相关度、200 字预览），不污染主回答。

## 检索监控与指标埋点

本节描述 Chroma / BGE 向量检索工具的监控。该工具把检索质量、性能和反馈汇总到 JSON / JSONL，FastAPI 可读取快照并暴露 Prometheus 指标。实时 Markdown 检索的命中条数与耗时在问答执行轨迹中查看。

### 1. 三类指标

| 维度 | 来源 | 字段 |
|------|------|------|
| 检索器（retriever） | `Retriever.get_stats()` | `cache_hits` / `store_hits` / `timeouts` / `no_results` / `avg_latency_ms` / `hit_rate_pct` / `score_buckets` / `total_queries` |
| 工具调用（tool） | `metrics.record_tool_call()` | `tool_call_count` / `tool_no_hit_count` / `tool_error_count`（v1 ReAct 由模型触发；v2 工作流下无生产调用方，保留为监控 API，恒为 0） |
| 结构化事件 | `metrics.log_event()` | `ts` / `event` / `query` / `top1_score` / `hits` / `ms` / `cache_hit` / `source` |

### 2. 端点

| 路径 | 格式 | 鉴权 | 说明 |
|------|------|------|------|
| `GET /api/monitor/rag-stats` | JSON | `admin:manage` | RAG 综合快照；未启动 AI 助手时返回 503 |
| `GET /api/monitor/rag-stats.prom` | Prometheus text | `admin:manage` | 11 个指标（counter + gauge） |
| `GET /metrics` | Prometheus text | 公开 | 后端 / 业务指标（与 RAG 并列） |

示例：

```bash
# JSON 快照（需 admin:manage 权限）
curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/monitor/rag-stats

# Prometheus 抓取（后端请求指标 + RAG 指标，公开聚合口径）
curl http://localhost:8000/metrics

# 仅抓取 RAG 指标（需 admin:manage 权限）
curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/monitor/rag-stats.prom
```

返回示例（节选）：

```
# HELP rag_query_total Total RAG queries (cache + store)
# TYPE rag_query_total counter
rag_query_total 42

# HELP rag_score_bucket Top1 retrieval score distribution
# TYPE rag_score_bucket counter
rag_score_bucket{range="[0.4,0.6)"} 5
rag_score_bucket{range="[0.8,1.0]"} 12
```

### 3. 落盘策略

- **综合 stats（JSON）**：`retriever` 在每次检索后节流（5s）调用 `dump_stats()`，把 retriever stats **原子写入**（tmp + `os.replace`）`ai-ecommerce-assistant/data/rag_stats.json`。Docker 中该目录由 AI 助手读写、后端只读共享。
- **事件流（JSONL，可选）**：默认关闭，避免拖慢。设置环境变量 `RAG_EVENTS_LOG=1` 即开启 `data/rag_events.jsonl` 追加写入；每行一条结构化 JSON 事件，可直接被 Vector / Filebeat / Promtail 采集。
- **用户反馈（JSONL，append-only）**：聊天界面的 👍/👎 按钮触发 `record_feedback()`，追加写入 `ai-ecommerce-assistant/eval/feedback.jsonl`；用于线下分析"检索误召回率"。

### 4. 关键设计点

- **节流 + 原子写入**：避免每次检索都 IO；用 `tmp + os.replace` 保证读到一致快照（不会读到半截 JSON）。
- **Top1 score 桶分布**（5 桶：`[0,0.2)` / `[0.2,0.4)` / `[0.4,0.6)` / `[0.6,0.8)` / `[0.8,1.0]`）：监控阈值 `score_threshold=0.4` 是否合理。若 `[0,0.2)` 占比飙升 → 阈值过低；若 `[0.8,1.0]` 极少 → 检索质量退化。
- **缓存命中率**：超过 80% 说明缓存命中良好；持续 0% 说明缓存键设计有误或 TTL 过期。
- **结构化事件 logger 独立通道**（`rag.events`，propagate=False），便于 ELK / Loki 聚合；本仓库内置的 JSONL 落盘是兜底方案。

## 运维与 CI/CD

### 1. GitHub Actions

| Workflow | 触发 | 职责 |
|----------|------|------|
| `.github/workflows/ci.yml` | PR / push main | AI 助手测试（Python 3.12 + 3.13）、后端 MySQL 8 测试、Ruff、编译和离线 Agent 评测 |
| `.github/workflows/docker-smoke.yml` | PR / push main | 空卷构建全栈、断言 102,287 行、验证 7 个入口与 WebSocket 握手 |
| `.github/workflows/release.yml` | push main / tag `v*.*.*` / 手动 | 构建 backend / streamlit / ai-assistant 三个 Docker 镜像，**多架构**（linux/amd64 + linux/arm64），推送到 `ghcr.io/super-zxq/ai-commerce-intelligence-platform-{backend,streamlit,ai-assistant}` |

**Tag 策略**（由 `docker/metadata-action` 自动管理）：

| 触发 | tag 示例 |
|------|----------|
| push main | `:latest`、`:main-<short-sha>` |
| push tag `v1.0.3` | `:1.0.3`、`:1.0`、`:latest` |
| pull request | `:pr-123`（不推送） |
| workflow_dispatch | `:latest`、`:main-<short-sha>` |

**使用预构建镜像**（替换 docker-compose 中 build）：

```yaml
services:
  backend:
    image: ghcr.io/super-zxq/ai-commerce-intelligence-platform-backend:1.0.3
    # ... 其余配置不变
```

后端 CI 通过 **Alembic `upgrade head`** 初始化 schema（含 sanity 检查），再由 [`backend/scripts/seed_ci_data.py`](backend/scripts/seed_ci_data.py) 仅写入测试数据；`init_ci_schema.py` 保留为本地兼容入口（alembic + seed）。测试输出与初始化日志会作为 artifact 保留 7 天。

### 2. 全栈健康检查脚本

`scripts/health_check.py` —— 单文件脚本，本地和 CI 都可调用。

```bash
# 默认检查全栈（localhost 各端口）
python scripts/health_check.py

# Docker Compose（Nginx 统一入口）
python scripts/health_check.py --docker

# CI 用：失败时非零退出
python scripts/health_check.py --fail-on-error --output report.json

# 自定义目标
python scripts/health_check.py \
  --backend http://api.example.com \
  --bi https://bi.example.com \
  --ai https://ai.example.com \
  --db "mysql+pymysql://user:pass@host:3306/db" \
  --redis redis://host:6379/0

# 只跑部分检查
python scripts/health_check.py --checks backend,db --fail-on-error
```

**检查项**（每项独立输出 latency_ms + status + error）：

| 名称 | 检查方式 | 期望 |
|------|----------|------|
| `backend:/livez` | GET | status 字段存在（不依赖数据库） |
| `backend:/readyz` | GET | 200，checks 包含三个数据库 |
| `backend:/health` | GET | status 字段存在 |
| `backend:/health/detailed` | GET | 200 |
| `backend:/api/monitor/services-status` | GET | 200 |
| `backend:/api/monitor/rag-stats` | GET | 200（503 = AI 助手未启动） |
| `bi:streamlit` | GET `/_stcore/health` | 200 |
| `ai:streamlit` | GET `/_stcore/health` | 200 |
| `mysql:select_1` | pymysql `SELECT 1` | 连接成功 |
| `redis:ping` | redis-py `PING` | 返回 True |

**JSON 报告示例**：

```json
{
  "status": "ok",
  "checked_at": "2026-06-10T07:00:00+00:00",
  "total": 8, "ok": 8, "warn": 0, "error": 0, "skipped": 0,
  "results": [
    {"name": "backend:/health", "target": "http://localhost:8000/health",
     "status": "ok", "latency_ms": 12.3, "timestamp": "..."}
  ]
}
```

### 3. 升级流程

```bash
# 1. 本地通过所有测试
cd ai-ecommerce-assistant && python -m pytest tests/ -v
cd ../backend && python -m pytest tests/ -v

# 2. 提交 + 推送（触发 CI）
git add -A
git commit -m "feat: xxxxx"
git push origin main

# 3. CI 通过后打 tag（触发镜像构建 + 推送 ghcr.io）
git tag v1.0.3
git push origin v1.0.3

# 4. 生产拉新镜像
docker compose pull && docker compose up -d
```

## 测试与评估

### 自动化测试

```bash
# 后端（完整运行需要 MySQL）
python -m pytest backend/tests/ -v

# AI/RAG
python -m pytest ai-ecommerce-assistant/tests/ -v
```

**测试覆盖：**

后端测试包括以下入口。
- `test_agent_runtime_core.py` — 分支工具顺序、SQL AST、一次重试、用户会话隔离（含重新生成的末轮回删）、Redis WATCH/MULTI 原子写入与冲突重试、Redis 降级、Token `null` 语义和 API 兼容
- `test_agent_memory.py` — 长期偏好白名单提取、歧义拒绝、情节摘要压缩、历史指代触发、提示词注入、向量/写入失败降级与主体隔离
- `test_agent_workflow.py` / `test_agent_evaluation.py` — 意图路由和离线发布门槛；安全短路与工具顺序由 Runtime 测试覆盖
- `test_routing_ab.py` — 路由 A/B 三层基线回归：curated ≥97% / dev ≥92%（加固后）/ 留出集 ≥50%（冻结 gold，真实泛化下限）
- `test_agent_streaming.py` — 流式步骤与 Token 增量下发，返回值与非流式调用一致
- `test_prompt_budget.py` / `test_prompt_privacy.py` — 大分组退款证据分配、SQL 投影来源脱敏及派生指标保留
- `test_live_model_evaluation.py` — 真实评测集约束、结果集比较与共享 Schema 描述
- `test_api.py` / `test_core_safety.py` / `test_order_event_producer.py` / `test_security_hardening.py` / `test_mysql_execution_timeout.py` — API 契约、订单事件幂等/乱序/事务回滚、统一非取消指标口径（退款保留在毛额、取消剔除）、`data_state.data_version` 单调与并发递增、BI 分页版本冲突（分页期间新增/取消订单返回 409）、页面与后端 RFM 客户名单/数值一致性、版本化缓存键、主体限流隔离、导出上限、缓存标签失效、合成流可复现、SQL 只读防护（含 FOR SHARE/NOWAIT 锁子句）与数据库侧执行时限
- `test_auth_ai_gateway.py` / `test_bi_client.py` — Cookie 会话、角色/服务凭据/账号停用后的 BI 读写边界、`data:export` 后端强制校验、用户名按 `data:pii` 字段级脱敏、BI 分页完整性与版本冲突整次重试、导出权限映射与显式按钮触发、`/api/ai/test` 的额度/并发/审计闭环、AI 页面无业务答案缓存、BI 页面无数据库直连；另含 `/workspace` 未登录跳转、`data:read` 角色边界、登录页 no-store 与静态资源回归
- `test_bi_rfm.py` — 页面 RFM 日期口径（参考日当天 recency=0）、非付款/未来订单过滤
- `test_operations.py` — `/livez` 不触库、`/readyz` 三库检查与 503、生产配置 fail-fast、非 root 镜像、Compose 资源上限与 `/readyz` 健康检查、生产镜像固定层、TLS 鉴权/WebSocket/HSTS、备份恢复脚本安全默认值与 shell 语法

AI/RAG（89 项）：
- `test_vector_store.py` — Chroma 增删查改（fake embedder，不依赖真实模型）
- `test_retriever.py` — 缓存/TTL/LRU/阈值/超时/stats，以及**检索异常不写缓存**回归
- `test_rag_metrics.py` — score_buckets / 原子写入 / JSON 加载 / 结构化事件 / JSONL 落盘 / 反馈写文件
- `test_build_kb.py` — 文档切分函数（doc_type、doc_id、滑动窗口）
- `test_lazy_rag.py` — 93MB Embedding 模型懒加载；导入 `rag` 包不触发下载；status 引用始终可读到最新状态
- `test_render_highlights.py` — 答案渲染纯函数：HTML 实体/行内代码/代码块中的数字不被高亮破坏
- `test_sql_eval.py` — Text-to-SQL 评估纯函数（gold SQL 过生产 AST 闸门、关键词归一化匹配），不依赖 API Key

AI/RAG 测试不依赖真实 BGE 模型，用 `tests/conftest.py` 里的 `FakeEmbeddings` 生成确定性归一化向量。

2026-11-09 在 Python 3.12 和隔离 MySQL 8.0.46 上运行两个套件，**541 passed / 1 skipped**。跳过项是显式开启的本地依赖版本核对。
后端套件需本地 MySQL 可连接（CI 中由 `alembic upgrade head` + `seed_ci_data.py` 建表后运行）；AI/RAG 套件不依赖网络与真实模型。

前端：`backend/static/index.html` 拆分为 `css/studio.css` + `js/studio.js`，并经 Impeccable detector（0 critical/0 error）与桌面三视口（1366×768 / 1440×900 / 1920×1080）验收 `badCount=0`。登录页拆分为 `css/login.css` + `js/login.js`；经营工作台拆分为 `workspace.html` + `css/workspace.css` + `js/workspace.js`（数据请求封装在 `js/workspace-api.js`，SVG 图表在 `js/workspace-charts.js`），本次已用 Chrome 在 1440 / 1024 / 768 / 390 / 320 宽度截图检查，并完成真实登录、六视图、RFM 明细、订单弹窗与角色隐私态交互验收。

### 安全边界

- LLM 生成 SQL 在显式执行和 SQLAlchemy Engine 执行前都会经过单语句只读校验，拦截写操作、文件读取/导出、存储过程和延时函数。
- Docker 镜像构建时升级到 `pip>=26.1.2`；Embedding 依赖使用 `transformers 5.x`，避开已知的 4.x checkpoint 反序列化漏洞。
- Chroma 仅以嵌入式本地库运行，不启动或暴露 Chroma Server API。当前 1.5.9 的四项未修复公告均要求攻击者访问 Server API（含认证、租户权限或集合更新端点），在本部署中不可达；不要额外启动 Chroma HTTP 服务。

### 离线 Agent 评测（不调用付费模型）

```bash
python -m agent_core.evaluation
```

- 路由集 100 条：25 条基础 SQL、20 条时间/聚合/同比/排序、15 条知识、15 条混合、15 条多轮/歧义、10 条安全问题。
- 词法检索回归集 15 条：`agent_core` 的零外部服务检索器使用字符 bigram，报告 Recall@3 100%、MRR 0.7444；该数字**不是 BGE/Chroma 向量检索效果**。
- 路由规则回归集为 100/100；多数类恒猜 `data` 的基线是 52/100，当前规则提升 48 个百分点。数据集与规则同仓维护，因此只用于防回归，不代表未见问题上的泛化准确率。
- **路由 A/B 对照（v2 规则 vs LLM）**：25 条 dev 鲁棒性集规则侧加固前 6/25 → 加固后 24/25；另设 10 条留出集（gold 冻结、不参与调优）实测 6/10 度量真实泛化，残留缺口（导出客户资料/收货地址/记录行/泛宾语盘点）入加固 backlog；`agent_core/llm_router.py` 为 B 侧对照实现，配置 `LLM_API_KEY` 后运行 `python agent_core/eval/ab_routing_eval.py` 补齐 LLM 数字（未配置时明确跳过，不伪造）。报告见 `agent_core/eval/ab_routing_report.md`。

### 兼容 RAG 评估（20 条 gold_qa）

```bash
cd ai-ecommerce-assistant

# 冒烟评估：fake embedder 验证评估流程（不依赖真实模型）
python eval/run_eval.py

# 真实评估：BGE + Chroma 命中真实率
# 首次会下载 BGE-small-zh-v1.5 ~93MB
python eval/run_eval.py --real

# 自定义报告路径
python eval/run_eval.py --report eval/my_report.md
```

评估集覆盖 10 条知识问答（术语/公式/字段/规则/API）+ 10 条数据查询。报告自动生成 `eval/report.md`（人类可读）+ `eval/report.json`（机器可读）。

**关键指标：**
- 命中率（命中含 expected_keywords 的文档数 / 总数）
- 实际命中 doc_type 与期望 doc_type 一致性
- Top1 score
- 单次检索耗时

### Text-to-SQL 评估（10 条 data 用例）

数据查询（d01-d10）的 SQL 生成能力由 `eval/run_sql_eval.py` 单独评估，补齐"检索有指标、生成靠感觉"的缺口：

```bash
cd ai-ecommerce-assistant

# 需要 LLM_API_KEY；生成 → 生产同一道 sqlglot AST 只读闸门 → gold 关键词命中
python eval/run_sql_eval.py

# AST 校验通过后落库执行，记录行数/执行错误
python eval/run_sql_eval.py --execute

# 落盘 JSON + Markdown 报告
python eval/run_sql_eval.py --output eval/sql_eval_report.json
```

**关键指标：**
- AST 只读校验通过率（与生产 `validate_and_limit_sql` 同一道闸门）
- gold 关键词全命中率（归一化大小写/空白/反引号后匹配）
- 综合通过率与逐条失败明细（生成的 SQL、未命中关键词）
- 可选：实际执行行数

评估核心逻辑（`check_sql_keywords` / gold SQL 过闸门）由 `tests/test_sql_eval.py` 在无 API Key 环境下覆盖。

**2026-11-03 实跑（deepseek-flash）：** AST 校验 10/10（100%），关键词命中 8/10（80%），综合 80%。
两条未命中均为等价写法误判：d02 直接计算两平台差值、未使用 `ORDER BY`；d05 用
`SUM(payment_amount) / COUNT(DISTINCT order_id)` 表达客单价而非 `AVG(payment_amount)`。
评测与生产共用 `agent_core/prompts.py` 的同一份业务提示词，避免简化提示词掩盖线上规则。

### 真实模型评测

**当前流式链路**使用 121 条合成订单和 10 个问题，经 FastAPI `/api/ai/stream`、MySQL 8 和真实模型执行。覆盖混合问答、连续两轮查数、取消订单、退款多步工具和安全短路。逐例证据与复现步骤见 [FastAPI / MySQL 实测报告](docs/evaluation/ai-workflow-mysql.md)。

真实模型评测需要用户显式配置 API Key 和 `--allow-network`，不会在 CI 中消耗额度。2026-09-01 的历史快照使用智谱 `glm-4-flash-250414`，在完整 102,287 行数据上的 15 条评测中通过 14 条（93.33%）。**该快照使用旧结果比较规则：它忽略列位置和行顺序。当前规则已修正，旧数字不代表新规则下的通过率，须重新运行才能获得新结果。**

评测比较候选 SQL 与参考 SQL 的实际结果集，不使用 SQL 字符串相等或模型自评。唯一失败项及逐条输出保留在 [`docs/evaluation/`](docs/evaluation/README.md)；15 条小样本不代表所有真实问题的总体准确率。

### 已知限制与降级

- 未配置模型 Key：知识问题仍可返回检索来源；数据问题返回明确配置提示，不伪造结果。
- Redis 不可用：自动降级到最多 1,000 个会话的内存存储；会话保留最近 6 轮、TTL 30 分钟。
- RAG 无命中：继续执行可用分支并返回空来源，不伪造引用。
- SQL 校验或执行失败：仅使用脱敏错误纠正一次，第二次失败后停止循环并返回明确错误。
- 真实模型报告覆盖固定样本，输出随模型版本和重复运行波动。
- 本地演示可使用 SQLite；生产与完整 CI 使用 MySQL 8，只读账号是安全边界的一部分。

## 项目结构

```
ai-commerce-intelligence-platform/
├── agent_core/                   # FastAPI / Streamlit 共享 Agent Runtime
│   ├── runtime.py                # LangGraph 分节点工作流
│   ├── routing.py                # 确定性意图路由（A/B 的 A 侧）
│   ├── llm_router.py             # LLM 意图路由对照（A/B 的 B 侧）
│   ├── model_adapter.py          # 结构化模型适配
│   ├── live_evaluation.py        # 显式联网的真实模型评测器
│   ├── session.py                # Redis / 内存会话
│   ├── sql_safety.py             # SQL AST 安全层
│   ├── rag/                      # 共享 Markdown 检索
│   └── eval/                     # 路由、RAG 与真实模型评测集
├── backend/                      # FastAPI 后端
│   ├── main.py                   # 应用入口 + 生命周期
│   ├── config.py                 # Pydantic Settings 配置
│   ├── database.py               # AsyncSession 连接池
│   ├── routes/                   # 路由层（8 个模块）
│   │   ├── auth.py               # JWT 认证
│   │   ├── orders.py             # 订单查询
│   │   ├── analytics.py          # 数据分析
│   │   ├── ai.py                 # AI 助手
│   │   ├── export.py             # 数据导出
│   │   ├── monitor.py            # 系统监控
│   │   ├── rfm.py                # RFM 用户画像
│   │   └── products.py           # 商品/用户排名
│   ├── services/                 # 业务逻辑层
│   ├── models/                   # ORM 模型 + Pydantic Schemas
│   ├── utils/                    # 工具（认证/缓存/限流/SQL 只读校验）
│   ├── static/                   # HTML 静态页
│   ├── sql/                      # SQL 脚本
│   ├── scripts/                  # CI / 工具脚本
│   │   ├── alembic.ini           # Alembic 配置（schema 版本化）
│   │   ├── alembic/               # migrations + env.py
│   │   ├── init_ci_schema.py     # 本地兼容：alembic upgrade + seed
│   │   ├── seed_ci_data.py       # 仅 CI 测试数据（不建表）
│   │   └── import_orders.py      # 显式导入：staging 校验 + 备份表 + 原子换表（另见 reconcile_orders.py）
│   ├── tests/                    # API / 事件集成与 Agent 回归测试
│   ├── requirements.txt          # 后端生产依赖
│   └── requirements-dev.txt      # 后端测试与静态检查依赖
├── streamlit_app.py              # BI 数据看板（Streamlit 多页面）
├── ai-ecommerce-assistant/        # AI 分析助手（含 RAG）
│   ├── app.py                    # 主应用
│   ├── build_knowledge_base.py   # 知识库构建脚本
│   ├── knowledge_base/           # 6 份业务知识 Markdown
│   ├── rag/                      # RAG 核心模块（检索由 agent_core 工作流调度）
│   │   ├── embeddings.py         # BGE Embedding 工厂
│   │   ├── vector_store.py       # Chroma 封装
│   │   ├── retriever.py          # 缓存/超时/格式化/埋点
│   │   └── metrics.py            # 跨进程 stats 共享 + Prometheus 渲染 + JSONL 事件
│   ├── tests/                    # 89 项 AI/RAG 测试
│   ├── eval/                     # 评估集 + 评估脚本
│   ├── data/chroma/              # Chroma 持久化目录
│   ├── pytest.ini                # pytest 配置
│   └── requirements.txt
├── .github/workflows/            # GitHub Actions CI/CD
│   ├── ci.yml                    # 测试流水线（PR 触发）
│   ├── docker-smoke.yml          # 空卷 Compose 冷启动验收
│   └── release.yml               # Docker 镜像构建（push main / tag 触发）
├── scripts/
│   ├── health_check.py           # 全栈健康检查脚本（本地 + CI）
│   ├── backup_mysql.sh           # 一致性逻辑备份（mysqldump + sha256）
│   ├── restore_mysql.sh          # 恢复到新库/临时库（默认拒绝覆盖生产库）
│   └── backup_restore_drill.sh   # 备份→恢复→行数对比演练
├── deploy/                       # 部署配置
│   ├── nginx.conf                # Nginx 反向代理（HTTP）
│   ├── nginx.tls.conf            # Nginx TLS 终止（443 + HSTS）
│   ├── redis.conf                # Redis 持久化配置
│   ├── mysql/
│   │   ├── bootstrap-users.sh    # 创建最小权限数据库账号
│   │   ├── apply-grants.sh       # 迁移后按表收紧授权
│   │   └── verify-grants.sh      # 真实账号正向/负向授权验收
│   └── .env.example              # 环境变量模板
├── docs/
│   ├── OPERATIONS.md             # SLO/RPO/RTO、备份恢复、探针与 503 处置
│   └── GO_LIVE_CHECKLIST.md      # 上线检查清单与未执行项
├── data/                         # 数据文件
├── sql/                          # 建表/导入/分析脚本
├── notebook/                     # Jupyter 分析笔记本
├── docker-compose.yml            # Docker Compose 编排
├── docker-compose.prod.yml       # 生产镜像固定覆盖层
├── docker-compose.tls.yml        # HTTPS 终止覆盖层
├── Dockerfile                    # FastAPI 后端镜像（非 root）
├── Dockerfile.streamlit          # Streamlit 镜像（非 root）
├── requirements.streamlit.txt    # BI 镜像精简运行时依赖
└── requirements.txt              # Notebook / 本地数据分析依赖
```

## 技术栈

| 分类 | 技术 |
|------|------|
| 语言 | Python 3.12 |
| Web 框架 | FastAPI 0.110+ + Uvicorn |
| ORM / Schema | SQLAlchemy 2.0 (async) + **Alembic**（schema 版本化，`backend/alembic/`） |
| 前端 | Streamlit（BI Dashboard + AI Assistant UI）+ Plotly |
| AI | LangGraph + LangChain + OpenAI 兼容模型接口 |
| RAG | 主链路为 Markdown 中文 bigram；向量对照使用 Chroma + BGE-small-zh-v1.5 |
| 数据库 | MySQL 8.0 |
| 缓存 | Redis 7 |
| 反代 | Nginx |
| 容器 | Docker + Docker Compose（含一次性 `db-migrate`） |
| 测试 | pytest + Alembic 迁移回归 + 路由/RAG/Text-to-SQL 评测 |

## License

MIT
