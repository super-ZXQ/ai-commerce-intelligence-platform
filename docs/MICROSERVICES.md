# 微服务部署与验收

```mermaid
flowchart LR
    User --> Nginx
    Nginx --> Portal
    Nginx --> Identity[认证服务]
    Nginx --> Commerce[经营服务]
    Nginx --> Agent[AI 服务]
    Nginx --> BI[Streamlit 看板]
    Nginx --> AIUI[Streamlit AI 界面]
    Commerce -->|权限核验| Identity
    Agent -->|权限核验| Identity
    Agent -->|只读订单查询| Commerce
    Identity --> IdentityDB[(认证 schema)]
    Commerce --> OrderDB[(订单 schema)]
    Agent --> AgentDB[(AI schema)]
    Worker[导入 worker] --> OrderDB
```

## 本机新装

复制 `deploy/.env.example` 到隔离环境，并在该环境补充 `IDENTITY_DB_NAME`、`AGENT_DB_NAME`、`IDENTITY_DB_PASSWORD`、`AGENT_DB_PASSWORD`、`IDENTITY_CLIENT_KEY`、`ORDER_QUERY_KEY`。两个内部凭据分别生成独立的随机值。启动命令如下。

```sh
docker compose -f docker-compose.yml -f docker-compose.services.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.services.yml --profile data-import run --rm data-import --mode bootstrap
```

使用 `NGINX_PORT=127.0.0.1:18089` 可将入口绑定到本机。认证与 AI 分别使用独立 MySQL schema 和表级账号。AI 运行时没有订单库账号，订单查询由经营服务执行。认证、经营、AI 容器可分别用 `--scale identity-api=2 --scale commerce-api=2 --scale ai-api=2` 验证多副本。保留单个导入 worker。BI 界面可用 `--scale streamlit=2` 扩容，网关按已验证的账号保持看板连接亲和。使用内置 TLS 时，最后叠加 `docker-compose.services.tls.yml` 并配置证书。

销售与 RFM 看板使用后台刷新的聚合快照，页面数据以响应的 `data_version` 为准，快照最多复用 15 秒。订单查询和事件账本仍读取实时业务库。容量验收环境把 MySQL 分配为 4 vCPU，并关掉 SQL 调试日志。

## 旧库切换与回滚

1. 记录旧镜像和 Compose 项目名，排空校验与导入任务，停止对旧后端的写入。对整个 MySQL 卷或三个相关 schema 做一致性备份，并在隔离环境验证恢复。
2. 使用同一个 Compose 项目及 MySQL 数据卷启动微服务。迁移任务保留旧表，将认证和 AI 数据复制到目标 schema。迁移记录避免再次部署时覆盖已切换的数据。核对行数、旧令牌、角色权限、账本、审计和记忆。
3. 回滚时停止门户、三个 API 和导入 worker。使用 `docker compose -f docker-compose.yml -f docker-compose.services.yml run --rm --no-deps db-split python -m backend.scripts.split_service_databases --rollback` 将认证、AI 和审计数据回写到原结构。
4. 核对回写成功后使用原 Compose 与记录的镜像启动旧服务。随后使用旧令牌验证读权限，用新写入的数据验证回写结果。订单和事件始终在原库里。旧库回滚期间的 AI 日额度以现有审计记录核算。

## 测试

`load/services_load.py` 从标准输入读取隔离环境的测试令牌。默认以 30 请求/秒访问本地网关，统计按接口分组的 P95 和全部 HTTP 状态。测试令牌、密码和用户名清单保存在隔离环境。

`load/fake_model_entry.py` 可作为验收镜像的临时挂载入口。它保留 Agent 流式协议、真实订单 SQL、额度和审计，以固定延迟替代外部模型。使用 `load/services_ai_check.py` 检查 20 路流、同一账号并发限制和槽位回收。

## 2026-12-10 本机验收记录

验收使用独立的 Docker 项目和 MySQL 卷，以 102,287 条公开样本订单起步。运行三个业务服务和 BI 界面的各两个副本，MySQL 单实例分配 4 vCPU。负载通过同一 Nginx 入口发出。混合流量约为 96% 读取、3% 模拟 AI 问答和 1% 合成订单事件。

账号构成为 **270 个 BI 读取（viewer）+ 20 个 AI 分析（analyst）+ 10 个订单写入（ingest）= 300 个账号**。`services_load.py` 输出的 `accounts` 字段是这三类之和，因此"300 账号"与"270 个 BI 账号"描述的是同一套负载，不是两组数据。

