# 审计进度（2026-12-10）

分支：`audit/full-repo-2026-12-10`　基线：`944c8bb`

## 已完成后端基线

- Ruff：通过
- 后端：462 passed / 3 skipped
- AI 助手：89 passed

## 已审计模块

| 模块 | 结论 |
|---|---|
| A 全局正确性 | 除零防护基本到位；`rfm_service` 用 `or 1` 兜底、`order_service` 按用户名分组后计数恒 ≥1，均无风险 |
| B 微服务架构 | 物理隔离**真实存在**（独立库 + 独立账号）；AI 订单查询全部经 commerce 代理；内部接口 `X-Internal-Key` 用 `compare_digest` 且未配置时 fail-closed |
| C Agent 核心 | 图拓扑 17 节点；`analysis` 环有硬上限（evidence≥3 终止 + 拒绝重复工具）；main 路径重试上限为 1 |
| D Text-to-SQL | 销售额 101,777,699.98 / 订单 104,111 / 客单价 977.59 / 退款率 12.95% / 退款额 13,589,365.80，与独立 SQL **逐位一致** |
| D RFM | 用户 78,045 / GMV 101,755,823.98，加 `payment_amount>0` 与日期边界后与独立 SQL 完全一致（差异来自参考 SQL 遗漏口径，非缺陷） |
| E RAG/记忆 | 全部查询强制带 owner，owner 只来自 `principal.name`，无请求参数注入路径 |
| F 数据库 | 事件账本 + 版本递增在同一事务；缓存失效在 commit 之后 |
| H 安全 | viewer/admin 权限矩阵实测有效（viewer 全 403 / admin 全 200）；用户名脱敏在服务端生效 |
| J 部署 | Alembic 8 版本线性链完整；Nginx 安全头、限流、CSP 齐备 |

## 变异测试（验证测试有效性）

| 防护 | 变异结果 |
|---|---|
| SQL 库名前缀 / 优化器提示 / 危险函数 / 子查询 LIMIT / 多语句 / 关键字黑名单 | 6/6 全部被捕获 ✅ |
| viewer 脱敏 | 被捕获 ✅ |
| CTE 同名伪造 | 被捕获 ✅（首轮误判为盲区，实为 `-k sql` 过滤问题） |
| 内部接口密钥 | **未捕获 → 已补测试** |
| 事件版本单调性 | **未捕获 → 已补测试** |
| 执行重试上界 | **未捕获 → 已补测试** |

## 已修复

1. `test_agent_runtime_core.py`：新增 `test_runtime_bounds_retries_when_execution_keeps_failing`（重试有界 + 失败分支不调模型 + 不泄露异常细节），变异验证有效。
2. `test_microservices.py`：新增 `TestInternalServiceKey` 4 项（缺失/错误/未配置/正确），变异验证有效。
3. `test_api.py`：新增 `test_stale_event_version_is_rejected_and_keeps_terminal_state`（低版本拒绝 + 终态不可覆盖），变异验证有效。
4. `routes/data_import.py`：`page_size` 补充说明并明确上限来源；服务层已返回 422，消除文档与实现歧义。
5. `test_data_import.py`：新增超限 `page_size` → 422 的契约断言。

## 待办

- L 性能与故障注入（30 RPS / 60 RPS / Redis 故障 / DB 不可用）
- I 前端 Playwright 实测
- K Holdout 数据集
- 最终独立验收
