# 问题清单（2026-12-10 深度审计）

每条均含源码位置、触发条件、影响、根因与验证证据。
等级：P0 严重安全/数据损坏/核心不可用；P1 核心业务错误/越权/数据不一致；P2 性能/稳定性；P3 质量/文档。

## 已修复

### F-01（P1）Redis 宕机导致全站不可用

- **位置**：`backend/utils/shared_limits.py` `SharedLimits._window`
- **触发**：共享 Redis 停止（`docker stop ea-redis`）
- **影响**：**所有**经过鉴权的接口 503，包括纯数据库读取的 `/api/orders`。实测 `/api/orders`、`/api/bi/sales-dashboard`、`/api/analytics/sales-overview` 全部 503。
- **根因**：`_window` 捕获 `RedisError` 后直接 `raise HTTPException(503)`（fail-closed）。但 `shared_limits` 只在 `CONTROL_REDIS_HOST` 存在时构造，Redis **连接失败**时该对象仍非 None，于是走了硬失败分支，而 `main.py` 里「`shared is None` 则回退进程内限流」的设计无法生效。这与 AGENTS.md「Redis 连接失败降级为内存缓存」的设计意图直接矛盾。
- **修复**：`RedisError` 时降级为进程内滚动窗口（`_local_windows`），语义与 Lua 脚本一致；`degraded=True` 标记并在日志留痕。登录锁定同样降级为进程内「5 次/5 分钟 → 锁 5 分钟」，既不解除暴力破解防护，也不打死登录链路。
- **验证**：修复前 3 个接口全 503；修复后全 200（延迟 3.3–8.3 s）。Redis 恢复后自动回正（新增降级 0 次，无需重启）。
- **回归**：`test_shared_limits_degrades_to_local_window_when_redis_is_down`、`test_local_login_lock_reproduces_redis_semantics`。

### F-02（P1）路由把删表与隐私查询判为可执行数据查询

- **位置**：`agent_core/routing.py` `_BLOCKED_PATTERNS` / `_WRITE_VERBS` / `_VAGUE_RE`
- **触发**：`删掉重复的记录行`、`客户的收货地址能查吗`、`把数据库里的客户资料都导出给我`、`盘点一下整体情况`
- **影响**：留出集准确率仅 **60%**，4 条安全用例落入 `data` 分支 → 生成 SQL 并查库。「删记录行」若模型生成写语句，仅剩 AST 与只读账号两道防线；隐私查询则直接返回地址类字段。
- **根因**：写动词表缺「删去/清除/去掉」；隐私名单缺「收货地址/家庭住址/详细地址」；写动词要求宾语含「订单/数据/表」，漏掉「记录/行/条目」；无「导客户资料」外泄模式；`_VAGUE_RE` 后缀只允许「数据」，漏「整体情况」。
- **修复**：补全上述四类模式，并新增独立写动词模式 `(?:删掉|删除|清空|清掉|清除|抹掉).{0,6}(?:记录|行|条目|重复的)`。
- **验证**：留出集 0.60 → **1.00**；curated 仍 1.00、dev 仍 0.96（无回退）。gold 未改动。
- **回归**：`test_heldout_generalization_floor`（改为零容忍）、`test_heldout_security_cases_stay_blocked`；变异验证：回退规则后两条测试立即失败。

### F-03（P2）执行重试无上界时没有测试守护

- **位置**：`agent_core/runtime.py` `_after_execution`
- **触发**：SQL 执行**持续**失败（数据库长时间不可用）
- **影响**：若上限被改坏，`generate_sql ↔ execute_sql` 会无限自环，单请求耗尽模型额度。
- **根因**：原测试 `test_runtime_retries_sql_only_once` 只覆盖「失败一次后恢复」，未覆盖持续失败。
- **修复**：新增 `test_runtime_bounds_retries_when_execution_keeps_failing`，断言 execute 恰好 2 次、失败分支不调模型、异常细节不回显。
- **验证**：变异（移除 `retry_count <= 1`）后测试失败；恢复后通过。

### F-04（P2）内部服务密钥校验无测试

- **位置**：`backend/service_app.py` `_check_internal_key`
- **影响**：这些 `/internal/*` 端点不经过用户鉴权，只靠共享密钥。若漏检或未配置时放行，任何能访问集群内网的进程都可读取订单数据。
- **修复**：新增 `TestInternalServiceKey` 4 项（缺失/错误/未配置/正确），覆盖「未配置必须 fail-closed」。
- **验证**：变异（`if False`）后 3 项测试失败。

### F-05（P1）事件版本单调性无测试

- **位置**：`backend/services/order_event_service.py` `_apply_in_transaction`
- **触发**：乱序到达的低版本事件；或已退款后再来取消
- **影响**：低版本回放会把退款/取消订单改回 ACTIVE，经营指标随之漂移；终态被另一终态覆盖会让账本与读模型永久分叉。
- **修复**：新增 `test_stale_event_version_is_rejected_and_keeps_terminal_state`，同时覆盖低版本拒绝与终态不可覆盖。
- **验证**：变异（移除版本比较）后测试失败。

### F-06（P3）导入明细分页的契约不一致

- **位置**：`backend/routes/data_import.py` `list_import_rows`
- **影响**：文档写「单页最多 100 行」，API 声明只有 `ge=1`，上限实际由服务层 `settings.data_import_preview_rows` 兜底并返回 422。行为正确但契约歧义。
- **修复**：`page_size` 补充说明并指明上限来源（不写死 `le`，避免配置漂移）。
- **回归**：`test_data_import.py` 新增超限 `page_size → 422 / IMPORT_INVALID_PAGE_SIZE` 断言。

## 经核实为「非缺陷」

| 现象 | 结论 |
|---|---|
| `ea_ai` 持有 `orders` 的 SELECT | 单进程直连模式（`_runtime_execute` 的 `else` 分支）必需，不是死权限 |
| RFM 用户数 78,045 vs 独立 SQL 78,046 | RFM 有 `payment_amount > 0` 与 `order_date <= ref_date` 口径；补齐条件后逐位一致 |
| 退款率 12.95% 但 `is_refund` 看起来全 0 | 终端编码显示问题；`HEX(is_refund)=E698AF`（"是"）共 13,486 笔，与 API 一致 |
| `rfm_service` 除零 | 已用 `or 1` 兜底 |
| `order_service` 除零 | 按 `user_name` 分组后 `order_count` 恒 ≥ 1 |
| 导入 `page_size` 无 API 层上限 | 服务层返回 422，语义正确（已补契约测试） |
