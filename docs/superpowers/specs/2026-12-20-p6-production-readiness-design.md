# P6 生产上线准备（Production Readiness）设计文档

> 日期：2026-12-20
> 状态：已确认，随实施主线推进；实施计划见 `docs/superpowers/plans/2026-12-20-p6-production-readiness.md`
> 上游基线：`plan.md` §9 部署与运维、§11 P6、§8.1 可观测性、§3.5/SLO；P0~P5 已完成（297 tests 全绿，CI/评测门禁/负载基线就绪）

## 1. 意图与背景

P5 已建立评测与安全门槛；P6 要把系统变成可部署、可备份、可灰度、可回滚、可值守的生产服务：

- API/Worker/迁移 Job 同镜像（多阶段、非 root、含 git 与 pg 客户端）；
- K8s 清单（Kustomize base + staging/prod/canary overlays），含探针、优雅退出、资源限额、PDB、NetworkPolicy 基础；
- Postgres 备份/恢复工具与 MinIO 版本化配置，具备可演练的 RPO/RTO；
- 发布/回滚/灰度流程、值班手册、容量规划与 SLO；
- 生产配置（JSON 日志、优雅关闭时间、Worker 并发与任务完成等待）。

## 2. 目标 / 非目标 / 反目标

**目标**

1. 新增配置：`api_graceful_shutdown_seconds=30`、`worker_max_jobs=10`、`worker_job_completion_wait_seconds=30`、`log_json=False`。
2. `serve` 传入 uvicorn `timeout_graceful_shutdown`；`configure_logging(level, json_output=...)` 支持 JSON 渲染；`create_app` 按配置启用。
3. Arq WorkerSettings：`max_jobs`、`job_completion_wait`、`on_startup`/`on_shutdown` 日志钩子（表征优雅启停）。
4. `Dockerfile`（多阶段 builder/runtime，`python:3.11-slim` + uv sync --frozen --no-dev，非 root uid 10001，安装 git/ca-certificates/postgresql-client，暴露 8000，默认 uvicorn CMD）+ `.dockerignore`。
5. `deploy/k8s/`：
   - base：namespace、ServiceAccount、ConfigMap、Secret 示例（全部 `REPLACE_*`）、API Deployment/Service、Worker Deployment、迁移 Job、PDB、Ingress、Postgres(pgvector)/Redis(requirepass)/MinIO StatefulSet+Service、备份 CronJob/PVC、MinIO 版本化初始化 Job。
   - overlays：`staging`、`prod`、`canary`（canary overlay 复用 prod 并附加 `logagent-api-canary` Deployment/Service，权重切换由网关/Ingress 控制）。
   - 所有 Deployment 具备 startup/readiness/liveness 探针、resources requests/limits、securityContext（runAsNonRoot、readOnlyRootFilesystem + `/tmp` emptyDir）、滚动策略 `maxUnavailable: 0`、终止宽限期。
6. 备份恢复：
   - `src/logagent/ops/backup.py`：DSN 解析（密码经 `PGPASSWORD` 环境变量传递，不进 argv；错误消息脱敏）、`backup_database`（pg_dump custom + `.sha256` 边车 + 保留轮转）、`verify_backup_file`、`restore_database`（pg_restore --clean --if-exists；`--verify-only` 支持）。
   - `scripts/backup_postgres.py`、`scripts/restore_postgres.py`；`scripts/configure_minio_versioning.sh`（mc 幂等开启版本化）。
7. 发布校验：`src/logagent/ops/deploy_check.py` + `scripts/verify_deploy.py` 检查 `/healthz`、`/readyz`、`/metrics` 与可选版本一致性。
8. 文档：`docs/runbooks/{oncall,release,backup-restore,capacity}.md`（值班排障、发布/灰度/回滚、备份恢复演练与 RPO/RTO、容量与 SLO）；README P6 章节与路线图。
9. 测试：配置/Worker/日志/备份/发布校验/清单结构与 Dockerfile 断言；Kustomize overlay 与探针/资源/非 root/密钥占位校验。
10. 演练：备份/恢复在临时 Postgres 容器中至少验证脚本链路（若本机 Docker 可用）；`scripts/verify_deploy.py` 通过 respx 测试；Dockerfile 若网络允许则构建验证，否则明确记录未构建原因。