两档负载均在 keepalive 修复后的同一镜像上连续运行，除 30 秒预热外未做额外调优。**压测前已重置测试账号的当日 AI 额度**，否则 429 会污染失败率（见「AI 每日额度的存储位置」）：

| 场景 | 请求或会话结果 | 实测延迟 |
|---|---|---|
| 300 账号（270 BI + 20 AI + 10 ingest），30 RPS 持续 15 分钟 | 27,000 请求全部成功，0 个 5xx、0 个 429 | 销售看板 P95 321.6 ms，订单列表 P95 257.7 ms，销售总览 263.0 ms，销售趋势 94.7 ms，RFM 看板 P95 432.1 ms，RFM 总览 504.4 ms，事件写入 240.3 ms |
| 同上账号构成，60 RPS 持续 1 分钟 | 3,600 请求全部成功，0 个 5xx、0 个 429 | 销售看板 P95 444.0 ms，订单列表 P95 421.2 ms，销售总览 281.9 ms，销售趋势 125.9 ms，RFM 看板 P95 505.9 ms，RFM 总览 563.3 ms，事件写入 96.0 ms |
| 270 个真实 BI WebSocket 首屏 | 270 个会话全部完成，按每秒 5 个会话连接 | 从握手至服务端首屏执行完成 P95 0.183 s |
| 两个 AI 副本，模拟模型 20 路流 | 20 路完成。同账号并发返回 429，释放后可重用槽位 | 首 token P95 2.254 s |

门槛判定：两档脚本退出码均为 0。常用 BI 与订单接口 P95 最高 444.0 ms（上限 500 ms），RFM 最高 563.3 ms（上限 2 s），两档失败率均为 0%（上限 1%，429 与 5xx 计入）。数据一致性：压测期间订单增加 315 条、事件账本增加 315 条，两者增量一致；按 `order_id` 反查合成事件均能找到对应订单，孤儿事件为 0；压测期间网关零 5xx。

**预热是验收的前提。** 重建容器后不预热直接压测，连接池全冷，订单列表与销售看板 P95 会跌到 520–540 ms；预热 30 秒后即回到 343 / 358 ms。引用验收数据时必须说明是否预热。

旧数据演练覆盖迁移、切换后的身份与 AI 写入、回写和二次切换。导入演练确认 worker 停止时任务可持久化，重启后继续校验和执行，重复提交只导入一次。数据库授权检查确认认证账号无法读取订单或 AI 审计。HTTP 和 TLS 网关配置通过 Nginx 语法检查。自动化包含 465 项后端用例（462 通过、3 项按环境跳过）、89 项 AI 助手用例，以及可手动触发的完整容量 GitHub Actions 工作流。

最终版本的故障隔离验收确认监控能识别三个业务服务各两个副本，AI 流响应与网关请求 ID 一致。停止两个 AI 副本时，认证、BI 和核心就绪探针正常，重启后 AI 恢复。

## AI 每日额度的存储位置

额度**不在** `ai_query_audit`，而在 `ai_commerce_agent.ai_daily_usage`（主键 `principal_name` + `usage_date`，另有 `used_count` 与 `initialized`）。`_reserve_daily_quota()` 的顺序是：行不存在则插入 0；`initialized=0` 时用 `daily_quota_used()`（审计表当日非 `denied` 行数）播种并置 1；此后只靠 `UPDATE ... WHERE used_count < limit` 的行锁准入。

因此**重置额度必须两张表都清**：只清审计表无效，因为 `initialized=1` 之后不再回查审计表。正确顺序是备份 → 校验可还原 → 删审计表当日行 → 删 `ai_daily_usage` 当日行；下次请求会重新插入并从已空的审计表播种为 0。默认上限 `AI_DAILY_REQUEST_LIMIT=200`。

压测账号 `load-only-analyst-*` 在一轮会话里很容易用满 200 次，表现为 `/api/ai/stream` 返回 `AI_DAILY_QUOTA_EXCEEDED`。这是设计保护而非缺陷，但会让失败率虚高，验收前需先重置。

## CI 上的容量验收：延迟门槛不适用于托管 runner

首次在默认分支以 `workflow_dispatch` 触发完整容量验收（运行 `48483171652`，提交 `a1259c7`）时，15 分钟档因 P95 超标失败。用同一代码、同一脚本、同一档位在本机复跑做对照：

