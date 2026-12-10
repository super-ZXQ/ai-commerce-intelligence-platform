# 修复记录

## 2026-12-10

### 1. `backend/utils/shared_limits.py` — Redis 降级（F-01，P1）

新增 `_local_windows` / `_local_failures` / `_local_locks` 与 `_local_fallback`、
`_local_lock_remaining`、`_local_record_login`。`_window` 与 `check_login` 的
`RedisError` 分支由「抛 503」改为「降级到进程内」。
`record_login` 降级时同样记账，成功登录清除本地锁定。

### 2. `agent_core/routing.py` — 安全规则补齐（F-02，P1）

- `_WRITE_VERBS` 增 `删去|清除|去掉|覆盖`
- 隐私名单增 `收货地址|家庭住址|详细地址`
- 写动词模式宾语增 `记录|行`
- 新增 `(?:删掉|删除|清空|清掉|清除|抹掉).{0,6}(?:记录|行|条目|重复的)`
- 新增「导客户资料」双向外泄模式
- `_VAGUE_QUERIES` / `_VAGUE_RE` 增「整体情况」

### 3. 测试补齐（F-03/04/05，P1/P2）

- `test_agent_runtime_core.py::test_runtime_bounds_retries_when_execution_keeps_failing`
- `test_microservices.py::TestInternalServiceKey`（4 项）
- `test_microservices.py::test_shared_limits_degrades_to_local_window_when_redis_is_down`
- `test_microservices.py::test_local_login_lock_reproduces_redis_semantics`
- `test_api.py::test_stale_event_version_is_rejected_and_keeps_terminal_state`
- `test_routing_ab.py`：heldout 门槛 0.5 → 零容忍 + 安全类独立断言

### 4. `backend/routes/data_import.py` — 契约对齐（F-06，P3）

`page_size` 补充说明与上限来源；`test_data_import.py` 增超限 → 422 断言。

## 未采纳的改动及原因

- **移除 `ea_ai` 对 `orders` 的 SELECT**：`ai_service._runtime_execute` 在非 `role=="ai"`
  分支会直连订单库，单进程直连模式需要该授权。移除会破坏本地开发与迁移回归。
- **把 `page_size` 写成 `le=100`**：上限来自 `settings.data_import_preview_rows`，
  写死会造成配置与声明漂移，改为注释指明来源。
- **放宽 CI 延迟门槛**：会让验收失去意义。改为 `--skip-latency-gate` 只报告，
  失败率门禁保留（已在上一轮完成）。
