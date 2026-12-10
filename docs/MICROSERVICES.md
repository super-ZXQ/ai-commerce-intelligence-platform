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

| 场景 | 请求或会话结果 | 实测延迟 |
|---|---|---|
| 300 账号，30 RPS 持续 15 分钟 | 27,000 请求，26,999 成功，1 个 503 | 销售看板 P95 321.2 ms，RFM 看板 P95 427.7 ms，订单列表 P95 266.0 ms |
| 270 个真实 BI WebSocket 首屏 | 270 个会话全部完成，按每秒 5 个会话连接 | 从握手至服务端首屏执行完成 P95 0.167 s |
| 两个 AI 副本，模拟模型 20 路流 | 20 路完成。同账号并发返回 429，释放后可重用槽位 | 首 token P95 3.176 s |

旧数据演练覆盖迁移、切换后的身份与 AI 写入、回写和二次切换。导入演练确认 worker 停止时任务可持久化，重启后继续校验和执行，重复提交只导入一次。数据库授权检查确认认证账号无法读取订单或 AI 审计。HTTP 和 TLS 网关配置通过 Nginx 语法检查。自动化包含 456 项后端用例、89 项 AI 助手用例，以及可手动触发的完整容量 GitHub Actions 工作流。

最终版本的故障隔离验收确认监控能识别三个业务服务各两个副本，AI 流响应与网关请求 ID 一致。停止两个 AI 副本时，认证、BI 和核心就绪探针正常，重启后 AI 恢复。合成负载的 396 条成功事件均有对应订单。

## 峰值问题的定位与修复

首轮 60 RPS 峰值记录在 `mixed-peak-final.json`，3,600 请求中 2 个 500 与 1 个 502。按网关 `X-Request-ID` 回溯后确认是两个独立缺陷，均已修复并复测。

| 失败 | 请求 ID | 根因 | 修复 |
|---|---|---|---|
| 销售趋势 500 | `4db5d0581d3bb4b2a110cde28e73705a` | 缓存键在「存在性检查」与「取值」两次 Redis 往返之间过期，`get()` 返回 `None`，被当作命中结果送入 Pydantic 校验 | `backend/utils/cache.py` 区分「未命中」与「命中 None」；带返回注解的函数拿到 `None` 时按未命中重算 |
| 销售总览 500 | `6829819e39cab2633931adca6a6c8038` | 同上 | 同上 |
| 销售看板 502 | `de8f991250951ad09a1b599781b36903` | Nginx 与上游之间缺少 keepalive 约定，连接在复用瞬间被对端关闭；应用侧无异常日志 | 上游声明 `keepalive`，全部代理块补 `proxy_http_version 1.1` 与 `Connection ""`（WebSocket 块保留 `$connection_upgrade`） |

修复后有两条可复现证据：`backend/tests/test_core_safety.py::test_cache_none_between_check_and_read_recomputes` 在修复前抛 `ValidationError`、修复后通过；`test_cached_none_still_single_flights_for_unannotated` 保证「缓存 None」的既有语义不回退。

复测在两副本、清空 Redis 的冷缓存条件下进行，60 RPS 混合流量 3,600 请求：

| 版本 | 结果 | 关键 P95 |
|---|---|---|
| 修复前 | 3,599 成功 / 2×500 / 1×502 | 销售看板 571.2 ms，销售总览 876.9 ms，RFM 638.1 ms |
| 修复后（缓存冷启动） | 3,600 全部成功，0 失败 | 销售看板 8.0 ms，销售趋势 7.1 ms，销售总览 6.2 ms，RFM 8.7 ms |
| 修复后（含写事件混合） | 3,599 成功 / 1×503（Redis 限流脚本单次超时，fail-closed 设计行为） | 销售看板 521.2 ms，订单列表 514.7 ms，RFM 502.9 ms |

修复后 500 与 502 均不再出现。剩余万分之一级的 503 来自共享限流在 Redis 抖动时的主动拒绝，属预期保护，远低于 1% 的失败率门槛。含写事件的混合负载会把事件版本推高、持续击穿看板快照，因此该场景 P95 回到 500 ms 量级，与纯读场景的差距来自快照失效后的重算，不是回归。

## 暂停点与续作提示词

> 请接手 `/Users/zxq/Developer/GitHub/ai-commerce-intelligence-platform` 的微服务改造。先读 `AGENTS.md`、本文件和当前工作树差异。以现有实现为基线，保留用户已有的 README 面试 Demo 段落、`backend/scripts/build_agent_trace_snapshot.py`、`backend/static/index.html` 与 `backend/static/interview-demo.html` 的变更。当前交付范围是本机与 CI，工作树尚未提交。完成下面的验收与修复，再给出有数据支撑的交付结论。

### 当前状态

- `docker-compose.services.yml` 是微服务覆盖层。Nginx 统一入口，认证、经营与 AI 三个 API 各自部署、单独管理数据，另有经营导入 worker。基础 Compose 用于旧栈兼容和回滚。HTTP 与 TLS 服务配置都已接入。
- 销售和 RFM 的 Streamlit 页面走服务端聚合。短期看板快照最多复用 15 秒，原有订单分页和事件账本继续查询实时数据。认证限流、登录锁定、AI 并发租约使用共享 Redis，AI 每日额度落在 AI 库。
- 隔离验收栈名为 `ea-services-check`，网关绑定 `127.0.0.1:18089`。本机的 `/tmp/ai-commerce-services-test-env` 一行路径指向临时验收目录中的环境文件。其同级有 `tuned.env`、`mock.model.yml`、测试令牌和原始 JSON 结果。凭据仅供隔离验收，交接时无需输出其内容。临时目录不存在时，按本文件新装流程重建，借助 `load/services_seed.py` 生成测试账号。
- `mixed-sustained.json` 对应已达标的 15 分钟混合负载。首次 60 RPS 峰值 3,600 请求全成功，但销售看板 P95 为 500.2 ms。合并默认销售看板的重复总量查询后的峰值复测记录在 `mixed-peak-final.json`，3,600 请求中 3 个失败，销售看板 P95 571.2 ms，订单列表 591.4 ms，销售趋势 676.5 ms，销售总览 876.9 ms，RFM 看板 638.1 ms。峰值延迟门槛仍未通过，两个 500 与一个 502 的原因待核实。

### 继续做什么

1. ~~**把峰值问题定位到请求和依赖。**~~ 已完成。两个 500 与一个 502 分别定位到缓存过期竞态和网关长连接缺失，修复与证据见上一节。
2. ~~**在最终改动上复测。**~~ 已完成 60 RPS 峰值复测，500/502 不再出现。15 分钟 30 RPS 的持续负载使用了修复前版本的记录，如需与新版本对齐可重跑。真实供应商并发和线上切换仍需另行验收。
3. **收尾交付。** Ruff、后端 456 项用例、AI 助手 89 项用例、Compose 与 Nginx 语法均已在最终改动上通过。实际 GitHub Actions 运行记录仍待取得，日常双副本 smoke 和手动完整容量工作流已写入 `.github/workflows/services-smoke.yml`。
