# 全仓库深度工程审计 — 最终报告

日期：2026-12-10　分支：`audit/full-repo-2026-12-10`　基线：`944c8bb`（main）

## 1. 实际检查了多少模块与文件

152 个 Python 文件、5 个 SQL、8 个 HTML、6 个 JS、7 个 Nginx/配置、10 个 YAML、6 个 Shell。
逐个精读：`agent_core/sql_safety.py`、`agent_core/routing.py`、`agent_core/runtime.py`、
`agent_core/session.py`、`backend/utils/cache.py`、`backend/utils/auth.py`、`backend/utils/shared_limits.py`、
`backend/utils/sql_guard.py`、`backend/utils/pii.py`、`backend/service_app.py`、`backend/services/`
（bi_dashboard / rfm_service / order_service / order_event_service / ai_limits / ai_service /
memory_service / episode_memory_service / data_import_service）、`backend/routes/`（bi / orders /
export / ai / data_import / monitor）、`deploy/mysql/*.sh`、`deploy/nginx.services.*.conf`、
`docker-compose*.yml`、`.github/workflows/services-smoke.yml`、Alembic 全部 8 个版本。

## 2-5. 发现与修复

**经证实的问题：6 个，全部已修复。** 0 个 P0。

| 编号 | 等级 | 问题 | 状态 |
|---|---|---|---|
| F-01 | P1 | Redis 宕机导致全站接口 503（含纯 DB 读取） | 已修复 / 已独立验证 |
| F-02 | P1 | 路由把删记录行、查收货地址、导客户资料判为可执行 data | 已修复 / 已独立验证 |
| F-05 | P1 | 事件版本单调性无测试守护（乱序可覆盖终态） | 已补测试 / 已验证 |
| F-03 | P2 | 执行重试无上界时无测试（可无限自环） | 已补测试 / 已验证 |
| F-04 | P2 | 内部服务密钥校验无测试 | 已补测试 / 已验证 |
| F-06 | P3 | 导入明细分页契约与文档不一致 | 已修复 / 已验证 |

**经核实为非缺陷：6 项**（详见 FINDINGS.md），包括 `ea_ai` 的 orders 授权（单进程直连模式必需）、
RFM 与独立 SQL 的 1 用户差异（口径条件不同，补齐后逐位一致）、退款率 12.95% 的"全 0"假象（终端编码）。

## 6. 修复前后测试结果

| 检查 | 修复前 | 修复后 |
|---|---|---|
| Ruff | 通过 | 通过 |
| 后端 pytest | 462 passed / 3 skipped | **470 passed / 3 skipped** |
| AI 助手 pytest | 89 passed | 89 passed |
| 合计 | 551 | **559** |
| 路由 heldout 准确率 | **0.60** | **1.00** |
| 路由 curated / dev | 1.00 / 0.96 | 1.00 / 0.96（无回退） |

变异测试：12 项关键防护中，修复前 9 项有覆盖、**3 项无覆盖**；补齐后 12/12 均可被测试捕获。

## 7. 是否存在性能回退

**无。** 30 RPS × 5 分钟 9,000 请求零失败，脚本退出码 0：
销售看板 255.3 ms（修复前同档 321.6）、订单列表 188.0 ms（原 257.7）、RFM 375.2 ms、AI 首 token 3114 ms。
降级路径只在 Redis 异常时进入，热路径未变。

## 8. 数据指标是否准确一致

**一致。** API 与独立 SQL 逐位核对：

| 指标 | 值 | 一致 |
|---|---|---|
| 销售额 | 101,777,699.98 | ✅ |
| 订单数 | 104,111 | ✅ |
| 客单价 | 977.59 | ✅ |
| 退款率 / 退款额 | 12.95% / 13,589,365.80 | ✅ |
| RFM 用户 / GMV | 78,045 / 101,755,823.98 | ✅ |

## 9. 微服务与安全边界是否可靠

**可靠，且有物理隔离为证。** `ea_identity` 只能访问 `ai_commerce_identity`；
`ea_ai` 只能 SELECT `orders`；`ea_app` 无任何写权限；`ea_events` 无 DELETE。
AI 的订单查询全部经 commerce 的 `/internal/v1/ai/orders/query`，匿名查询在数据源投影层做 SHA256。

权限矩阵服务端实测：viewer 对 export / ai:config / data-import / monitor 全部 **403**，admin 全部 200。
用户名脱敏在服务端生效（viewer `lo*******` vs admin `load-only`），非前端隐藏。

## 10. AI Agent 与评测器是否存在逻辑缺陷

**评测器本身有缺陷，已修。** 留出集门槛只要求 50%，掩盖了 4 条安全用例落入 data 分支；
现改为零容忍并新增独立安全断言。图拓扑无死循环：analysis 环有 `evidence>=3` 硬上限且拒绝重复工具，
主路径重试上限为 1（现已由测试锁定）。

## 11. 哪些测试没有实际执行

- **真实模型供应商并发**：无授权、无预算，按规则改用 `load/fake_model_entry.py`，未伪造 LLM 指标
  （评测脚本在无 `LLM_API_KEY` 时明确输出"跳过 LLM 侧（不伪造数据）"）。
- **浏览器 Playwright 全流程**：本轮以 curl 验证路由可达性、权限矩阵、脱敏与故障降级，未做 UI 交互。
- **60 RPS 峰值与 15 分钟长时档重跑**：降级修复不触及热路径，沿用同镜像同日期的既有记录。
- **线上切换演练**。

## 12. 是否具备演示 / 展示 / 试点条件

**具备。** 课堂演示与实习作品展示：完全具备——指标经独立 SQL 核对、权限矩阵可现场演示、
故障降级有实测对比。小规模试点（数十人、单机房）：具备，前提是补上第 13 节第 1、2 项。

## 13. 距离真实生产部署的差距

1. **真实模型未验收**：延迟分布、供应商限流、成本模型都是空白，只有模拟适配器的协议层验证。
2. **无告警链路**：有 `/metrics` 与结构化日志，但没有 Prometheus 抓取、告警规则与值班流程。
3. **单实例 MySQL**：无主从、无备份自动化演练（脚本存在但未定期验证）、无容量规划。
4. **无灰度与回滚编排**：Compose 单机编排，缺少滚动发布、健康门禁与快速回滚。
5. **合规项缺失**：无数据保留策略、无 PII 访问审计的定期复核。
6. **CI 的延迟门槛不适用托管 runner**：延迟 SLO 需自托管或独占机器，目前只做失败率门禁。

以上 1–6 均为**已识别、未解决**，不是"已修复"。