**非目标（本阶段不做）**

- Helm chart / ArgoCD Application / 全托管云 Terraform（Kustomize + 文档交付；后续可转 Helm）。
- 多可用区高可用 Postgres/Redis 集群部署（清单为单实例基线；生产可用外部托管实例，通过 Secret 中的连接串指向）。
- PITR 自动编排（依赖托管备份/WAL 归档；本文档给出 RPO/RTO 与演练步骤，脚本提供逻辑备份）。
- 自动修复、自动回滚数据库迁移、多区域容灾。
- 真实集群 `kubectl apply`（本环境无 K8s 集群；以 YAML/Kustomize 结构测试 + 本地 Docker 演练验证）。

**反目标（做成这样算失败）**

- Secret 明文写入清单/默认配置/镜像层；数据库密码出现在进程参数或错误消息。
- API 就绪/存活探针缺失或路径错误；滚动期间全部 Pod 同时不可用（`maxUnavailable > 0` 且无 PDB）。
- 容器以 root 运行或可写根文件系统；镜像包含 `.git/.env/.venv`。
- 备份脚本不校验产物/不轮转；恢复不做校验直接覆盖；失败退出码为 0。
- 发布文档缺少回滚与迁移兼容策略；容量文档无量化依据。

## 3. 约束

- 新 `.py` 文件头 `@File/@Time(2026-12-20)/@Author(Xiong Jie)/@Desc`；新 shell 脚本带 `#!/usr/bin/env bash` 与 `set -euo pipefail`。
- 无新增运行时依赖（备份/校验用标准库 + 既有 httpx/PyYAML/uv）。
- 测试离线；Docker 可选验证不进入 pytest 必过依赖。
- 提交中文说明、只署本人、无协作者尾注；功能分支开发。

## 4. 关键决策

| 决策点 | 选定 | 备选与放弃理由 |
|---|---|---|
| 镜像构建 | 多阶段 `python:3.11-slim`；builder `pip install uv==0.12.0` 后 `uv sync --frozen --no-dev`；runtime 仅复制 `/app` | 引入 ghcr uv 镜像：多一个外部镜像依赖；单阶段：携带构建工具与缓存 |
| 运行用户 | `useradd -r -u 10001 logagent`，runtime `USER 10001` | root：违反最小权限；动态 UID：file 权限不确定 |
| K8s 交付 | Kustomize base + staging/prod/canary overlays | Helm：模板/打包复杂度高，本阶段清单可控 |
| 数据库/中间件 | 清单含单实例 StatefulSet 基线（pgvector PG16/Redis requirepass/MinIO），生产可改用外部托管（改 Secret 连接串即可） | 只给外部实例：本地/单机部署缺参考；打包 HA 集群：超出 P6 范围 |
| 灰度 | `api-canary` 独立 Deployment/Service（1 副本），网关按权重/Header 引流；通过后更新 prod overlay 镜像 tag；回滚 `kubectl rollout undo` / 切回旧 tag | Deployment 滚动更新当灰度：无法按比例控制；Service Mesh：引入额外基础设施 |
| 密钥管理 | Secret 示例仅含 `REPLACE_*` 占位，由部署环境/SealedSecrets/Vault 注入 | 清单放默认密码：泄漏风险；要求内置 Vault：超出依赖范围 |
| 备份实现 | Python `ops/backup.py` 调 `pg_dump/pg_restore`；DSN 解析为 PG* 环境变量，argv 不含密码；`.sha256` 校验；按时间轮转 `keep` | shell 拼接 DSN：泄漏风险与跨平台差；仅依赖托管快照：本地/自托管缺能力 |
| 恢复安全 | 先 `verify_backup_file`（存在、非空、sha256 匹配），再 `pg_restore --clean --if-exists`；失败非零退出 | 直接恢复：半损坏备份覆盖现网 |
| MinIO 版本化 | 初始化 Job 使用 `minio/mc` 执行 `mc version enable`；脚本 `configure_minio_versioning.sh` 同逻辑 | 仅文档手工：易漏；改 MinIO 配置：复杂 |
| SLO | 可用性 99.9%、告警入库 p95 ≤ 500ms、分析任务完成率 ≥ 99%、评估门禁必须通过、RPO ≤ 24h、RTO ≤ 2h | 无量化：无法验收 |
| 容器构建验证 | 尝试 `docker build`；若镜像源不可用则记录并保留清单/结构测试 | 因网络阻断阻塞整个 P6：无法交付 |

