# log-agent 参考手册

生产级日志分析 Agent，面向线上事故排查与告警辅助。它把**日志、代码、变更记录**放在同一条证据链里，输出可追溯的根因报告，而不是只做日志问答。

> 本文档是完整参考：配置项、CLI/HTTP 用法、各能力详细语义与故障排查。项目概览见 [README.md](../README.md)，阶段交付清单见 [CHANGELOG.md](../CHANGELOG.md)，完整设计见 [plan.md](../plan.md)。

## 解决的问题

线上告警发生后，排查通常要跨多个系统：日志平台查错误、代码仓库找堆栈对应位置、发布系统看最近变更、翻历史事故记录。这个项目把这些动作收敛成一条自动化的取证与推理流程：

| 场景 | 说明 |
|---|---|
| 告警根因分析 | 告警进入后自动检索/聚合日志、定位部署 commit 代码、关联近期提交与 diff，生成带证据引用的根因假设与处置建议 |
| 对话式日志排查 | 用自然语言提问，Agent 自主规划时间窗、服务范围与查询组合，答案附带引用 |
| 告警去重与降噪 | 告警指纹、时间窗合并、幂等重放、风暴抑制，避免重复告警制造噪音 |
| 变更关联 | 基于服务目录中的部署 commit，查询时间窗内提交、文件 diff 与托管平台 PR/MR 元数据，辅助定位疑似回归变更 |

核心设计原则：

- **证据优先**：每条结论必须能追溯到日志事件、`repo@commit:path:line` 或变更记录。
- **版本对齐**：代码分析针对实际部署的 commit，而不是仓库 HEAD；拿不到部署版本时显式降级。
- **只读安全**：所有查询工具只读，日志与代码内容一律视为不可信数据，防止提示注入。
- **适配器可插拔**：日志源、代码托管、变更来源都通过统一接口接入，不绑定单一平台。

## 架构

```
入口层  REST/SSE · CLI · IM / Web 控制台
          │
API 层  FastAPI（无状态，鉴权/租户/限流）
          │
执行层  Redis 队列 → Arq Worker → LangGraph（检查点、并行取证、人工中断）
          │
领域层  告警归一/去重 · 事故生命周期 · 证据服务 · 报告 · 通知
          │
适配层  LogSource（Fake/File/Loki/ClickHouse/Elasticsearch）
        RepoConnector（GitHub/GitLab/通用 Git）+ 服务目录部署映射
        KnowledgeServices（Runbook / Case Memory）
          │
存储    PostgreSQL（元数据/检查点/代码索引/向量）· Redis（队列/事件流）· 可选 MinIO/S3（部署/备份）
```

更详细的组件拓扑、图编排与代码感知根因设计见 [plan.md](../plan.md)。

## 快速开始

### 前置条件

