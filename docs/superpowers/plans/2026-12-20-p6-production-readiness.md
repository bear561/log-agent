# P6 生产上线准备 Implementation Plan

**Goal:** 交付可构建镜像、K8s/Kustomize 生产清单、备份恢复工具、发布校验脚本、发布/回滚/灰度流程与值班/容量/SLO 文档。

**Spec:** `docs/superpowers/specs/2026-12-20-p6-production-readiness-design.md`（冲突以 spec 为准）。

## Global Constraints

- 新 `.py` 文件头 `@File/@Time(2026-12-20)/@Author(Xiong Jie)/@Desc`；shell 用 `#!/usr/bin/env bash` + `set -euo pipefail`。
- 无新增运行时依赖；测试离线；`ruff check .`、`mypy src`、`pytest` 全绿。
- 密钥不进清单明文/进程 argv/错误消息；跨租户行为不回归。
- 提交中文、只署本人、无协作者尾注；功能分支开发。

---

### Task 1: 运行时配置、优雅退出、JSON 日志与发布校验

**Files:**
- Modify: `src/logagent/config.py`、`src/logagent/observability/logging.py`、`src/logagent/api/app.py`、`src/logagent/cli.py`、`src/logagent/worker/main.py`
- Create: `src/logagent/ops/__init__.py`、`src/logagent/ops/deploy_check.py`、`scripts/verify_deploy.py`
- Test: `tests/unit/test_p6_runtime.py`

**Steps:**
- [x] config 新增 4 个字段（见 spec §5.1）。
- [x] logging `json_output` 分支；app 传 `log_json`；cli serve 传 `timeout_graceful_shutdown`。
- [x] worker `_on_startup`/`_on_shutdown` + `max_jobs`/`job_completion_wait` 属性。
- [x] `ops/deploy_check.py` + `scripts/verify_deploy.py`（httpx，4 项检查，可选版本）。
- [x] 测试：默认值、worker 属性与钩子可调用、cli serve monkeypatch uvicorn.run 断言参数、logging JSON 无异常、respx 覆盖 deploy_check 成功/readyz 503/版本不匹配、脚本 exit code。
- [x] 验证：定向 pytest + ruff + mypy。

### Task 2: 备份恢复与 MinIO 版本化

**Files:**
- Create: `src/logagent/ops/backup.py`、`scripts/backup_postgres.py`、`scripts/restore_postgres.py`、`scripts/configure_minio_versioning.sh`
- Test: `tests/unit/test_ops_backup.py`

**Steps:**
- [x] `backup.py`：`BackupError`、`BackupResult`/`RestoreResult`、`parse_pg_dsn`/`build_pg_env`（支持 `postgresql+psycopg://`、URL 解码、sslmode）、`backup_database`、`verify_backup_file`、`restore_database`（verify_only）。
- [x] 命令统一经 runner（默认 subprocess.run，测试注入 fake）：pg_dump/pg_restore 通过 PG* 环境变量，argv 不含密码；stderr 脱敏；sha256 边车与保留轮转；失败抛 `BackupError`。
- [x] CLI 脚本与 `configure_minio_versioning.sh`（bash -n 通过）。
- [x] 测试：DSN 解析（含密码编码/sslmode）、backup 成功/轮转/失败、verify 缺失/空/篡改、restore 成功/verify_only/命令失败脱敏、runner 断言 env 与 argv 无密码；脚本 `--help` 子进程。
- [x] 验证：定向 pytest + ruff + mypy + `bash -n`；如 Docker 可用，用临时 postgres 容器做一次真实 dump/restore 演练并记录。

### Task 3: Dockerfile 与 K8s/Kustomize 清单

**Files:**
- Create: `Dockerfile`、`.dockerignore`、`deploy/k8s/base/{kustomization,namespace,config,data,app,backup}.yaml`、`deploy/k8s/overlays/{staging,prod,canary}/kustomization.yaml`、`deploy/k8s/overlays/canary/canary.yaml`
- Test: `tests/unit/test_deploy_manifests.py`

**Steps:**
- [x] Dockerfile 多阶段 + 非 root + git/postgresql-client + 健康检查 + CMD uvicorn；`.dockerignore` 排除敏感/缓存/测试。
- [x] base 清单：namespace、ServiceAccount/ConfigMap/Secret 占位、Postgres(pgvector)/Redis(requirepass)/MinIO StatefulSet+Service、API/Worker Deployment+Service（探针/资源/安全上下文/滚动策略/PDB）、迁移 Job、Ingress、备份 PVC/CronJob、MinIO 版本化 Job。
- [x] overlays：staging/prod 镜像 tag+副本+环境补丁；canary 复用 prod + `api-canary` Deployment/Service。
- [x] 测试：全部 YAML 合法且含必需字段；API/Worker 探针与资源、非 root/只读根、maxUnavailable=0、终止宽限期；迁移 Job/备份 CronJob/MinIO Job 命令；Secret 全 `REPLACE_`；StatefulSet PVC 与镜像（pgvector）；overlays 引用/镜像/副本；Dockerfile 断言。
- [x] 验证：定向 pytest + ruff；如 Docker 可用尝试 `docker build -t logagent:p6-local .`（失败记录原因）。

### Task 4: 运维手册、README 与最终验收

**Files:**
- Create: `docs/runbooks/{oncall,release,backup-restore,capacity}.md`
- Modify: `README.md`
- Test: 全量

**Steps:**
- [x] 四份手册（见 spec §5.6）；README 当前阶段/配置表/路由无关/P6 章节/路线图（P6 ✅，P7 持续迭代）。
- [x] 全量 `uv run pytest`、`ruff check .`、`mypy src`；运行 `scripts/verify_deploy.py --help`、备份脚本 `--help`。
- [x] 提交并合并回 `main`。
