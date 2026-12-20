# 容量规划与 SLO

> 关联：[发布手册](release.md)、[值班手册](oncall.md)

## 1. 设计规模基线

- 单日 **1,000 条告警**（约 0.012 条/秒平均，峰值按 10 倍突发设计；30 分钟去重窗口 + 风暴抑制）
- **50~300 个代码仓库**（按部署 commit 索引；每仓库保留最近 5 个 ready commit，部署引用豁免清理）
- 单租户/多租户共享集群，API/Worker 无状态水平扩展；Postgres/Redis/MinIO 可替换为托管服务。

## 2. SLO / SLI

| SLI | 目标 SLO | 度量方式 |
|---|---|---|
| API 可用性 | 99.9%（月度） | `/healthz` + 5xx 比例（`logagent_http_requests_total`） |
| API 延迟 | P95 ≤ 2s（非 LLM 接口） | `logagent_http_request_duration_seconds` |
| 告警入库 | P95 ≤ 500ms | Webhook 响应时间 / 负载基线（`load_test.py`） |
| 分析完成率 | ≥ 99%（成功或显式降级均计完成） | `logagent_analysis_runs_total` |
| 分析任务 P95 耗时 | ≤ 10 分钟（预算上限 300s 墙钟 + 排队） | 按 `agent_runs` / Worker 指标 |
| 代码索引新鲜度 | 部署 commit 24h 内 ready | `logagent_code_index_last_ready_timestamp_seconds` |
| LLM 错误率 | < 5%（限流/超时），故障时降级报告 | `logagent_llm_requests_total` |
| 通知投递成功率 | ≥ 99%（死信有告警） | `logagent_notification_deliveries_total` |
| 备份成功 | 每日成功，RPO ≤ 24h / RTO ≤ 2h | CronJob 状态 + 演练记录 |
| 评测门禁 | 100% 通过方可发布 | CI `scripts/eval_gate.py` |

## 3. 组件资源基线（K8s 清单默认值）

| 组件 | 副本 | Requests | Limits | 说明 |
|---|---|---|---|---|
| logagent-api | 2（prod 3） | 250m CPU / 512Mi | 1 CPU / 1Gi | 无状态；HPA 建议 70% CPU 或 P95 延迟触发 |
| logagent-worker | 2 | 500m CPU / 1Gi | 2 CPU / 2Gi | 每次最多 `LOGAGENT_WORKER_MAX_JOBS=10` 并发任务；扩 worker 副本或增大 max_jobs |
| logagent-migrate | Job | 100m / 256Mi | 500m / 512Mi | 发布前执行一次 |
| Postgres (pgvector:pg16) | 1 | 250m / 512Mi | 1 CPU / 2Gi | 20Gi PVC；生产建议托管/高可用 + 自动备份 |
| Redis | 1 | 100m / 128Mi | 500m / 512Mi | 5Gi PVC；队列/缓存/去重/限流 |
| MinIO | 1 | 100m / 256Mi | 500m / 1Gi | 20Gi PVC；开启版本化 |
| 备份 PVC | — | — | — | 20Gi（7 份逻辑备份，估算见下） |

## 4. 容量估算

### 4.1 告警与事故

- 1,000 告警/天，按 50~100 指纹分组 → 约 10~100 个事故/天；去重/风暴合并后实际分析任务量 **≤ 100 次/天**。
- 每条分析约 1~3 次 LLM 调用（规划/取证/假设/Critic，预算 `MAX_TOOL_CALLS=12`、`MAX_TOKENS=60000`），按模型单价估算日成本；预算守卫与 cheap/strong 路由控制上限。
- SQLite 内存回放基线：1000 告警 / 50 指纹，P95 入库 ≈ 1.4ms（仅验证逻辑；生产含网络/DB 事务预计 20~100ms）。

### 4.2 代码索引存储

- 单仓库平均 1,500 切块 × 平均 1KB 内容 ≈ 1.5MB 文本/commit；embedding 1024 维 float4 ≈ 4KB/块 ≈ 6MB/commit。
- 300 仓库 × 保留 5 commit × 约 7.5MB ≈ **11GB**（不含索引与 WAL）；Postgres 20Gi 可覆盖中型规模，超 200 仓库或大 monorepo 建议 50Gi+ 或外置对象存储。
- 索引并发：Worker 每次 git fetch + tree-sitter 解析受 `code_index_timeout_seconds=300` 限制；300 仓库冷启动约 5~15 分钟（取决于网络与仓库大小）。

### 4.3 日志与备份

- 应用 JSON 日志按 500MB/天估算（INFO 级别），建议节点日志轮转/集中采集（Filebeat/Vector 等）。
- Postgres 逻辑备份：每份约 0.5~2× 数据库大小压缩；7 份 + 余量按 20Gi 预留。
- Redis：队列/事件流按 `run_event_ttl_seconds=3600` 自动过期，5Gi 足够。

### 4.4 扩缩容触发

- API：CPU > 70% 持续 5m 或 P95 > 1s → 增加副本（保持 `maxUnavailable: 0`）。
- Worker：队列积压（Arq 队列深度/任务等待）或 P95 耗时上升 → 增加 worker 副本；单机并发可调 `LOGAGENT_WORKER_MAX_JOBS`。
- Postgres：连接数、慢查询、磁盘 > 70%、索引膨胀 → 升配或迁移托管实例；迁移前按备份手册演练。
- LLM 配额：限流率上升 → 降低并发/切换端点/启用更便宜模型做规划（`LOGAGENT_LLM_CHEAP_MODEL`）。

## 5. 成本优化与守门

- 便宜模型做规划（cheap tier），强模型做取证/假设/Critic；预算守卫（tool calls / tokens / wall seconds）超限即降级。
- 证据合并去重、目录截断、每路检索候选上限 50、TopK ≤ 10 控制上下文成本。
- 每次运行的 token 用量记录到 `agent_runs` / Prometheus `logagent_llm_tokens_total`，按租户预算与告警阈值审视成本。
- 发布前必须通过离线评测门禁与负载基线；容量相关的配置变更（worker max_jobs、副本数、保留 commit 数）同步更新本手册。