| 接口 | 本机 P95 | CI P95 | 倍数 |
|---|---|---|---|
| 销售看板 | 317.2 ms | 1170.3 ms | 3.7× |
| 订单列表 | 251.9 ms | 1209.6 ms | 4.8× |
| 销售趋势 | 96.2 ms | 1005.4 ms | 10.4× |
| 销售总览 | 255.4 ms | 1949.7 ms | 7.6× |
| RFM 看板 | 428.3 ms | 1260.0 ms | 2.9× |

两边栈构成一致（都是基础栈加三服务双副本），差别只在算力：本机是 M5 8 核，CI 是 4 vCPU 的 `ubuntu-latest`，且**压测进程与整个栈同机争抢 CPU**。CI 上单个 `/api/orders` 请求就要 983 ms。

结论与处理：延迟 SLO 需要独占机器，托管 runner 做不到。因此 `services_load.py` 新增 `--skip-latency-gate`，工作流在 CI 上用它只报告 P95 而不据此判定；**失败率门槛仍然生效**，可用性回归依旧会让步骤失败。门槛逻辑抽成 `acceptance_passed()` 纯函数，并由 `test_operations.py::TestLoadAcceptanceGate` 锁定「放开延迟不得连带放松失败率」。

CI 上最终实测（运行 `48504761563`，提交 `b946ed7`，**全部步骤 success**）：

| 检查 | 结果 |
|---|---|
| AI 20 路流 | 20 路全部完成，首 token P95 2.537 s，同账号并发 429，槽位可复用 |
| WebSocket 首屏 | 270/270 完成，render P95 1.093 s，无错误 |
| 30 RPS × 15 分钟 | 26,915 成功 / 85 个 503，失败率 **0.315%**（低于 1% 门槛），P95 700–1407 ms |

在此之前有两轮失败，根因分别是网关上游 IP 陈旧与 Redis 连接池打满，见下。

**60 RPS 峰值档不在 CI 执行**：runner 上实测只能跑到 35.36 RPS，失败率 42.7%、P95 14–36 秒，整栈被压垮。在 CI 保留只会让工作流长期为红、失去回归意义，该档必须在独占机器上验收（本机同档 3,600 请求零失败）。CI 保留 30 RPS 档并继续卡失败率，可用性回归仍会被捕获。

**竞态一：网关上游 IP 陈旧。** 容量步骤会用 `model.yml` 重建 `ai-api`，容器 IP 随之改变，而 nginx 的 `resolver` 有效期是 10 秒，在重新解析前仍把请求打到旧 IP，表现为 `connect() failed (111: Connection refused)` 与随后的 404，使 AI 20 路检查在容器健康时整体失败。上一轮通过只是时序侥幸。现在 `up` 之后重载 nginx 让上游立即重新解析。

**缺陷二：Redis 连接池上限过低。** 由新增的限流告警定位到：共享限流与看板缓存的 Redis 客户端都没有声明 `max_connections`，而 redis-py 的默认值只有 **100**，低于峰值在途并发（压测允许 200 路）。算力受限时请求堆积，池被打满后抛 `MaxConnectionsError: Too many connections`，限流按 fail-closed 把整站请求转成 503 —— 该轮失败率 90.6%、P95 116–129 秒。本机从未触发（连接数仅 7），因为请求不会堆积，这正是它此前一直没被发现的原因。两处客户端现均显式声明 `max_connections=256`，并由 `TestRedisPoolHeadroom` 锁定。

诊断步骤同时单独捞取共享限流的 fail-closed 告警（`共享限流不可用` 等），这些记录通常落在 `logs --tail=60` 之外。

## 峰值问题的定位与修复

首轮 60 RPS 峰值记录在 `mixed-peak-final.json`，3,600 请求中 2 个 500 与 1 个 502。按网关 `X-Request-ID` 回溯后确认是三个独立缺陷，分两轮修复。

### 第一轮：缓存竞态导致的 500

| 失败 | 请求 ID | 根因 | 修复 |
|---|---|---|---|
| 销售趋势 500 | `4db5d0581d3bb4b2a110cde28e73705a` | 缓存键在「存在性检查」与「取值」两次 Redis 往返之间过期，`get()` 返回 `None`，被当作命中结果送入 Pydantic 校验 | `backend/utils/cache.py` 区分「未命中」与「命中 None」；带返回注解的函数拿到 `None` 时按未命中重算 |
| 销售总览 500 | `6829819e39cab2633931adca6a6c8038` | 同上 | 同上 |