## 5. 组件设计

### 5.1 配置与运行时

- `config.py` 新增：`api_graceful_shutdown_seconds: int = 30`、`worker_max_jobs: int = 10`、`worker_job_completion_wait_seconds: int = 30`、`log_json: bool = False`。
- `observability/logging.py`：`configure_logging(level="INFO", *, json_output=False)`；`json_output` 时使用 `structlog.processors.JSONRenderer(ensure_ascii=False)`，否则 `ConsoleRenderer()`；`create_app` 传 `settings.log_json`。
- `cli.py serve`：`uvicorn.run(..., timeout_graceful_shutdown=settings.api_graceful_shutdown_seconds)`。
- `worker/main.py`：
  - `_on_startup(ctx)` 记录 `worker.startup`（pid、max_jobs）；`_on_shutdown(ctx)` 记录 `worker.shutdown_complete`。
  - `WorkerSettings.max_jobs = get_settings().worker_max_jobs`、`job_completion_wait = get_settings().worker_job_completion_wait_seconds`、`on_startup = _on_startup`、`on_shutdown = _on_shutdown`。

### 5.2 Docker

`Dockerfile`：
```dockerfile
FROM python:3.11-slim AS builder
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app
RUN pip install --no-cache-dir uv==0.12.0
COPY pyproject.toml uv.lock README.md alembic.ini ./
COPY src ./src
COPY migrations ./migrations
RUN uv sync --frozen --no-dev

FROM python:3.11-slim AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/app/.venv/bin:$PATH" PYTHONPATH="/app/src"
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git postgresql-client \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin logagent
WORKDIR /app
COPY --from=builder /app /app
COPY scripts ./scripts
RUN mkdir -p /data/repos /data/catalog /backups && chown -R 10001:10001 /data /backups /app
USER 10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 CMD curl -fsS http://127.0.0.1:8000/healthz || exit 1
CMD ["uvicorn", "logagent.api.app:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "30"]
```
- `.dockerignore`：排除 `.git`、`.venv`、`.env*`、`data`、`tests`、`docs`、缓存目录、`deploy` 等。
- 镜像复用：Worker 在 K8s 覆盖 command 为 `arq logagent.worker.main.WorkerSettings`；迁移 Job 覆盖为 `alembic upgrade head`；备份 CronJob 运行 `python scripts/backup_postgres.py`。

### 5.3 K8s 清单（`deploy/k8s/`）