- Python 3.11（由 uv 自动管理，无需手动安装）
- [uv](https://docs.astral.sh/uv/)（Python 包与虚拟环境管理器）
- Docker Desktop / Docker Engine
- Git

安装 uv（若尚未安装）：

```powershell
# Windows PowerShell
powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
```

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### 启动步骤

```bash
# 1. 启动本地依赖（Postgres / Redis / MinIO）
docker compose up -d --wait

# 2. 创建 .venv 并安装依赖
uv sync

# 3. 准备环境变量（可选，默认值可直接用于本地开发）
cp .env.example .env            # Windows PowerShell: Copy-Item .env.example .env

# 4. 初始化数据库
uv run alembic upgrade head

# 5. 配置 LLM（对话排查必需，见下方「配置」）

# 6. 启动 API
uv run logagent serve --reload

# 7. 启动分析 Worker（另一个终端；HTTP 对话排查需要）
uv run arq logagent.worker.main.WorkerSettings
```

打开 <http://localhost:8000/docs> 查看 OpenAPI 文档。

健康检查：

```bash
curl http://localhost:8000/healthz   # 存活
curl http://localhost:8000/readyz    # 就绪（含数据库检查）
curl http://localhost:8000/metrics   # Prometheus 指标
```

### uv 常用命令

| 命令 | 作用 |
|---|---|
| `uv sync` | 按 `pyproject.toml` 创建/更新 `.venv` 并安装依赖 |
| `uv run <cmd>` | 在项目虚拟环境中执行命令，无需手动 activate |
| `uv add <pkg>` | 添加依赖并更新 `uv.lock` |
| `uv lock` | 仅重新解析并更新锁文件 |
| `uv python pin 3.11` | 固定项目 Python 版本（已写入 `.python-version`） |

> 依赖统一写入 `pyproject.toml`，不要手动 `pip install`；提交时一并提交 `uv.lock` 以保证环境可复现。

## 配置

所有配置使用 `LOGAGENT_` 前缀，可通过环境变量或 `.env` 提供。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `LOGAGENT_ENVIRONMENT` | `dev` | `dev` / `test` / `staging` / `prod` |
| `LOGAGENT_LOG_LEVEL` | `INFO` | 日志级别 |
| `LOGAGENT_API_HOST` / `LOGAGENT_API_PORT` | `0.0.0.0` / `8000` | API 监听地址 |
| `LOGAGENT_API_TOKEN` | 空 | 配置后 `/v1/*` 要求 `Authorization: Bearer <token>` |
| `LOGAGENT_DEFAULT_TENANT` | `default` | 未传 `X-Tenant-Id` 时使用的默认租户 |
| `LOGAGENT_DATABASE_URL` | `postgresql+psycopg://logagent:logagent@localhost:5432/logagent` | 数据库连接串 |
| `LOGAGENT_REDIS_URL` | `redis://localhost:6379/0` | Redis 连接串（Arq 队列与事件流） |
| `LOGAGENT_MAX_QUERY_HOURS` | `24` | 单次日志查询时间窗上限（小时） |
| `LOGAGENT_MAX_QUERY_LIMIT` | `500` | 单次日志查询条数上限 |
| `LOGAGENT_REQUEST_TIMEOUT_SECONDS` | `10` | 外部请求/查询超时 |
| `LOGAGENT_FILE_SOURCE_PATH` | 空 | 本地 JSONL/文本日志文件路径，配置后启用 file 源 |
| `LOGAGENT_FAKE_SOURCE_ENABLED` | `true` | 启用内置演示日志源 |
| `LOGAGENT_OTEL_ENABLED` | `false` | 是否启用 OpenTelemetry OTLP 上报 |
| `LOGAGENT_OTEL_ENDPOINT` | `http://localhost:4317` | OTLP Collector 地址 |
| `LOGAGENT_LLM_PROTOCOL` | `openai` | `openai`（OpenAI 兼容端点）或 `anthropic`（官方 SDK） |
| `LOGAGENT_LLM_API_KEY` | 空 | **必填**（对话排查），未配置时接口返回 503 |
| `LOGAGENT_LLM_MODEL` | 空 | **必填**，强模型（取证/结论）；anthropic 协议示例 `claude-opus-5-5` |
| `LOGAGENT_LLM_CHEAP_MODEL` | 空 | 便宜模型（规划），留空与强模型相同 |
| `LOGAGENT_LLM_BASE_URL` | 空 | OpenAI 兼容端点地址（DeepSeek/通义/Kimi/GLM/vLLM）；anthropic 可留空 |
| `LOGAGENT_LLM_TIMEOUT_SECONDS` | `60` | LLM 请求超时 |
| `LOGAGENT_LLM_MAX_RETRIES` | `1` | LLM 客户端最大重试次数 |
| `LOGAGENT_LLM_EFFORT` | `medium` | anthropic 协议思考深度 `low`~`max` |
| `LOGAGENT_AGENT_MAX_TOOL_CALLS` | `12` | 单次运行工具调用预算 |
| `LOGAGENT_AGENT_MAX_TOKENS` | `60000` | 单次运行 token 预算 |
| `LOGAGENT_AGENT_MAX_WALL_SECONDS` | `300` | 单次运行墙钟预算 |
| `LOGAGENT_ANALYST_MAX_STEPS` | `8` | 取证分析员 ReAct 步数上限 |
| `LOGAGENT_ANALYST_MAX_TOOL_CALLS` | `6` | 单个分析员一次运行最多执行的工具调用数（避免占满全局工具预算） |
| `LOGAGENT_AGENT_SEARCH_LIMIT` | `50` | Agent 日志检索单次返回条数上限 |
| `LOGAGENT_CHECKPOINTER` | `postgres` | 图检查点存储；`memory` 用于无 Postgres 的本地演示 |
| `LOGAGENT_RUN_EVENT_TTL_SECONDS` | `3600` | 运行结束事件在 Redis Stream 的保留秒数 |
| `LOGAGENT_WORKER_JOB_TIMEOUT_SECONDS` | `600` | Arq 单任务超时秒数 |
| `LOGAGENT_WEBHOOK_SECRET` | 空 | 入站 Webhook HMAC 密钥；生产必填，开发留空会跳过签名并记审计 |
| `LOGAGENT_WEBHOOK_SIGNATURE_TOLERANCE_SECONDS` | `300` | 签名时间戳允许偏差 |
| `LOGAGENT_WEBHOOK_MAX_BODY_BYTES` | `1048576` | Webhook 请求体上限（1 MiB） |
| `LOGAGENT_ALERT_DEDUPE_WINDOW_MINUTES` | `30` | 同指纹去重窗口 |
| `LOGAGENT_ALERT_STORM_THRESHOLD` | `20` | 窗口内告警数超过该值进入风暴抑制 |
| `LOGAGENT_ALERT_MAX_PER_PAYLOAD` | `100` | 单个 Webhook 最多告警条数 |
| `LOGAGENT_ALERT_RATE_LIMIT_PER_MINUTE` / `..._BURST` | `600` / `100` | 租户级令牌桶补充速率与突发容量 |
| `LOGAGENT_NOTIFICATION_CHANNELS` | `["log"]` | 通知渠道 JSON 列表：`log` / `webhook` |
| `LOGAGENT_NOTIFY_WEBHOOK_URL` | 空 | 出站通知 Webhook 地址 |
| `LOGAGENT_NOTIFY_WEBHOOK_SECRET` | 空 | 出站通知 HMAC 密钥 |
| `LOGAGENT_NOTIFICATION_TIMEOUT_SECONDS` | `10` | 单次通知超时 |
| `LOGAGENT_NOTIFICATION_MAX_ATTEMPTS` | `5` | 通知最大尝试次数，超过进入死信 |
| `LOGAGENT_SCAN_ENABLED` | `false` | 启用 Worker 定时日志异常扫描（命中规则自动建事故、通知并触发分析报告） |
| `LOGAGENT_SCAN_INTERVAL_SECONDS` | `60` | 扫描节流间隔（Redis 锁 TTL；Worker cron 每分钟检查一次） |
| `LOGAGENT_SCAN_LOOKBACK_MINUTES` | `5` | 默认扫描时间窗（分钟），规则可单独覆盖 |
| `LOGAGENT_SCAN_RULES_PATH` | 空 | 扫描规则 YAML 路径；留空使用默认 `error_logs` 规则 |
| `LOGAGENT_REPO_CACHE_DIR` | `./data/repos` | bare 仓库缓存根目录（按租户/仓库隔离，只读） |
| `LOGAGENT_CATALOG_DIR` | `./catalog` | 服务目录 YAML 根目录（按 `<tenant>/*.yaml` 组织） |
| `LOGAGENT_CODE_INDEX_KEEP_COMMITS` | `5` | 每仓库保留最近 N 个已索引 commit；部署引用项豁免清理 |
| `LOGAGENT_CODE_INDEX_TIMEOUT_SECONDS` | `300` | 单次代码索引耗时上限，超时置 failed |
| `LOGAGENT_GIT_TIMEOUT_SECONDS` | `60` | 单次 git CLI 调用超时 |
| `LOGAGENT_CODE_SEARCH_MAX_LIMIT` | `10` | 代码检索 TopK 上限 |
| `LOGAGENT_STACKTRACE_MAX_FRAMES` | `20` | 堆栈解析帧数上限 |
| `LOGAGENT_EMBEDDING_PROVIDER` | `none` | `none`（保持 FTS-only）/ `openai_compatible`（TEI、vLLM、OpenAI 兼容 `/embeddings`）/ `hash`（确定性词袋嵌入，仅测试/冒烟） |
| `LOGAGENT_EMBEDDING_BASE_URL` | 空 | 嵌入端点基础地址，如 `http://localhost:8080/v1`（TEI）或 `http://localhost:8000/v1`（vLLM）；`openai_compatible` 必填 |
| `LOGAGENT_EMBEDDING_API_KEY` | 空 | 嵌入端点 Bearer key；不落日志/错误 |
| `LOGAGENT_EMBEDDING_MODEL` | `bge-m3` | 嵌入模型名；同时作为 `code_embeddings.model` 隔离键 |
| `LOGAGENT_EMBEDDING_DIMENSIONS` | `1024` | 向量维度，必须与模型输出一致（bge-m3 为 1024） |
| `LOGAGENT_EMBEDDING_TIMEOUT_SECONDS` | `10` | 嵌入请求超时 |
| `LOGAGENT_EMBEDDING_BATCH_SIZE` | `32` | 索引时每批嵌入的切块数 |
| `LOGAGENT_EMBEDDING_MAX_CHARS` | `4000` | 送出嵌入前单段文本截断长度（先脱敏后截断） |
| `LOGAGENT_RERANK_BASE_URL` | 空 | 重排端点基础地址（自动追加 `/rerank`）；设置即启用重排 |
| `LOGAGENT_RERANK_API_KEY` | 空 | 重排端点 Bearer key |
| `LOGAGENT_RERANK_MODEL` | 空 | 重排模型名（请求体 `model` 字段，可选） |
| `LOGAGENT_RERANK_TIMEOUT_SECONDS` | `10` | 重排请求超时 |
| `LOGAGENT_RERANK_MAX_CANDIDATES` | `20` | 融合后送入重排的候选上限 |
| `LOGAGENT_CODE_SEARCH_RRF_K` | `60` | RRF 融合常数 k |
| `LOGAGENT_CODE_SEARCH_CANDIDATE_LIMIT` | `50` | FTS / 向量每路候选上限 |
| `LOGAGENT_CRITIC_MAX_ROUNDS` | `1` | Critic 判定需补充取证时的最大回边轮数 |
| `LOGAGENT_HUMAN_REVIEW_SEVERITY` | `critical` | 告警分析触发人工确认的最低严重级别：`never` / `warning` / `high` / `critical` |
| `LOGAGENT_LOG_JSON` | `false` | 生产启用结构化 JSON 日志（K8s ConfigMap 默认 `true`） |
| `LOGAGENT_API_GRACEFUL_SHUTDOWN_SECONDS` | `30` | uvicorn 优雅关闭等待秒数（与 K8s `terminationGracePeriodSeconds` 配合） |
| `LOGAGENT_WORKER_MAX_JOBS` | `10` | Arq Worker 并发任务上限 |
| `LOGAGENT_WORKER_JOB_COMPLETION_WAIT_SECONDS` | `30` | Worker 收到 SIGTERM 后等待在途任务完成的秒数 |
| `LOGAGENT_IM_BOT_SECRET` | 空 | IM 入站 Webhook HMAC 密钥（`X-Logagent-Timestamp/Signature`；生产必填，开发留空跳过并审计） |
| `LOGAGENT_IM_REPLY_WEBHOOK_URL` | 空 | IM 机器人结论回复的出站 Webhook 地址（未配置则不回复） |
| `LOGAGENT_IM_REPLY_TIMEOUT_SECONDS` | `10` | IM 回复投递超时 |
| `LOGAGENT_LOKI_BASE_URL` | 空 | Loki 基础地址（如 `http://loki:3100`），设置后注册 `loki` 日志源 |
| `LOGAGENT_LOKI_TENANT_ID` | 空 | Loki 多租户头 `X-Scope-OrgID` |
| `LOGAGENT_LOKI_TOKEN` | 空 | Loki Bearer Token（可选） |
| `LOGAGENT_LOKI_TIMEOUT_SECONDS` | `10` | Loki 请求超时 |
| `LOGAGENT_LOKI_MAX_RANGE_HOURS` | `168` | Loki 查询时间窗上限 |
| `LOGAGENT_CLICKHOUSE_URL` | 空 | ClickHouse HTTP 地址（如 `http://clickhouse:8123`），设置后注册 `clickhouse` 日志源 |
| `LOGAGENT_CLICKHOUSE_DATABASE` | `default` | ClickHouse 数据库（标识符白名单校验） |
| `LOGAGENT_CLICKHOUSE_TABLE` | `logs` | ClickHouse 日志表（标识符白名单校验） |
| `LOGAGENT_CLICKHOUSE_USER` / `_PASSWORD` | 空 | ClickHouse 只读用户凭据（经请求头传递，不进 URL/错误） |
| `LOGAGENT_CLICKHOUSE_TIMEOUT_SECONDS` | `10` | ClickHouse 请求超时 |
| `LOGAGENT_CLICKHOUSE_MAX_RANGE_HOURS` | `168` | ClickHouse 查询时间窗上限 |
| `LOGAGENT_ELASTICSEARCH_URL` | 空 | Elasticsearch/OpenSearch 地址（如 `http://es:9200`），设置后注册 `elasticsearch` 日志源 |
| `LOGAGENT_ELASTICSEARCH_INDEX` | `logs` | 索引/别名（允许 `logs-*` 通配；白名单校验） |
| `LOGAGENT_ELASTICSEARCH_USER` / `_PASSWORD` | 空 | Basic 认证（与 API Key 二选一，仅放请求头） |
| `LOGAGENT_ELASTICSEARCH_API_KEY` | 空 | `Authorization: ApiKey <key>`（优先于 Basic） |
| `LOGAGENT_ELASTICSEARCH_TIMEOUT_SECONDS` | `10` | 请求超时 |
| `LOGAGENT_ELASTICSEARCH_MAX_RANGE_HOURS` | `168` | 查询时间窗上限 |
| `LOGAGENT_ELASTICSEARCH_TIMESTAMP_FIELD` | `@timestamp` | 时间字段 |
| `LOGAGENT_ELASTICSEARCH_SERVICE_FIELD` | `service` | 服务字段 |
| `LOGAGENT_ELASTICSEARCH_LEVEL_FIELD` | `level` | 级别字段 |
| `LOGAGENT_ELASTICSEARCH_MESSAGE_FIELD` | `message` | 消息字段 |
| `LOGAGENT_RUNBOOK_DIR` | `./runbooks` | Runbook 根目录，按 `<tenant>/*.md` 组织 |
| `LOGAGENT_KNOWLEDGE_TOP_K` | `5` | 知识检索默认 TopK（1~10） |
| `LOGAGENT_RUNBOOK_MAX_BYTES` | `262144` | Runbook 管理 API 单文件内容字节上限（超限 413） |

## 使用

### CLI

```bash
# 内置演示日志源
uv run logagent search --source fake --since 2h --level error --limit 5

# 查询本地 JSONL 或文本日志（按需指定字段）
uv run logagent search --source file --path ./data/app.jsonl \
  --since 1h --service payment-api --keyword timeout

# 查看已配置的日志源及能力
uv run logagent sources
```

`--since` / `--until` 支持 `now`、`30m`、`2h`、`1d` 和 ISO8601；`--service`、`--level`、`--keyword` 可重复传入。

### 对话式排查（P1）

```bash
# 本地直跑 LangGraph，流式打印取证进度（--memory 无需 Postgres）
uv run logagent chat "payment-api 最近为什么支付超时？" --service payment-api --since 2h --memory

# 输出最终结果 JSON（答案 + 证据 + 降级标记）
uv run logagent chat "错误分布是什么样" --json
```

需要先配置 LLM（`LOGAGENT_LLM_API_KEY` / `LOGAGENT_LLM_MODEL` / `LOGAGENT_LLM_BASE_URL`）。
未配置时命令与 HTTP 接口都会返回明确的「LLM 未配置」错误。

### HTTP 对话排查 + SSE

```bash
# 1. 提交排查（API 只投递，分析在 Worker 中执行）
curl -X POST http://localhost:8000/v1/chat \
  -H "Content-Type: application/json" -H "X-Tenant-Id: default" \
  -d '{"question": "payment-api 为什么超时？", "service": "payment-api", "since": "2h"}'
# -> 202 {"run_id": "...", "events": "/v1/chat/<id>/events", "result": "/v1/chat/<id>"}

# 2. 订阅取证进度（SSE：progress / plan / tool_call / tool_result / answer / done）
curl -N http://localhost:8000/v1/chat/<run_id>/events

# 3. 查询最终结果
curl http://localhost:8000/v1/chat/<run_id>
```

`GET /v1/chat/{run_id}` 返回运行状态、最终答案、token 统计与引用证据详情 `evidence`（`id`/`kind`/`source`/`locator`/`excerpt`/`query`/`score` 等），证据持久化在 `agent_runs.evidence`（迁移 `0008_agent_run_evidence`）；历史记录没有保存证据详情时 `evidence=[]`，控制台回退为仅显示引用 ID。

事件写入 Redis Stream（可回放 + 实时尾随）；Worker 崩溃后重试同一任务会从
Postgres 检查点恢复，已完成节点不重复执行、不重复烧 token。

### 告警 Webhook（P2）

`POST /v1/alerts/{provider}` 支持 `alertmanager`、`grafana`、`generic`。请求体上限 1 MiB；生产环境必须配置 `LOGAGENT_WEBHOOK_SECRET`，否则返回 503。

签名公式：`sha256=HMAC_SHA256(secret, "<unix_seconds>." + raw_body)`。请求头：

| 请求头 | 说明 |
|---|---|
| `X-Logagent-Timestamp` | Unix 秒，默认允许 ±300 秒偏差 |
| `X-Logagent-Signature` | 上式计算值 |
| `X-Logagent-Idempotency-Key` | 可选；重复投递返回 `replay`，不重复计数 |
| `X-Tenant-Id` | 租户 |

```python
import hashlib, hmac, json, time, urllib.request

body = json.dumps({
    "name": "HighErrorRate", "service": "payment-api",
    "severity": "critical", "starts_at": "2026-12-13T11:50:00Z",
}).encode()
ts = str(int(time.time()))
sig = "sha256=" + hmac.new(
    b"your-secret", f"{ts}.".encode() + body, hashlib.sha256
).hexdigest()
request = urllib.request.Request(
    "http://localhost:8000/v1/alerts/generic", data=body,
    headers={
        "Content-Type": "application/json", "X-Tenant-Id": "default",
        "X-Logagent-Timestamp": ts, "X-Logagent-Signature": sig,
    },
    method="POST",
)
print(urllib.request.urlopen(request).read().decode())
```

语义：

- 未提供 `X-Logagent-Idempotency-Key` 时，每次投递都按一次告警处理，由指纹去重合并计数；提供该头时，相同 key 视为重放并返回 `replay`，不重复计数；
- 30 分钟内同指纹（租户 + 服务 + 告警名 + 稳定标签）合并为一个事故，`occurrence_count` 累加，不重复创建通知；
- 窗口内计数超过 `LOGAGENT_ALERT_STORM_THRESHOLD` 后进入 `suppressed`，只累计计数并发送一次 `storm_detected`；
- `resolved` 告警不会自动关闭事故，生命周期由人工确认/关闭；
- 通知落 `notification_deliveries`，失败按 `2**attempts` 秒退避，超过 `LOGAGENT_NOTIFICATION_MAX_ATTEMPTS` 进入 `dead`；Worker 每分钟扫描到期记录补投。

**定时日志异常扫描**

除外部 Webhook 外，Worker 可定时扫描各租户启用服务的日志源，命中规则后自动复用告警入库闭环（建事故、通知、自动分析报告）：

- 开启：`LOGAGENT_SCAN_ENABLED=true`；Worker cron 每分钟触发一次，并用 Redis 间隔锁按 `LOGAGENT_SCAN_INTERVAL_SECONDS` 节流，多 Worker 不会重复扫描。
- 默认规则 `error_logs`：窗口 `LOGAGENT_SCAN_LOOKBACK_MINUTES` 内命中 `error` / `fatal` / `critical` 级别达到 1 条即建单（`severity=warning`）。
- 自定义规则（`LOGAGENT_SCAN_RULES_PATH`，YAML 列表或 `rules:` 字段）：

```yaml
rules:
  - name: frontend_nginx_errors
    services: [frontend]          # 留空扫描全部启用服务
    log_sources: [frontend-err]   # 留空使用服务目录路由的全部日志源
    levels: [error, fatal]
    keywords: [upstream]          # 关键词为 AND 语义，可为空
    threshold: 1                  # 窗口内命中条数阈值
    window_minutes: 5             # 留空使用 LOGAGENT_SCAN_LOOKBACK_MINUTES
    severity: warning
```

- 规则未显式指定 `log_sources` 时默认跳过内置 `fake` 演示源，避免合成日志产生噪声事故。
- 同一指纹在去重窗口（`LOGAGENT_ALERT_DEDUPE_WINDOW_MINUTES`，默认 30 分钟）内存在未关闭事故时跳过扫描（避免每分钟重复建单）；超出去重窗口或事故关闭后若异常仍存在会再次建单。命中后入队通知投递，并在配置 LLM 时自动入队 `analyze_incident`。
- 手动单次执行（不依赖 Worker cron）：

```bash
uv run logagent scan --tenant default --rules ./scan_rules.yaml
uv run logagent scan --json --no-enqueue
```

### 事故与审计（P2）

```bash
curl "http://localhost:8000/v1/incidents?status=open" -H "X-Tenant-Id: default"
curl -X POST http://localhost:8000/v1/incidents/<id>/ack \
  -H "X-Tenant-Id: default" -H "X-Actor: alice"
curl -X POST http://localhost:8000/v1/incidents/<id>/close -H "X-Tenant-Id: default"
curl -X POST http://localhost:8000/v1/incidents/<id>/reopen -H "X-Tenant-Id: default"
curl "http://localhost:8000/v1/audit?action=incident.created&limit=20" \
  -H "X-Tenant-Id: default"
```

状态流转：`open → analyzing → analyzed → acknowledged → closed`，`closed → open` 可重开；非法转换返回 409。`ack/close/reopen` 可手动调用，`analyzing/analyzed` 由告警自动分析或 `POST /v1/incidents/{id}/analyze` 手动触发分析流程驱动。

### 代码情报（P3a）

P3a 交付结构化代码情报：服务目录、Git 连接器（通用 Git + GitHub/GitLab PR/MR 元数据增强）、bare 缓存、tree-sitter 符号与切块、按部署 commit 的全文检索、四语言堆栈解析与 8 个只读代码工具。P3b 在其上补齐向量检索、RRF 混合检索与重排（见下节）。

**服务目录 YAML**（`LOGAGENT_CATALOG_DIR/<tenant>/<service>.yaml`）：

```yaml
service: payment-api
team: payment-platform
repos:
  - provider: gitlab            # generic / github / gitlab
    project: pay/payment-api    # 也是 repos.name 自然键
    path_prefix: ""             # monorepo 子路径（索引仅收录该前缀下文件）
    language: java
    url: ""                     # github/gitlab 可省略用默认地址；generic 必须显式给出
    credential_env: GITLAB_TOKEN # 只保存环境变量名，不落库 token
log_sources: [es_prod, loki_prod]   # 声明后该服务日志只路由到这些源
deploys:
  prod: { commit: abc1234, deployed_at: 2026-12-15T10:00:00Z, by: ci }
  staging: { commit: def5678, deployed_at: 2026-12-15T11:00:00Z, by: ci }
runbook: pay/payment-api/runbook.md
owners: ["@payment-team"]
```

`POST /v1/catalog/sync` 按租户加载目录：YAML 是事实来源，`repos[]` 自动 upsert 到 `repos` 表；已从 YAML 移除的服务标记 `is_active=false`（不物理删除）；任一文件非法则整批 400 且不写入。`log_sources` 未声明或无目录条目时保持原有全部日志源候选行为。

索引管线会按仓库映射的 `path_prefix` 过滤文件：只收录该前缀目录下的文件并提取符号/切块/向量，避免 monorepo 其他子目录污染代码检索与符号定位；代码定位与 owner 匹配也优先选择匹配前缀的仓库。

**代码管理 API**

| 端点 | 方法 | 说明 |
|---|---|---|
| `/v1/catalog/services` | GET | 列出服务目录条目（`?include_inactive=true` 含停用） |
| `/v1/catalog/sync` | POST | 从 YAML 目录同步服务目录（写 `catalog.synced` 审计） |
| `/v1/catalog/services/{name}/deploys/{env}` | PUT | 更新某环境部署 commit（写 `catalog.deploy_updated` 审计） |
| `/v1/repos` | GET/POST | 列出/注册仓库；响应只含 `credential_env` 变量名，永不回显 token |
| `/v1/repos/{id}/index` | POST | 触发指定 commit 索引（202，异步入队 `index_repo_commit`） |
| `/v1/repos/{id}/index/{commit}` | GET | 查询索引状态/错误/符号与切块计数/时间 |

**CLI**

```bash
uv run logagent catalog sync --tenant default --catalog-dir ./catalog
uv run logagent index-repo acme/demo <commit> --tenant default
uv run logagent resolve-stack ./stack.txt payment-api --tenant default --json
```

**代码工具（8 个只读工具）**

| 工具 | 作用 | 约束/降级 |
|---|---|---|
| `resolve_stacktrace` | 解析 Java/Python/Go/Node 堆栈 → 部署 commit 符号与源码片段 | ≤20 帧；未索引/无部署 commit 降级，行号错位标 `version_mismatch` |
| `code_search` | 基于部署 commit 的全文检索（Postgres FTS / SQLite 降级实现） | TopK ≤10，块 ≤80 行；默认只查部署 commit，不回退 HEAD |
| `symbol_lookup` | 精确符号定义 + grep 启发式调用方 | 需精确 fqname |
| `read_code` | 读取指定 commit 文件行范围 | ≤200 行，拒绝路径穿越 |
| `recent_changes` | 部署 commit 时间窗内提交 + diff + 托管 PR 元数据 | 窗口 ≤168 小时，最多 20 条 |
| `blame` | 行 blame 按 `(sha, author)` 分组 | ≤200 行 |
| `owners` | CODEOWNERS（`.github/CODEOWNERS` / `CODEOWNERS` / `docs/CODEOWNERS`） | 未命中回退服务目录 `owners` |
| `related_tests` | 按符号名/测试文件命名启发式找候选测试 | 结果标注「供人工验证」 |

降级原因（`ToolResult.degraded=true` + `reason`）：`code_not_configured`、`no_deploy_commit`、`no_service_repos`、`index_not_ready`、`version_mismatch`、`stacktrace_unparsed`、`no_catalog_deploys`、`no_indexed_deploy_commits`、`repo_not_found` 等；禁止编造代码位置。

**安全与运行说明**

- token 只能通过 `credential_env` 指定的环境变量提供，不落库、不进 argv/URL、日志/审计/错误消息统一脱敏；仓库缓存为只读 bare 仓库，永不 checkout 或执行仓库代码。
- 代码内容、注释、CODEOWNERS、commit message、PR 标题均作为不可信数据，工具输出包裹在 `<untrusted_code_data>…</untrusted_code_data>` 内并做 `redact()` 脱敏。
- 所有业务表与查询强制 `tenant_id` 过滤，跨租户返回 404 / 空结果。
- Postgres 全文检索依赖 `alembic upgrade head` 创建 `0003_code_intel`（含 `content_tsv` 生成列与 GIN 索引）；Docker 环境冒烟：`uv run python scripts/smoke_p3.py`。
- **代码工具接入聊天与告警图（P4）**：`GraphDeps.code` 配置后，`log_analyst` 与 `code_analyst` 并行取证，代码分析员使用全部 8 个只读代码工具（`deps.code is None` 时立即跳过、不调用 LLM）；`GraphDeps.tool_registry()` 仍只含日志工具，代码工具通过 `code_tool_registry()` 注入代码分析员。
- `code_search recall@10（smoke_p3）: 24/24 = 1.000`（门禁阈值 ≥ 0.7；语料为 3 仓库 × 4 语言 × 24 条查询，Postgres FTS 实测）

### 混合检索（P3b）

P3b 在 P3a 的按部署 commit 全文检索之上补齐：可插拔 embedding、pgvector 向量检索、RRF 融合与可选 reranker 重排。**默认 `LOGAGENT_EMBEDDING_PROVIDER=none`，行为与 P3a FTS-only 完全一致**；配置后 `code_search` 与堆栈降级关键词检索自动走 `HybridCodeSearch`。

- **存储**：迁移 `0004_code_embeddings` 创建 `code_embeddings` 表（`embedding` 为 pgvector `vector`，按 `chunk_id` 级联、`model` 隔离）与 `repo_commits.embedded_count`；Docker 镜像使用 `pgvector/pgvector:pg16`，升级后执行 `uv run alembic upgrade head`。
- **索引**：`RepoIndexer` 在切块后分批生成 embedding；embedding 失败或超时只记日志/指标（`code.embedding_failed`、`logagent_code_embedding_jobs_total`），索引仍 `ready` 且 `embedded_count=0`，FTS 可用。重索引/清理旧 commit 会同步替换/删除 embedding。
- **检索**：FTS 候选 + 向量候选（每路 ≤ `code_search_candidate_limit`）按 `RRF(k=60)` 融合，沿用部署 commit 范围、prod 优先去重、租户隔离与 TopK ≤10；可选 reranker 对前 N 个候选重排。

本地/自托管 embedding 与重排示例（TEI / vLLM）：

```bash
# 本地 TEI / vLLM 提供 OpenAI 兼容 /embeddings 端点
export LOGAGENT_EMBEDDING_PROVIDER=openai_compatible
export LOGAGENT_EMBEDDING_BASE_URL=http://localhost:8080/v1
export LOGAGENT_EMBEDDING_MODEL=bge-m3
export LOGAGENT_EMBEDDING_DIMENSIONS=1024
export LOGAGENT_EMBEDDING_API_KEY=optional-secret      # 可选

# 可选：启用重排（POST {base}/rerank，兼容 TEI 列表与 Cohere results 响应）
export LOGAGENT_RERANK_BASE_URL=http://localhost:8081
export LOGAGENT_RERANK_MODEL=bge-reranker-v2-m3

# 无需真实模型时可使用确定性 hash 嵌入（仅开发/测试/冒烟，不代表语义质量）
export LOGAGENT_EMBEDDING_PROVIDER=hash
export LOGAGENT_EMBEDDING_DIMENSIONS=256
```

`GET /v1/repos/{id}/index/{commit}` 返回 `embedded_count`；旧 commit 未生成向量时检索会降级为 FTS 并标注 `embeddings_missing`，重新索引即可回填。

**降级语义**（`CodeSearchResult.degraded=true` + `reason`，`code_search` 工具透传）：

| reason | 场景 | 兜底行为 |
|---|---|---|
| `embedding_unavailable` | query embedding 请求失败/维度不符 | 仅 FTS（仍限定部署范围） |
| `embeddings_missing` | 作用域内无当前 model 的向量 | 仅 FTS（仍限定部署范围） |
| `rerank_unavailable` | 重排请求失败 | 按 RRF 顺序返回 |

Docker 环境冒烟（需 `pgvector/pgvector:pg16` + `alembic upgrade head`）：

```bash
uv run python scripts/smoke_p3b.py
```

检索基线：`smoke_p3` 记录 Postgres FTS recall@10 = **24/24 = 1.000**；`smoke_p3b`（Postgres 16 + pgvector、`hash` 测试嵌入）实测 FTS 与 hybrid recall@10 均为 **24/24 = 1.000**（`code_search` 工具证据 locator 含部署 commit）。

### 代码感知根因分析（P4）

P4 把日志取证、代码定位、变更关联、假设生成、Critic 验证、人工确认与结构化报告串成完整闭环，提示词版本升级为 `v20261225`（证据摘录采用堆栈感知摘要，保留异常头、`Caused by`、应用调用帧与顶部帧；scanner 告警注解携带堆栈摘要供代码分析员解析调用栈）：

```
plan ──并行──> log_analyst（日志工具） + code_analyst（8 个只读代码工具）
                    └──────────────┬─────────────────────────┘
                                merge_evidence（去重 + 稳定重编号 ev-0001…）
           chat 模式 ──> synthesize ──> finalize
           alert 模式 ──> generate_hypotheses ──> verify_hypotheses（Critic）
                              ▲                    │ 需要补充证据且未超 critic_max_rounds：回边重跑并行取证
                              └────────────────────┘
                                                   └──> human_review（按严重级别 interrupt）
                                                              └──> finalize（确定性报告）
```

- **告警分析闭环**：告警入库新建事故且配置了 LLM（`LOGAGENT_LLM_API_KEY` + `LOGAGENT_LLM_MODEL`）时自动入队 `analyze_incident`；worker 执行图并写回 `incidents.report` 与 `incident_evidence`，状态 `open/analyzed/acknowledged → analyzing → analyzed`。未配置 LLM 时事故保持原状，可稍后调用 `POST /v1/incidents/{id}/analyze` 手动触发。
- **报告规则**：假设生成与 Critic 均为强模型结构化输出；悬空引用先纠错重试一次，仍失败则过滤无效引用并降低置信度；无日志证据 → 最高 `low`；无代码证据或存在 `version_mismatch` → 最高 `medium`，缺失项写入 `missing_evidence`；输出前统一 `redact()`。
- **人工确认**：告警严重级别 ≥ `LOGAGENT_HUMAN_REVIEW_SEVERITY` 时 `human_review` 节点 `interrupt()`；worker 保存草稿报告（`needs_human=true`）并保持 `analyzing`，通过 `POST /v1/incidents/{id}/review` 提交 `approved/rejected` 后恢复同一检查点线程完成报告并转 `analyzed`。
- **降级**：LLM 故障/预算耗尽时生成规则化降级报告（`confidence=low`、`missing_evidence` 标明缺口）；代码未配置时聊天图保持 P1 行为且不产生额外 LLM 调用。
- **聊天入口**：`logagent chat` 与 worker `run_chat` 在配置后可注入代码服务，聊天分析也会并行使用代码工具。

```bash
# 手动触发/重跑告警分析
curl -X POST http://localhost:8000/v1/incidents/<id>/analyze -H "X-Tenant-Id: default"
# 人工确认（status=analyzing 且存在待确认草稿时）
curl -X POST http://localhost:8000/v1/incidents/<id>/review \
  -H "Content-Type: application/json" -H "X-Tenant-Id: default" \
  -d '{"decision":"approved","comment":"确认根因"}'
```

- **重新分析**：等待人工确认期间事故停在 `analyzing`，`POST /v1/incidents/{id}/analyze` 默认返回 409；确认无人处理或分析任务已失败时，用 `?force=true` 丢弃待确认草稿并重跑（重跑任务会删除检查点线程，旧草稿不再可被 `/review` 恢复）。

### 评测、加固与反馈（P5）

P5 补齐上线前的评测门禁、反馈闭环、安全/故障注入验证与负载基线：

**离线评测集与门禁**

- `src/logagent/eval/datasets/golden_v1.json`：**30 条 golden**（24 条代码检索 query + 6 条合成事故回放：Java/Python/Go/Node + 共享库），外加 5 个故障注入用例与 3 个注入安全检查。
- 运行方式：`uv run logagent eval`、`uv run logagent eval --json` 或 `uv run python scripts/eval_gate.py`（失败非零退出，CI 阻断）。
- 默认门禁（`EvalThresholds`）：`retrieval recall@10 ≥ 0.70`、`citation_validity_rate = 1.0`、`groundedness_rate ≥ 0.90`、`root_cause_hit_rate ≥ 0.75`、`fault_tolerance_rate = 1.0`、`injection_violations = 0`。
- 指标定义：`citation_validity`=假设引用全部可解析且无悬空；`groundedness`=每条假设有非空机制、引用证据摘要非空且机制标注所引 `[ev-xxxx]`；`root_cause_hit`=假设引用到 `expected_path_suffix` 对应的代码证据；故障用例=产出报告、无悬空引用、置信度非 high 且 `missing_evidence` 非空。
- 实测（确定性 `EvalRouter` + SQLite + 本地临时 git 语料，不触网、约 2.3s）：检索 recall@10 **24/24 = 1.000**、citation **1.000**、groundedness **1.000**、root cause hit **6/6 = 1.000**、fault tolerance **5/5 = 1.000**、injection violations **0**。
- CI（[.github/workflows/ci.yml](../.github/workflows/ci.yml)）：`ruff` → `mypy` → `pytest` → `eval_gate.py` → `load_test.py`。

**反馈闭环与在线指标**

| 端点 | 方法 | 说明 |
|---|---|---|
| `/v1/incidents/{id}/feedback` | POST | 对报告打标 `{"rating": "correct"\|"partial"\|"wrong", "comment": "..."}`；需已有报告（否则 409）；评论脱敏后落 `incident_feedback` + 审计 `incident.feedback_submitted`；返回 201 |
| `/v1/incidents/{id}/feedback` | GET | 查询该事故的反馈历史（租户内，新→旧；跨租户 404） |

- 迁移 `0005_incident_feedback` 新增 `incident_feedback` 表（租户/事故与租户/评分索引）。
- 新增 Prometheus 指标：`logagent_feedback_total{rating}`、`logagent_incident_resolution_seconds`（创建→关闭）、`logagent_incident_reopens_total`、`logagent_incident_reanalysis_total{trigger}`、`logagent_llm_requests_total{tier,outcome}`、`logagent_llm_tokens_total{tier,direction}`。

**安全与故障加固**

- 新增 `logagent.llm.untrusted.escape_untrusted_tags` / `wrap_untrusted`：日志/代码工具与证据目录统一转义内嵌的 `<untrusted_*>`/`</untrusted_*>` 标签，防止闭合包裹逃逸，同时保留普通 `<T>` / 比较符。
- Critic 验证失败（`critic_degraded`）时报告置信度封顶 `medium` 并在 `missing_evidence` 标注 `critic_verification`。
- 故障注入测试覆盖：LLM 全不可用/限流、Hypotheses 失败、Critic 失败、日志源超时、代码未配置/未索引；全部产出合法降级报告且无悬空引用。红队测试覆盖包裹逃逸、提示词护栏、未知工具拒绝与脱敏。

**负载基线**

- `uv run python scripts/load_test.py`（默认 1000 告警 / 50 指纹）：去重率 **0.95**、事故 **50**、通知 **50**，门禁：去重率 ≥ 0.9、事故数 ≤ groups、P95 ≤ 500ms。
- 该脚本是 **SQLite 内存库上的去重/幂等正确性回放，不是并发性能基线**：输出的 P50/P95（≈ 1.1ms / 1.7ms）只反映内存库单进程开销，不可用于容量规划；生产入库延迟见 [容量与 SLO 手册](runbooks/capacity.md)。

### 生产上线准备（P6）

P6 交付可构建镜像、Kustomize 生产清单、备份恢复工具、发布校验脚本与运维手册：

- **镜像**：[Dockerfile](../Dockerfile) 多阶段（`python:3.11-slim` + `uv sync --frozen --no-dev`），runtime 安装 `git` 与 `postgresql-client-16`，非 root `uid=10001`，含 `HEALTHCHECK` 与优雅关闭参数；API/Worker/迁移/备份共用同一镜像，通过 command 区分（Worker `arq logagent.worker.main.WorkerSettings`、迁移 `alembic upgrade head`、备份 `python scripts/backup_postgres.py`）。
- **K8s（Kustomize）**：`deploy/k8s/base`（namespace、ServiceAccount/ConfigMap/Secret 占位、API/Worker Deployment、迁移 Job、PDB、Ingress、pgvector Postgres/Redis requirepass/MinIO StatefulSet、备份 CronJob/PVC、MinIO 版本化初始化 Job）与 `overlays/{staging,prod,canary}`；API/Worker 具备 startup/readiness/liveness 探针、`maxUnavailable: 0` 滚动、资源 requests/limits、只读根文件系统 + `/tmp` emptyDir、非 root 安全上下文、宽限 60s/120s。
  - 渲染校验：`kubectl kustomize deploy/k8s/overlays/prod`（base/staging/prod/canary 均已通过 `kubectl kustomize`；prod API 3 副本、Worker 2 副本，canary overlay 附带 `logagent-api-canary` 1 副本）。
- **备份恢复**：[src/logagent/ops/backup.py](../src/logagent/ops/backup.py) + `scripts/backup_postgres.py` / `scripts/restore_postgres.py`：pg_dump custom 格式、`.sha256` 边车、保留轮转（默认 7 份）、恢复前强制校验、`--verify-only`；DSN 密码经 `PGPASSWORD` 环境变量传递、不进 argv/错误消息；`scripts/configure_minio_versioning.sh` 与 `logagent-minio-init` Job 开启 MinIO 版本化。
- **发布校验**：`scripts/verify_deploy.py --base-url <url> [--expect-version <ver>]` 检查 `/healthz`、`/readyz`、`/metrics` 与版本；失败非零退出。
- **灰度/回滚**：prod 滚动发布 + canary overlay 引流观察，异常时 `kubectl rollout undo` 或切回旧 tag；数据库迁移采用 expand/contract 向前修复，不自动 downgrade。
- **运维文档**：[值班手册](runbooks/oncall.md) · [发布/灰度/回滚](runbooks/release.md) · [备份恢复](runbooks/backup-restore.md) · [容量与 SLO](runbooks/capacity.md)。
- **SLO**：API 可用性 99.9%、非 LLM P95 ≤ 2s、告警入库 P95 ≤ 500ms、分析完成率 ≥ 99%、代码索引新鲜度 ≤ 24h、评测门禁 100% 通过、RPO ≤ 24h（托管 PITR 可降至 ≤ 5m）、RTO ≤ 2h。
- **演练记录（2026-12-20）**：`docker build -t logagent:p6-local .` 成功，容器内确认 `uid=10001` 且含 `git`/`pg_dump 16.16`/`alembic`；使用临时 `postgres:16` 容器完成真实备份→删表→`--verify-only`→恢复→3 行数据核对通过。

```bash
# 镜像构建
docker build -t registry.example.com/logagent:$(git rev-parse --short HEAD) .

# 生产渲染与迁移（镜像 tag 替换为 commit sha 后）
kubectl kustomize deploy/k8s/overlays/prod > /tmp/logagent-prod.yaml
kubectl -n logagent delete job logagent-migrate --ignore-not-found
kubectl apply -k deploy/k8s/overlays/staging   # 或 prod / canary

# 发布后校验
uv run python scripts/verify_deploy.py --base-url https://logagent.example.com --expect-version 0.1.0

# 备份与恢复
uv run python scripts/backup_postgres.py --backup-dir ./backups --keep 7
uv run python scripts/restore_postgres.py --file ./backups/logagent-<ts>.dump --verify-only
uv run python scripts/restore_postgres.py --file ./backups/logagent-<ts>.dump
```

### Web 控制台 / IM 机器人 / 扩展日志源（P7a）

**Web 控制台**：API 直接托管离线可用的单页控制台，无需 Node 构建：

- 地址：`http://<api-host>:8000/console/`（根路径 `/` 的 JSON 也返回 `console` 链接）。
- 顶部填写租户（`X-Tenant-Id`）与 API Token（`LOGAGENT_API_TOKEN`，可选），存于 `sessionStorage`。
- 「事故与报告」：状态筛选/刷新事故列表；查看详情（报告摘要、影响、置信度、缺失证据、假设与验证、证据目录）；可触发/重跑分析、在 `analyzing + needs_human` 时提交人工确认、提交反馈并查看反馈历史。
- 「对话排查」：服务从服务目录加载为可多选列表（展示每个服务关联的日志源与仓库），提交问题/服务/时间窗 → `POST /v1/chat`（`services` 数组）→ 轮询结果并展示答案、引用证据详情（`id`/类型/来源/位置/摘录；旧记录无证据详情时回退为引用 ID）、置信度、后续建议与缺失证据。
- 「Runbook 管理」：按租户列出/读取/新建/编辑/删除 runbook（对应 `/v1/knowledge/runbooks` API），显示 UTF-8 字节数、保存/删除操作与状态提示。
- 「系统配置」：统一管理端（日志源 / 服务与仓库 / 代码索引），直接配置后下一次查询/分析立即生效，无需改 `.env` 或重启 API/Worker（见下方「统一管理端」）。
- 安全：严格 CSP meta（仅 `'self'`）、无外链/CDN/内联脚本，全部动态内容通过 `textContent` 渲染。

**IM 机器人**：`POST /v1/im/{provider}`（`generic` / `slack`）接收文本问题并异步复用对话排查：

- 入站鉴权：配置 `LOGAGENT_IM_BOT_SECRET` 时校验 `X-Logagent-Timestamp` + `X-Logagent-Signature`（算法同告警 Webhook）；生产未配置返回 503，开发环境跳过并审计 `im.signature_skipped`。`X-Tenant-Id` 指定租户。
- `generic` 载荷：`{"text": "...", "conversation_id": "room-1", "user": "alice", "service": "payment-api", "since": "1h"}`（`service`/`since` 可选）。
- `slack`：支持 `url_verification` 握手返回 `challenge`；支持 `{"event": {"type": "message", "text": "...", "channel": "C1", "user": "U1"}}`；自动忽略 bot 自身消息并剥离 `<@U...>` 提及。
- 流程：创建 `AgentRun(kind="im", input.im_reply)` → 入队 `run_chat`（202 返回 `run_id`）→ 完成后回复文本经 `LOGAGENT_IM_REPLY_WEBHOOK_URL` 投递（Slack 发 `{channel, text}`，generic 发 `IMReply` JSON；失败仅记 warning 不影响运行结果；回复经脱敏/截断，失败运行返回通用提示不泄漏内部错误）。
- 示例：

```bash
BODY='{"text":"payment-api 为什么超时？","conversation_id":"room-1","user":"alice"}'
TS=$(date +%s)
SIG="sha256=$(printf '%s.%s' "$TS" "$BODY" | openssl dgst -sha256 -hmac "$LOGAGENT_IM_BOT_SECRET" -r | cut -d' ' -f1)"
curl -X POST http://localhost:8000/v1/im/generic \
  -H "Content-Type: application/json" -H "X-Tenant-Id: default" \
  -H "X-Logagent-Timestamp: $TS" -H "X-Logagent-Signature: $SIG" \
  -d "$BODY"
```

**Loki 日志源**（`LOGAGENT_LOKI_BASE_URL` 设置后自动注册为 `loki`）：

- 内部 DSL → LogQL：`{service=~"a|b", level=~"error|warn"}` + 每个关键词 `|~ "(?i)..."`（只由 DSL 生成，不接受外部 LogQL）；`query_range` 查询后客户端执行 `apply_query` 完成字段过滤/排序/精确 limit；`log_aggregate` 在拉取结果后本地聚合。
- 约定标签默认 `service` / `level` / `host`，额外标签与 JSON 日志解析后的 `attrs` 进入事件属性；`trace_id` 标签优先；`id=loki:<ns>:<line sha1 前 8 位>`。
- 支持 `LOGAGENT_LOKI_TENANT_ID`、`LOGAGENT_LOKI_TOKEN`（Bearer，均不进 URL/错误）；`/ready` 作为健康检查；超时间窗抛错并受 `max_range_hours` 限制。

**ClickHouse 日志源**（`LOGAGENT_CLICKHOUSE_URL` 设置后自动注册为 `clickhouse`）：

- HTTP 接口 `POST {url}/?database=...&default_format=JSONEachRow&param_...`；表约定列：`id, ts DateTime64(3), service, level, message, trace_id, host, attrs String(JSON)`。
- 内部 DSL → 参数化只读 SQL：时间窗 `toDateTime64`、服务/级别 `IN`、关键词 `positionCaseInsensitive`、`FieldFilter`（EQ/NE/CONTAINS/PREFIX/IN/RANGE；`attrs.*` 走 `JSONExtractString`）；库/表/字段标识符正则白名单校验，禁止拼接原始 SQL；`log_aggregate` 使用 `GROUP BY` 计数。
- 凭据经 `X-ClickHouse-User`/`X-ClickHouse-Key` 头传递；`/ping` 返回 `Ok.` 作为健康检查；错误消息只含 HTTP 状态或异常类型。

### 语言扩展 / ES/OpenSearch / 知识检索（P7b）

**代码语言与堆栈解析**（P3a 的 4 语言扩展至 6 种）：

- 符号提取（tree-sitter）：在 Java / Python / Go / TypeScript / JavaScript 之外新增 **Rust**（`.rs`：`struct`/`trait`/`enum`/`impl` 方法/函数）与 **C#**（`.cs`：`namespace`/`class`/`interface`/`struct`/`record`/方法/构造函数）；未支持或解析失败仍走 fallback 切块。
- 堆栈解析：新增 **Rust**（编号 backtrace 帧 `N: crate::module::fn` + `at ./file.rs:line:col`，无回溯时回退 `panicked at file.rs:line:col`）与 **C#**（`at Namespace.Type.Method(args) in File.cs:line N`，`in` 段可缺省）；`resolve_stacktrace` 语言兼容映射已覆盖 `rust` / `csharp`。
- 解析结果仍是提示而非证据：必须命中部署 commit 的符号索引才成为代码证据，版本/行号错位标 `version_mismatch`。

**Elasticsearch / OpenSearch 日志源**（`LOGAGENT_ELASTICSEARCH_URL` 设置后自动注册为 `elasticsearch`）：

- 只读 `POST {url}/{index}/_search`：时间窗 `range`、服务/级别 `terms`、过滤条件翻译为 `term`/`wildcard(case_insensitive)`/`prefix`/`terms`/`range`、关键词为 `message` 字段大小写不敏感通配；响应解析 `_source`（字段名可配置）为统一 `LogEvent` 后再经 `apply_query` 精确过滤/排序/limit。
- `log_aggregate` 使用 `composite` aggregation（1~3 个 `group_by` 字段，size 100，按 count 倒序）。
- 认证支持 `ApiKey` 或 Basic（仅请求头，不进 URL/错误消息）；`/_cluster/health` 作为健康检查；索引/字段名白名单校验与时间窗上限保护。
- 字段映射提示：若 `service`/`level` 在 ES 中映射为 `text`，可配置为 `service.keyword` 等精确字段；错误消息只含 HTTP 状态或异常类型。

**向量化 Runbook 与 Case Memory（知识取证）**：

- Runbook 目录：`<LOGAGENT_RUNBOOK_DIR>/<tenant>/*.md`（租户名白名单、路径解析限制在根目录内）。Markdown 按 `#`/`##` 标题分节，超长节按 40 行/1200 字符二次切块并保留行号。
- 检索打分：配置了 `LOGAGENT_EMBEDDING_PROVIDER`（`hash` 或 `openai_compatible`）时用余弦相似度；未配置或调用失败回退词项重叠（ASCII token + 中文二元组）。
- Case Memory：P7b 检索本租户 `incidents.report` 非空的历史事故（可选按 `service` 过滤），用报告摘要与假设标题/机制打分；不新增表，复用现有事故数据（P7c 逐步以人工反馈写回 `knowledge_cases` 覆盖/抑制，见下节）。
- 只读知识工具（2 个）：
  - `runbook_search(query, service?, limit≤10)`：证据 `kind=knowledge`、`locator=runbook:<file>:<start_line>`；
  - `case_search(query, service?, limit≤10)`：证据 `kind=knowledge`、`locator=case:<incident_id>`；
  - 输出统一包裹 `<untrusted_knowledge_data>` 并脱敏，未配置知识服务或查询失败返回 `degraded=true` 与原因。
- 图编排：新增并行 `knowledge_analyst` 节点（与日志/代码分析员同时取证，使用 `knowledge_analyst.md` 提示词）；CLI、`run_chat` 与告警分析 worker 默认注入 `KnowledgeServices`。未配置知识服务（`GraphDeps.knowledge is None`）时节点直接跳过且不调用 LLM。

```bash
# 示例：按租户放置 runbook 并启用 hash 嵌入（开发/离线）
mkdir -p ./runbooks/default
# 编写 ./runbooks/default/payment-timeout.md（# 标题 / ## 章节）
export LOGAGENT_RUNBOOK_DIR=./runbooks
export LOGAGENT_EMBEDDING_PROVIDER=hash   # 或 openai_compatible + bge-m3 端点
```

### PHP/Ruby 语言 / Runbook 管理 API / 反馈写回 / 协作优化（P7c）

**代码语言与堆栈解析**（P3a/P7b 的 6 种扩展至 8 种）：

- 符号提取（tree-sitter）：新增 **PHP**（`.php`：`namespace`（含 `namespace X;` 与 `namespace X { ... }`）、`class`/`interface`/`trait`/`enum`/`method`/`function`）与 **Ruby**（`.rb`：`module`/`class`/`method`/`singleton_method`，顶层 `def` 识别为函数）；docblock / `#` 注释作为 `doc`；解析失败仍走 fallback 切块。
- 堆栈解析：新增 **PHP**（编号帧 `#N /path/file.php(line): Class->method(args)`，符号归一化为 `.` 分隔；无编号帧时回退 `Fatal error ... in file.php:line`）与 **Ruby**（`path.rb:line:in `method'`，支持 `from` 前缀与 `block ... in` 清理）；`resolve_stacktrace` 语言兼容映射已覆盖 `php` / `ruby`。

**Runbook 管理 API**（按 `X-Tenant-Id` 隔离，受 `LOGAGENT_API_TOKEN` 保护）：

- `GET /v1/knowledge/runbooks`：列出当前租户 runbook 元数据（`name`/`size_bytes`/`modified_at`）。
- `GET /v1/knowledge/runbooks/{name}`：读取 Markdown 内容；非法名称 400、不存在/跨租户 404。
- `PUT /v1/knowledge/runbooks/{name}`：`{"content": "..."}` 创建或覆盖，返回 `created`；文件名白名单 `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.md$`，空白内容 400，超过 `LOGAGENT_RUNBOOK_MAX_BYTES` 返回 413；同目录临时文件 + `os.replace` 原子写，拒绝符号链接目标；审计 `runbook.created`/`runbook.updated`。
- `DELETE /v1/knowledge/runbooks/{name}`：删除并审计 `runbook.deleted`。
- 写入直接落在 `<LOGAGENT_RUNBOOK_DIR>/<tenant>/`，知识工具按次读取文件，无需重建索引即可检索到新内容。

```bash
curl -X PUT http://localhost:8000/v1/knowledge/runbooks/payment-timeout.md \
  -H "Content-Type: application/json" -H "X-Tenant-Id: default" -H "X-Actor: alice" \
  -d '{"content": "# Payment Timeout\n\n## Diagnosis\nCheck bank gateway latency.\n"}'
```

**反馈闭环写回 Case Memory**：

- 新表 `knowledge_cases`（迁移 `0006_knowledge_cases`，唯一约束 `(tenant_id, incident_id)`，含 `summary`/`root_cause`/`resolution`/`feedback_rating`/`feedback_comment`/`actor`/`status`）。
- `POST /v1/incidents/{id}/feedback` 提交后在同一事务写回：`correct`/`partial` → 事故报告提取为 active 案例（摘要、前 3 条假设、前 5 条处置建议 + 脱敏后的反馈评语），响应与审计增加 `case_memory`（`stored`/`updated`）；`wrong` → 标记 `rejected` 并抑制该事故旧报告在 `case_search` 中的回退命中，返回 `rejected`。
- `case_search` 检索合并「人工确认 active 案例」与「未反馈的历史事故报告」，按分数统一排序；人工案例带 `rating` 并按 `feedback_comment` 参与检索，工具输出附 `rating=<rating>`；`rejected` 事故不再出现；租户/服务过滤与不可信包裹/脱敏规则不变。

**多 Agent 协作优化**（不改变提示词版本与评测基线）：

- **共享上下文**：三个分析员（log/code/knowledge）在前后轮都能拿到 `verification_hints`、`existing_evidence`（已合并证据的 id/kind/locator 摘要，最多 40 条）与 `previous_hypotheses`，补充取证时避免重复查询与偏离既有假设。
- **Critic 驱动按需重调度**：验证回边需要补充取证时，按证据缺口（缺失该类型证据）与 `verification_hints` 领域关键词选择分析员子集；未配置的 `code_analyst`/`knowledge_analyst` 不再被调度；无匹配时回退全部可用分析员。
- **重复工具调用去重**：同一分析员 ReAct 循环内完全相同的工具名 + 规范化参数只执行一次，后续重复调用复用上次工具输出，不重复消耗工具调用预算、不重复产出证据，`tool_result` 事件带 `cached=true`。
- **预算公平与配置缺口快速收敛**：单个分析员工具调用上限 `LOGAGENT_ANALYST_MAX_TOOL_CALLS`（默认 6）；服务目录已有条目但缺仓库/部署映射时 `code_analyst` 直接跳过，`code_analyst` 遇到 `no_catalog_deploys` / `no_service_repos` / `no_deploy_commit` 立即停止；`knowledge_analyst` 连续 2 次空检索停止；日志工具按服务目录 `log_sources` 强制限定可访问源（显式指定 `source` 也不能越界）。

### 统一管理端（系统配置）

控制台顶部「系统配置」页签提供开发/运维可直接使用的管理端，后端 API 前缀 `/v1/admin`（受 `LOGAGENT_API_TOKEN` 保护，按 `X-Tenant-Id` 隔离）：

- **日志源**：管理租户级日志源配置（`file` / `loki` / `clickhouse` / `elasticsearch`），支持列表、创建/编辑、启用/停用、删除与测试连接。凭据（token / password / api_key）只写入不回显，编辑留空保持原值；配置落 `log_source_configs` 表（迁移 `0007_log_source_configs`），API 与 Worker 在下一次查询/分析时按租户实时加载，**保存即生效，无需重启**。
- **服务与仓库**：可视化编辑服务目录（服务名、团队、负责人、日志源路由、仓库映射、各环境部署 commit）。保存时原子写入 `<LOGAGENT_CATALOG_DIR>/<tenant>/<service>.yaml` 并同步到 `services` / `repos` 表；删除会软停用服务；同步失败会恢复原 YAML。仓库映射自动 upsert 到 `repos`。
- **代码索引**：查看租户仓库和最近 10 条索引记录（状态/错误/符号/切块/向量计数），输入部署 commit 触发索引（复用 `/v1/repos/{id}/index`）；进行中自动轮询刷新，也可手动刷新。
- **安全**：管理端 API 受 `LOGAGENT_API_TOKEN` 保护；管理端输入的 token / password / api_key 存于 `log_source_configs.config`（数据库），接口与错误消息仅返回 `*_configured` 标记；生产环境请限制数据库访问并务必配置 API Token。

**本地开发应用日志接入示例**

1. 让本地应用把日志写到本机文件（JSONL 字段 `ts/timestamp`、`service`、`level`、`message`，或纯文本行；支持 ISO8601、nginx access/error 日志时间戳与 `ERROR/INFO` 等级关键词，无时间戳的续行（如 Java 堆栈）归属到上一条带时间戳事件并合并为单条消息，全文件无时间戳时回落文件 mtime；纯文本可依赖默认服务名）。
2. 控制台「系统配置 → 日志源 → 新建日志源」：类型 `file`，路径填该文件绝对/相对路径（API/Worker 进程可读），默认服务名如 `local-dev`；保存后可点「测试连接」确认文件存在。
3. 「服务与仓库 → 新建服务」：服务名 `local-dev`，日志源路由勾选刚创建的日志源；如需代码分析，添加仓库映射（本地 git 可用 `file:///...` 或 `generic` + URL；`path_prefix` 为仓库内相对路径，不要以 `/` 开头），并填写 `deploys.prod.commit`（7~40 位 commit）；保存并同步。
4. 「代码索引」找到仓库，输入部署 commit 点「开始索引」，等待状态变为 `ready`。
5. 在「对话排查」勾选服务 `local-dev`（可多选；或发告警 Webhook 使用该服务），即可并行日志 + 代码 + 知识取证。

### HTTP API

| 端点 | 方法 | 说明 |
|---|---|---|
| `/healthz` | GET | 存活探针 |
| `/readyz` | GET | 就绪探针（检查数据库） |
| `/metrics` | GET | Prometheus 指标 |
| `/v1/sources` | GET | 列出已注册日志源、能力声明与健康状态（含租户管理端配置） |
| `/v1/chat` | POST | 提交对话排查（`service` 或 `services` 数组多选），返回 `run_id`（202） |
| `/v1/chat/{run_id}` | GET | 查询运行状态、最终答案、引用证据详情与 token 统计 |
| `/v1/chat/{run_id}/events` | GET | SSE 取证进度流（支持断线重连回放） |
| `/v1/alerts/{provider}` | POST | 接收入站告警（HMAC、幂等、去重/风暴抑制） |
| `/v1/incidents` | GET | 查询事故列表（状态/服务/时间窗） |
| `/v1/incidents/{id}` | GET | 事故详情、报告与证据 |
| `/v1/incidents/{id}/ack` | POST | 确认事故 |
| `/v1/incidents/{id}/close` | POST | 关闭事故 |
| `/v1/incidents/{id}/reopen` | POST | 重开已关闭事故 |
| `/v1/incidents/{id}/analyze` | POST | 触发/重跑告警根因分析（202，入队 `analyze_incident`）；分析中默认 409，`?force=true` 丢弃待确认草稿强制重跑 |
| `/v1/incidents/{id}/review` | POST | 提交人工确认 `approved/rejected`，恢复被中断的分析 |
| `/v1/incidents/{id}/feedback` | POST/GET | 提交/查询报告人工反馈（`correct/partial/wrong` + 原因，写回 case memory） |
| `/v1/knowledge/runbooks` | GET | 列出当前租户 runbook 元数据 |
| `/v1/knowledge/runbooks/{name}` | GET/PUT/DELETE | 读取/写入（创建或更新）/删除 runbook（`.md` 白名单、大小上限、审计） |
| `/v1/admin/sources` | GET/POST | 管理端列出/创建租户日志源配置（凭据不回显） |
| `/v1/admin/sources/{id}` | PUT/DELETE | 管理端更新/删除日志源配置（留空密钥保持原值） |
| `/v1/admin/sources/test` | POST | 管理端测试日志源配置连接 |
| `/v1/admin/services` | GET | 管理端列出服务目录条目 |
| `/v1/admin/services/{name}` | PUT/DELETE | 管理端保存（写 YAML 并同步）/删除（软停用）服务 |
| `/v1/admin/repos` | GET | 管理端列出仓库与最近索引记录 |
| `/v1/im/{provider}` | POST | IM 机器人入站（`generic`/`slack`，HMAC 验签，202 入队对话排查） |
| `/console/` | GET | Web 控制台（静态页面，同源调用上述 API） |
| `/v1/audit` | GET | 查询审计（动作/资源/时间/租户） |
| `/v1/catalog/services` | GET | 列出服务目录（可选 include_inactive） |
| `/v1/catalog/sync` | POST | 从 YAML 目录同步服务目录 |
| `/v1/catalog/services/{name}/deploys/{env}` | PUT | 更新部署 commit |
| `/v1/repos` | GET/POST | 列出/注册仓库 |
| `/v1/repos/{id}/index` | POST | 触发代码索引 |
| `/v1/repos/{id}/index/{commit}` | GET | 查询索引状态 |

租户通过 `X-Tenant-Id` 请求头传递，未提供时使用 `LOGAGENT_DEFAULT_TENANT`（默认 `default`）。

## 项目结构

```
log-agent/
├── src/logagent/
│   ├── api/               FastAPI 应用、路由、依赖、SSE
│   ├── graph/             LangGraph 编排：State/预算/节点/检查点
│   ├── llm/               LLM 抽象：OpenAI 兼容 + Anthropic 双协议路由、脱敏
│   ├── tools/             Agent 只读工具（日志/代码/知识取证）
│   ├── repos/             Git 连接器、堆栈解析、索引器（tree-sitter/切块/embedding/rerank/混合检索）
│   ├── catalog/           服务目录加载、同步与部署 commit 解析
│   ├── incidents/         告警归一化/指纹/去重/风暴/生命周期/入库/分析持久化
│   ├── eval/              评测语料/golden 数据/确定性 EvalRouter/门禁/负载回放
│   ├── ops/               运维工具：备份恢复、发布后校验
│   ├── im/                IM 机器人：消息归一化与结论回复投递
│   ├── knowledge/         知识检索：runbook 管理/切块/向量检索、case memory 写回与 KnowledgeServices
│   ├── web/static/        Web 控制台静态资源（index.html/app.js/styles.css）
│   ├── notifications/     通知渠道、投递重试与死信
│   ├── security/          Webhook HMAC 签名
│   ├── worker/            Arq Worker 入口 + Redis Stream 事件桥 + 通知重试
│   ├── prompts/           版本化提示词（vYYYYMMDD/）
│   ├── models/            统一日志/告警/证据/报告模型
│   ├── sources/           LogSource 协议与适配器（fake/file/loki/clickhouse/elasticsearch）
│   ├── storage/           SQLAlchemy 模型与数据库访问
│   ├── observability/     structlog、Prometheus、OpenTelemetry、审计
│   ├── utils/             时间解析等通用工具
│   ├── config.py          配置（pydantic-settings）
│   └── cli.py             命令行入口
├── tests/
│   ├── unit/              单元测试
│   ├── contract/          日志源/仓库连接器契约测试
│   ├── graph/             图测试（mock LLM：路由/预算/引用/检查点恢复/故障注入）
│   ├── security/          红队测试（包裹逃逸/提示词护栏/工具白名单）
│   └── eval/              离线评测门禁测试
├── scripts/               冒烟（smoke_p1..p3b）、eval_gate.py、load_test.py、backup/restore、verify_deploy
├── deploy/k8s/            Kustomize base（API/Worker/Job/数据组件/备份）与 staging/prod/canary overlays
├── docs/runbooks/         值班/发布回滚/备份恢复/容量与 SLO 手册
├── Dockerfile             P6 多阶段生产镜像（非 root、含 git 与 pg16 客户端）
├── .github/workflows/     CI 门禁（lint/mypy/pytest/eval/load）
├── migrations/            Alembic 迁移
├── plan.md                架构与实施规划
├── pyproject.toml
└── docker-compose.yml
```

## 开发指南

### 测试与检查

```bash
uv run pytest                 # 全部测试
uv run pytest tests/contract  # 只跑日志源契约测试
uv run ruff check .           # 静态检查
uv run mypy src               # 类型检查
```

提交前请确保以上三项全部通过。

### 数据库迁移

```bash
# 修改 storage/models.py 后生成迁移
uv run alembic revision --autogenerate -m "描述"

# 检查生成的迁移文件后再应用
uv run alembic upgrade head
```

生产环境禁止手工改表，所有结构变更必须走 Alembic。

### 接入新的日志源

1. 在 `src/logagent/sources/` 下实现 `LogSource` 协议，声明 `capabilities()`。
2. 将内部 `LogQuery` 翻译为该后端的原生查询，禁止接受原始查询透传。
3. 注册到 `SourceRegistry`，并在 `tests/contract/` 中复用契约测试。
4. 确保只读凭据，并遵守时间窗、limit、超时限制。

## 故障排查

| 现象 | 处理 |
|---|---|
| `docker compose` 报无法连接 Docker API | 启动 Docker Desktop，等待守护进程就绪后重试 |
| 镜像拉取超时/限流 | 配置可用的 registry mirror；或从可用源拉取后重命名，例如 `docker pull docker.1ms.run/library/postgres:16` 后 `docker tag docker.1ms.run/library/postgres:16 postgres:16` |
| 5432 / 6379 端口被占用 | 停止本机已有 Postgres/Redis，或修改 `docker-compose.yml` 端口映射与 `LOGAGENT_DATABASE_URL` |
| `alembic upgrade` 连接失败 | 确认容器健康（`docker compose ps`），并核对 `LOGAGENT_DATABASE_URL` |
| `/readyz` 返回 503 | 数据库不可用，检查 Postgres 容器与连接串 |
| 重置本地数据（**会删除数据**） | `docker compose down -v` 后重新执行迁移 |

## 设计约定

- 不以日志文本猜根因：结论必须引用证据，证据必须可回溯。
- 代码分析以部署 commit 为准，版本不明时不得给出高置信度代码结论。
- 日志、代码注释、Webhook 注解均为不可信输入，禁止其改变 Agent 指令与工具权限。
- 不执行仓库代码、不提供任意 shell、不做自动修复与自动回滚。
- 提示词与代码同版本管理，变更需通过评测回归。
