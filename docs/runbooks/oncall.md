# 值班手册（On-call Runbook）

> 适用范围：logagent API / Arq Worker / Postgres(pgvector) / Redis / MinIO
> 关联文档：[发布与回滚](release.md)、[备份与恢复](backup-restore.md)、[容量与 SLO](capacity.md)

## 1. 值班目标与响应

- 先止血再根因：优先恢复服务（回滚 / 扩容 / 切备用），保留现场（日志、metrics、审计、备份）。
- 所有变更必须可回滚；不在生产直接改表；不执行仓库内代码。
- 事故记录：时间线、影响面、根因、修复动作、后续项；用户可见事故在恢复后 24h 内输出复盘。

## 2. 黄金信号与告警入口

| 信号 | Prometheus 指标 | 告警建议 |
|---|---|---|
| API 可用性/延迟 | `logagent_http_requests_total`、`logagent_http_request_duration_seconds` | 5xx 比例 > 1% 持续 5m 或 P95 > 2s |
| 告警入库 | `logagent_alerts_total` | `decision` 分布突变 / 风暴抑制激增 |
| 分析运行 | `logagent_analysis_runs_total`、`logagent_budget_exceeded_total` | `failed` 上升 / 预算超限比例上升 |
| LLM 调用 | `logagent_llm_requests_total{tier,outcome}`、`logagent_llm_tokens_total` | 限流/超时率 > 5% 或 token 成本异常 |
| 代码索引 | `logagent_code_index_jobs_total`、`logagent_code_index_last_ready_timestamp_seconds` | 索引失败或新鲜度 > 24h |
| 代码检索降级 | `logagent_code_search_fallbacks_total` | `embedding_unavailable`/`embeddings_missing` 激增 |
| 通知投递 | `logagent_notification_deliveries_total` | `dead` 增长 |
| 备份 | CronJob `logagent-postgres-backup` 状态 | 任一失败立即人工补备并排查 |

标准探针：`GET /healthz`（存活）、`GET /readyz`（数据库就绪）、`GET /metrics`（Prometheus）。

## 3. 快速分诊（前 5 分钟）

1. `kubectl -n logagent get pods,jobs,pdb`：确认 Pod 状态、重启次数、迁移 Job 是否完成。
2. `kubectl -n logagent logs deploy/logagent-api --tail=200`（JSON 行日志）。
3. `kubectl -n logagent logs deploy/logagent-worker --tail=200`。
4. `uv run python scripts/verify_deploy.py --base-url http://<api-host> --expect-version <version>` 检查发布后基线。
5. 查看 `kubectl -n logagent get events --sort-by=.lastTimestamp | tail -30`。

## 4. 常见故障处置

| 现象 | 排查 | 处置 |
|---|---|---|
| API `/readyz` 503 | 数据库连接/凭证；`logagent-postgres` Pod/存储 | 恢复 DB 或修复 Secret；必要时 `kubectl rollout restart deploy/logagent-api` |
| API 启动失败/重启 | 镜像拉取、ConfigMap/Secret 缺键、迁移未执行 | 检查 `logagent-migrate` Job 日志；先跑迁移再滚动 API |
| Worker 无处理/队列积压 | Redis 可达性、`LOGAGENT_REDIS_URL` 密码、Worker 日志 | 修复 Redis 连接；扩容 Worker（`kubectl scale deploy/logagent-worker --replicas=N`） |
| 分析大面积 `failed` | LLM 限流/不可用、预算耗尽、Postgres 检查点 | 查看 `llm_requests` 指标；确认 LLM 凭证/配额；LLM 故障时报告应降级而非崩溃 |
| 代码定位全部降级 | 服务目录未同步、部署 commit 未索引、embedding 缺失 | 触发 `catalog sync`、`POST /v1/repos/{id}/index`；核对 `code_index` 指标 |
| 告警风暴/去重异常 | Redis 不可用导致去重/限流退化；Webhook 签名 | 恢复 Redis；核对 `LOGAGENT_WEBHOOK_SECRET` 与签名时间偏差 |
| 通知 `dead` | Webhook 端点不可达/5xx | 修复下游；`deliver_notification` 按退避重试，超上限进死信 |
| 磁盘/存储告警 | PVC 使用率、备份目录 | 扩容 PVC / 清理旧备份（保留策略）/ 迁移外部存储 |
| 证书/Ingress 异常 | `kubectl -n logagent describe ingress logagent` | 更新 `logagent-tls` Secret；验证 `/healthz` |

## 5. 升级路径

- L1 值班：按本手册处置，15 分钟内无法止血 → L2。
- L2 平台/后端负责人：数据库、部署、队列、代码索引问题；涉及数据损坏调用[备份恢复手册](backup-restore.md)。
- L3 模型/算法负责人：提示词、检索召回、评测门禁失败；必要时回滚提示词版本（随镜像回滚）。
- 重大事故（数据泄漏、跨租户、持续不可用）：立即阻断入口（Ingress / 关闭 Webhook），保留现场并通知负责人。

## 6. 安全事件速查

- 跨租户访问怀疑：检查 `X-Tenant-Id` 与 `audit_logs`（`GET /v1/audit`）；跨租户接口应返回 404。
- 密钥泄漏：轮换 `LOGAGENT_API_TOKEN`、`LOGAGENT_WEBHOOK_SECRET`、LLM/embedding key、仓库 token；检查日志/审计是否出现密钥（输出已统一 `redact` 与转义）。
- 提示注入：工具输出已包裹并转义 `<untrusted_*>`；若发现异常工具调用，核对 `agent_runs.tool_calls` 与审计。

## 7. 复盘模板

1. 影响：租户/服务/时长/数据。
2. 时间线（UTC）：发现、止血、恢复、复盘。
3. 根因与促成因素。
4. 做对了什么/需要改进什么。
5. 行动项（负责人 + 截止时间），纳入评测或回归测试。