- `base/kustomization.yaml`：namespace `logagent`，resources `namespace.yaml config.yaml data.yaml app.yaml backup.yaml`；`images: [{name: logagent, newName: registry.example.com/logagent, newTag: REPLACE_WITH_COMMIT_SHA}]`。
- `base/namespace.yaml`：Namespace `logagent`（labels app.kubernetes.io/part-of）。
- `base/config.yaml`：
  - ServiceAccount `logagent`；
  - ConfigMap `logagent-config`：`LOGAGENT_ENVIRONMENT=prod`、`LOGAGENT_LOG_LEVEL=INFO`、`LOGAGENT_LOG_JSON=true`、`LOGAGENT_API_HOST=0.0.0.0`、`LOGAGENT_API_PORT=8000`、`LOGAGENT_API_GRACEFUL_SHUTDOWN_SECONDS=30`、`LOGAGENT_CHECKPOINTER=postgres`、`LOGAGENT_FAKE_SOURCE_ENABLED=false`、`LOGAGENT_NOTIFICATION_CHANNELS=["log"]`、`LOGAGENT_REPO_CACHE_DIR=/data/repos`、`LOGAGENT_CATALOG_DIR=/data/catalog`、`LOGAGENT_WORKER_MAX_JOBS=10`、`LOGAGENT_WORKER_JOB_COMPLETION_WAIT_SECONDS=30`、`LOGAGENT_HUMAN_REVIEW_SEVERITY=critical`、`LOGAGENT_CRITIC_MAX_ROUNDS=1`；
  - Secret `logagent-secrets`（example）：所有值 `REPLACE_ME`/`REPLACE_WITH_*`，键含 `LOGAGENT_DATABASE_URL`、`LOGAGENT_REDIS_URL`、`LOGAGENT_API_TOKEN`、`LOGAGENT_LLM_API_KEY`、`LOGAGENT_LLM_MODEL`、`LOGAGENT_LLM_BASE_URL`、`LOGAGENT_WEBHOOK_SECRET`、`LOGAGENT_NOTIFY_WEBHOOK_SECRET`、`LOGAGENT_EMBEDDING_API_KEY`、`LOGAGENT_RERANK_API_KEY`、`POSTGRES_USER`、`POSTGRES_PASSWORD`、`POSTGRES_DB`、`REDIS_PASSWORD`、`MINIO_ROOT_USER`、`MINIO_ROOT_PASSWORD`。
- `base/data.yaml`：
  - StatefulSet `logagent-postgres`（`pgvector/pgvector:pg16`，1 副本，env secretKeyRef，volumeClaimTemplates 20Gi，pg_isready 探针，resources 250m/512Mi ~ 1/2Gi）；
  - StatefulSet `logagent-redis`（`redis:7-alpine`，requirepass 来自 Secret；`redis-cli -a $REDIS_PASSWORD ping` 探针；PVC 5Gi）；
  - StatefulSet `logagent-minio`（`minio/minio:latest`，server /data --console-address :9001；PVC 20Gi；httpGet `/minio/health/live`）；
  - 三个 Service（5432 / 6379 / 9000+9001）。
- `base/app.yaml`：
  - API Deployment `logagent-api`（replicas 2、RollingUpdate maxSurge 1/maxUnavailable 0、terminationGracePeriodSeconds 60、preStop sleep 5、探针 `/healthz`（startup/liveness）与 `/readyz`（readiness）、envFrom config+secret、resources requests 250m/512Mi limits 1/1Gi、securityContext runAsNonRoot/uid 10001/readOnlyRootFilesystem/allowPrivilegeEscalation false/drop ALL、`/tmp` 与 `/data` emptyDir 挂载、volumeMounts）；
  - Service `logagent-api`（80 → http 8000）；
  - Worker Deployment `logagent-worker`（replicas 2、command `arq logagent.worker.main.WorkerSettings`、terminationGracePeriodSeconds 120、exec 探针检查 `/proc/1/cmdline` 含 arq、resources 500m/1Gi ~ 2/2Gi、securityContext 同上）；
  - Job `logagent-migrate`（command `alembic upgrade head`、restartPolicy Never、backoffLimit 2、ttlSecondsAfterFinished 86400、annotations 标明部署前执行）；
  - PDB `logagent-api`/`logagent-worker`（minAvailable 1）；
  - Ingress `logagent`（host `logagent.example.com`，TLS secret `logagent-tls`）。