可复现证据：`backend/tests/test_core_safety.py::test_cache_none_between_check_and_read_recomputes` 在修复前抛 `ValidationError`、修复后通过；`test_cached_none_still_single_flights_for_unannotated` 保证「缓存 None」的既有语义不回退。

### 第二轮：keepalive 超时不对齐导致的 502

第一轮只给 Nginx 上游加了 `keepalive` 连接池，复测时 502 仍然出现，说明判断不完整。重跑两轮 60 RPS 后复现，失败集中在同一秒、同一上游：

| 失败 | 请求 ID | 上游重置 |
|---|---|---|
| RFM 看板 502 | `82281c9db70fe820f6208d8abeca40c7` | `recv() failed (104: Connection reset by peer)`，upstream `172.26.0.16:8000` |
| RFM 概览 502 | `3e8422ad55174d7a79c0006d82d00e8e` | 同上，同一实例 |

关键证据是这两个请求在失败实例的日志里**完全不存在**——请求根本没有到达应用层。该实例 `restarts=0`、`oom=false`、ERROR 计数为 0，排除应用故障。

真实根因是两侧空闲超时不对齐：

- uvicorn 的 `timeout_keep_alive` 默认为 **5 秒**，服务端 5 秒后主动关闭空闲连接；
- 第一轮把 Nginx `keepalive_timeout` 设为 **60 秒**，Nginx 会在池中保留连接 60 秒。

于是 Nginx 必然复用到已被服务端关闭的连接，只在连接空闲超过 5 秒后的首次复用瞬间触发，因此表现为低频、随机、无应用日志的 502。

修复：给微服务入口显式设置 `--timeout-keep-alive 75`，让服务端空闲超时长于 Nginx 的 60 秒回收时间，连接回收永远由 Nginx 侧发起。回归测试 `backend/tests/test_operations.py::TestContainerHardening::test_uvicorn_keep_alive_outlives_nginx_upstream_pool` 断言 `uvicorn timeout_keep_alive > Nginx keepalive_timeout`，把错误配置改回 5 秒会直接失败。

修复后连续三轮 60 RPS（共 10,800 请求）零 5xx，网关 `Connection reset by peer` 计数不再增长。

### 修复前后的对照

| 版本 | 60 RPS 结果 | 关键 P95 |
|---|---|---|
| 修复前 | 3,599 成功 / 2×500 / 1×502 | 销售看板 571.2 ms，销售总览 876.9 ms，RFM 638.1 ms |
| 仅缓存修复（冷缓存、纯读） | 3,600 全成功 | 销售看板 8.0 ms，销售趋势 7.1 ms，RFM 8.7 ms |
| 仅缓存修复（含写事件） | 3,599 成功 / 1×503；第二轮复现 2×502 | 销售看板 521.2 ms，订单列表 514.7 ms，RFM 502.9 ms |
| 两轮修复完成（含写事件） | 3,600 全成功，0 失败 | 销售看板 387.7 ms，订单列表 360.9 ms，RFM 466.1 ms |

纯读场景的个位数延迟来自快照命中；含写事件时事件版本持续推高、看板快照被反复击穿，延迟回到数百毫秒量级，这是快照失效后重算的真实成本，不是回归。本表是修复轮次的对照记录，最终验收数据见上文「2026-12-10 本机验收记录」。

## 状态与遗留

### 已完成

- `docker-compose.services.yml` 是微服务覆盖层。Nginx 统一入口，认证、经营与 AI 三个 API 各自部署、单独管理数据，另有经营导入 worker。基础 Compose 用于旧栈兼容和回滚。HTTP 与 TLS 服务配置都已接入。
- 销售和 RFM 的 Streamlit 页面走服务端聚合。短期看板快照最多复用 15 秒，原有订单分页和事件账本继续查询实时数据。认证限流、登录锁定、AI 并发租约使用共享 Redis，AI 每日额度落在 AI 库。
- 峰值问题已闭环：三个 5xx 分别定位到缓存过期竞态（两个 500）和 keepalive 超时不对齐（502），修复后两档负载共 30,600 请求零 5xx。详见"峰值问题的定位与修复"。
- 两档验收均在同一最终镜像上通过：30 RPS × 15 分钟与 60 RPS × 1 分钟，常见接口 P95 全部低于门槛，失败率为 0%。
- Ruff、后端 463 项用例（460 通过、3 项按环境跳过）、AI 助手 89 项用例、Compose（HTTP/TLS）与 Nginx 语法检查全部通过；新增 `test_uvicorn_keep_alive_outlives_nginx_upstream_pool` 锁定长连接契约。
- 本轮修复已通过 PR #11 提交，在最终提交 `54bdc94` 上 13 项必需检查全部 success，含微服务双副本 Smoke 与基础栈冷启动各一次（覆盖范围见下节）。