- `base/backup.yaml`：
  - PVC `logagent-backups` 20Gi；
  - CronJob `logagent-postgres-backup`（`15 2 * * *`，concurrencyPolicy Forbid，command `python scripts/backup_postgres.py --backup-dir /backups --keep 7`，envFrom + `/backups` 挂载）；
  - Job `logagent-minio-init`（`minio/mc:latest`，command 开启 bucket 版本化 `mc version enable local/logagent`，envFrom secret）。
- `overlays/staging/kustomization.yaml`：resources ../../base，newTag `REPLACE_WITH_STAGING_SHA`，replicas api=1/worker=1，patch ConfigMap `LOGAGENT_ENVIRONMENT=staging`。
- `overlays/prod/kustomization.yaml`：resources ../../base，newTag `REPLACE_WITH_PROD_SHA`，replicas api=3/worker=2，patch ConfigMap `LOGAGENT_ENVIRONMENT=prod`。
- `overlays/canary/kustomization.yaml`：resources `../prod`、`canary.yaml`；images 覆盖 `logagent-canary` 新 tag `REPLACE_WITH_CANARY_SHA`。
  - `canary.yaml`：Deployment `logagent-api-canary`（1 副本，labels `app: logagent-api-canary`，镜像 `logagent-canary:REPLACE_WITH_CANARY_SHA`，同探针/资源/securityContext/envFrom）+ Service `logagent-api-canary`（80 → http）；流量比例由网关/Ingress/Service Mesh 配置，文档说明。
- 所有清单通过 tests 以 PyYAML 校验（合法 YAML、必需字段、探针、资源、非 root、占位密钥、PDB、备份 CronJob、overlays 引用）。

### 5.4 备份与恢复（`src/logagent/ops/backup.py`）

```python
class BackupError(RuntimeError): ...
class BackupResult(BaseModel):  # path, checksum, size_bytes, pruned: list[str], database
class RestoreResult(BaseModel): # path, verified: bool, restored: bool, database
def parse_pg_dsn(dsn: str) -> dict[str, str]  # PGHOST/PGPORT/PGUSER/PGPASSWORD/PGDATABASE/PGSSLMODE（密码不进 argv）
def build_pg_env(dsn: str, base_env: Mapping[str,str] | None = None) -> dict[str,str]
def backup_database(*, dsn, backup_dir, keep=7, now=None, runner=None) -> BackupResult
def verify_backup_file(path) -> str   # 返回 sha256；缺失/空/边车不匹配抛 BackupError
def restore_database(*, dsn, dump_path, verify_only=False, runner=None) -> RestoreResult
```
- DSN：支持 `postgresql://` / `postgresql+psycopg://`；URL 解码用户名/密码；query `sslmode` 映射；构造环境变量，去除原 `PGPASSWORD` 后覆盖。
- `backup_database`：文件名 `logagent-<UTC YYYYmmddTHHMMSSZ>.dump`；命令 `pg_dump --format=custom --no-owner --no-privileges --file <path>`（连接走 PG* 环境变量）；非零/文件缺失/空文件抛 `BackupError`（stderr 中密码替换为 `***`）；写 `<path>.sha256`（`<hex>  <basename>`）；按文件名时间倒序保留 `max(1, keep)` 个 `.dump` 并删除对应 `.sha256`，返回 `pruned` 列表。
- `verify_backup_file`：文件存在且大小 > 0；`.sha256` 存在则校验内容（前缀匹配），不匹配抛 `BackupError`。
- `restore_database`：先 verify；`verify_only=True` 只返回 `RestoreResult(restored=False)`；否则 `pg_restore --clean --if-exists --no-owner --no-privileges --single-transaction <path>`（连接走 PG* 环境变量），失败抛脱敏 `BackupError`。
- `scripts/backup_postgres.py` / `scripts/restore_postgres.py`：argparse，默认 DSN 取 `LOGAGENT_DATABASE_URL`；输出 JSON；失败打印错误到 stderr 并 `sys.exit(1)`；restore 支持 `--verify-only`。
- `scripts/configure_minio_versioning.sh`：`mc alias set` + `mc mb --ignore-existing` + `mc version enable`，环境变量可覆盖，`set -euo pipefail`。