### 隔离验收环境

隔离栈名为 `ea-services-check`，网关绑定 `127.0.0.1:18089`。本机的 `/tmp/ai-commerce-services-test-env` 一行路径指向临时验收目录中的环境文件。其同级有 `tuned.env`、`mock.model.yml`、测试令牌和原始 JSON 结果（`final-sustained.json`、`final-peak.json`、`final-websocket.json`、复现轮次 `repro-peak-*.json`）。凭据仅供隔离验收，交接时无需输出其内容。临时目录不存在时，按本文件新装流程重建，借助 `load/services_seed.py` 生成测试账号。

### CI 覆盖范围：两套 Smoke 各管一段

仓库有两套 Smoke，职责不同，不能互相替代：

| | 基础栈 Smoke | 微服务双副本 Smoke |
|---|---|---|
| 工作流文件 | `.github/workflows/docker-smoke.yml` | `.github/workflows/services-smoke.yml` |
| 加载的 Compose | 仅 `docker-compose.yml` | `docker-compose.yml` + `docker-compose.services.yml` |
| 启动命令 | `docker compose up -d --build` | `--scale identity-api=2 --scale commerce-api=2 --scale ai-api=2` |
| 服务形态 | 单实例 `backend` / `streamlit` / `ai-assistant` | 拆分的 `identity-api` / `commerce-api` / `ai-api`，各 2 副本 |
| 覆盖内容 | 空卷迁移、初始化导入、基础页面与 API 可用性 | 网关路由与鉴权、三服务权限边界、`/internal` 不对外暴露、旧库切换与回滚、长连接契约 |
| 验证不到 | 微服务拆分、多副本、内部凭据、服务间代理查询 | 空卷从零迁移的完整链路 |

二者互补：基础栈 Smoke 证明"从空卷能跑起旧栈"，微服务双副本 Smoke 证明"拆分后的多副本形态在网关后行为正确"。

本次 PR 在最终提交 `54bdc94` 上两套 Smoke 均通过：

| 检查 | 结论 | 运行链接 | 实测覆盖 |
|---|---|---|---|
| 微服务双副本 Smoke（job `gateway`） | success | `/actions/runs/48467679758` | `COMPOSE_FILE` 含 services 覆盖层；`identity-api`/`commerce-api`/`ai-api` 各 `-1`/`-2` 两个副本启动且无第 3 副本；长连接契约实测输出 `uvicorn timeout-keep-alive=75s, nginx keepalive_timeout=60s` |
| 基础栈 Smoke（空卷全栈冷启动） | success | `/actions/runs/48456272625` | 单实例基础栈从空卷起栈、迁移、导入 |
| CI（后端/AI 测试、CodeQL、供应链、语法） | success | `/actions/runs/48456272583` | 465 项后端用例、89 项 AI 用例 |
| Release Docker Images | success | `/actions/runs/48456272607` | 三镜像构建 |

PR #11 在 `54bdc94` 上共 13 项必需检查全部 success。

同一份双副本 Smoke 在三个连续提交上均通过，可作交叉印证：`1546d01` → `/actions/runs/48462779957`、`fef79a8` → `/actions/runs/48465602999`、`54bdc94` → `/actions/runs/48467679758`。后续若只改本文档，该工作流会再次触发且行为一致，不再逐次追加记录。

### 仍有的差距

1. **延迟 SLO 只能在独占机器上验收。** 已在默认分支触发过 `workflow_dispatch`（运行 `48483171652`），结论与对照见上文「CI 上的容量验收」。托管 runner 上 P95 稳定超出同一份 SLO 3–10 倍，因此 CI 只报告延迟、不据此判定；失败率门槛仍然生效。真实延迟验收需在独占机器或自托管 runner 上执行。
2. **真实供应商并发未验收。** 容量测试用 `load/fake_model_entry.py` 以固定延迟替代外部模型，只验证了协议、并发槽位、额度与审计链路，真实 LLM 的延迟分布和限流行为需另行验收。
3. **线上切换未演练。** 旧库切换与回滚在本机隔离环境验证过，生产数据量与停机窗口需要单独计划。