### 5.5 发布后校验（`src/logagent/ops/deploy_check.py`）

```python
class CheckItem(BaseModel): name, ok, detail
class DeployCheckReport(BaseModel): base_url, passed, checks: list[CheckItem]
def run_deploy_check(base_url, *, expect_version=None, timeout=5.0, client=None) -> DeployCheckReport
```
- GET `/healthz` 期望 200 且 JSON `status=="ok"`；GET `/readyz` 期望 200 且 `status=="ready"`；GET `/metrics` 期望 200 且文本包含 `logagent_http_requests_total`；可选期望版本时 GET `/` JSON `version == expect_version`。
- `scripts/verify_deploy.py` 参数 `--base-url`（默认 `http://localhost:8000`）、`--expect-version`、`--output`；通过 exit 0，失败 exit 1。

### 5.6 运维手册（`docs/runbooks/`）

- `oncall.md`：告警路由与值班角色、黄金信号（API 5xx/latency、队列积压、分析失败率、索引新鲜度、LLM 错误率、备份失败）、常见故障处置（DB/Redis/LLM/日志源/磁盘/镜像拉取）、升级路径、事故后复盘。
- `release.md`：构建镜像（git sha tag）、CI 门禁、迁移 Job、staging 校验、canary 流程与观察指标、晋级/回滚（`kubectl rollout undo`、旧 tag 回滚、`verify_deploy.py`）、数据库迁移兼容/回滚策略。
- `backup-restore.md`：备份策略（每日 02:15、保留 7 份、MinIO 版本化）、RPO/RTO、恢复步骤、演练 checklist（含临时 Postgres 容器演练命令）、备份失败告警。
- `capacity.md`：容量模型（1000 告警/天、50~300 仓库、索引量估算）、组件资源 requests/limits 基线、扩缩容信号与步骤、SLO/SLI 表（可用性、入库 P95、分析完成率、RTO/RPO、评测门禁）。

## 6. 验收标准

1. `uv run pytest` 全绿（新增 config/worker/backup/deploy_check/manifest/Dockerfile 测试）；`ruff check .`、`mypy src` 通过；既有 297 测试不回归。
2. `Dockerfile` 多阶段、非 root uid 10001、无 `.env/.git/.venv`；`.dockerignore` 完备；如本机 Docker 网络可用则 `docker build` 成功，否则在完成报告说明原因。
3. K8s 清单全部 YAML 合法；API/Worker 探针与资源、安全上下文、滚动策略、PDB、迁移 Job、备份 CronJob、MinIO 版本化 Job、base/3 overlays 与 canary 资源通过结构测试。
4. 备份/恢复：DSN 密码不进 argv/env 之外输出；备份产物含 sha256，轮转保留数正确；损坏/缺失备份拒绝恢复；`verify_only` 不执行 pg_restore；错误消息脱敏；脚本 `--help` 与参数校验可用。
5. `run_deploy_check` 通过 respx 测试覆盖成功、503 readyz、版本不匹配；脚本退出码正确。
6. 配置/Worker/日志：新增默认值、`WorkerSettings` 新属性与钩子、`timeout_graceful_shutdown` 传参（测试 CLI 可 monkeypatch uvicorn.run 断言）、`configure_logging(json_output=True)` 不报错。
7. 运维手册 4 份齐全且覆盖发布/灰度/回滚/备份恢复/容量/SLO；README 更新 P6 章节、配置表、路线图（P6 ✅，P7 持续迭代）。
8. 提交并合并回 `main`。

## 7. 留给实施者的决定

- K8s 清单合并文件粒度与资源名称细节（保持本文档命名约定）。
- 备份脚本具体 argparse 帮助文案与 JSON 字段输出（保持模型字段）。
- 演练是否使用临时 Docker 容器（如可用）与记录方式。
- 容量文档数字的保守假设（与清单 resources 对齐）。
