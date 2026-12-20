# 备份与恢复手册

> 关联：[值班手册](oncall.md)、[发布回滚](release.md)

## 1. 目标（RPO / RTO）

| 项目 | 目标 | 说明 |
|---|---|---|
| Postgres 逻辑备份 | 每日 02:15 UTC，保留 7 份（可配 `--keep`） | K8s CronJob `logagent-postgres-backup`；PVC `logagent-backups` |
| RPO（数据丢失窗口） | ≤ 24h（逻辑备份基线）；托管 Postgres 开启 PITR 后可降至 ≤ 5min | 生产推荐托管实例或 WAL 归档 |
| RTO（恢复时间） | ≤ 2h（单实例 20Gi 以内） | 含校验、恢复、迁移版本核对、API/Worker 验证 |
| MinIO 对象 | 开启版本化（初始化 Job / `configure_minio_versioning.sh`） | 防止误删/覆盖证据与报告附件 |
| 备份完整性 | 每次备份生成 `.sha256`；恢复前强制校验 | 损坏/空备份拒绝恢复 |

## 2. 备份

### 2.1 K8s CronJob（默认）

- 资源：`deploy/k8s/base/backup.yaml`（CronJob `logagent-postgres-backup`、PVC `logagent-backups`）。
- 命令：`python scripts/backup_postgres.py --backup-dir /backups --keep 7`。
- 连接串来自 Secret `LOGAGENT_DATABASE_URL`；密码通过 `PGPASSWORD` 环境变量传入，不出现在命令行参数。
- 产物：`/backups/logagent-<UTC>.dump` 与 `logagent-<UTC>.dump.sha256`，自动轮转旧备份。

### 2.2 手工备份

```bash
export LOGAGENT_DATABASE_URL='postgresql+psycopg://user:pass@host:5432/logagent'
uv run python scripts/backup_postgres.py --backup-dir ./backups --keep 7
```

输出 JSON 含 `path`、`sha256`、`size_bytes`、`pruned`。

### 2.3 MinIO 版本化与备份

```bash
# 需要 mc 客户端
MINIO_ENDPOINT=http://minio:9000 MINIO_ACCESS_KEY=... MINIO_SECRET_KEY=... \
  bash scripts/configure_minio_versioning.sh
```

K8s 初始化 Job `logagent-minio-init` 执行同样操作（`mc version enable local/logagent`）。对象存储建议额外开启跨区域复制或定期 `mc mirror` 到离线存储。

## 3. 恢复

> 恢复会覆盖目标库当前数据（`pg_restore --clean --if-exists`）。先确认目标库、通知相关方、停止写入。

### 3.1 预检（只校验不恢复）

```bash
uv run python scripts/restore_postgres.py --file ./backups/logagent-<ts>.dump --verify-only
```

### 3.2 执行恢复

```bash
# 1) 停止写入：缩容 API/Worker 或切维护流量
kubectl -n logagent scale deploy/logagent-api --replicas=0
kubectl -n logagent scale deploy/logagent-worker --replicas=0

# 2) 如现库仍可用，先做一次安全备份
uv run python scripts/backup_postgres.py --backup-dir ./backups --keep 10

# 3) 恢复（使用目标库 DSN）
export LOGAGENT_DATABASE_URL='postgresql+psycopg://user:pass@host:5432/logagent'
uv run python scripts/restore_postgres.py --file ./backups/logagent-<ts>.dump

# 4) 核对迁移版本与数据量（示例）
#    psql "$PG_DSN" -c "select version_num from alembic_version;"
#    psql "$PG_DSN" -c "select count(*) from incidents;"

# 5) 按[发布手册](release.md)执行迁移 Job（如版本落后），再恢复 API/Worker 副本
kubectl -n logagent scale deploy/logagent-api --replicas=3
kubectl -n logagent scale deploy/logagent-worker --replicas=2

# 6) 验证
uv run python scripts/verify_deploy.py --base-url https://logagent.example.com
```

恢复脚本行为：先校验文件存在/非空/sha256（若存在 `.sha256`），再执行 `pg_restore --clean --if-exists --no-owner --no-privileges --single-transaction`；失败返回非零并在 stderr 输出脱敏错误。

## 4. 恢复演练（建议每月/每次迁移前）

1. 起临时 Postgres（pgvector 镜像）：
   ```bash
   docker run --rm -d --name logagent-restore-drill \
     -e POSTGRES_USER=logagent -e POSTGRES_PASSWORD=drill -e POSTGRES_DB=logagent \
     -p 127.0.0.1:55433:5432 pgvector/pgvector:pg16
   ```
2. 对临时库执行迁移 + 写入/回放数据后备份：
   ```bash
   export LOGAGENT_DATABASE_URL='postgresql+psycopg://logagent:drill@127.0.0.1:55433/logagent'
   uv run alembic upgrade head
   uv run python scripts/backup_postgres.py --backup-dir /tmp/logagent-drill --keep 3
   ```
3. 人为破坏（如删除部分记录）后按第 3 节恢复；核对关键表计数与 `verify_deploy.py`。
4. 记录：备份大小、耗时、校验结果、恢复耗时、实际 RPO/RTO、异常。
5. 清理临时容器与备份目录。

> 本仓库单元测试通过注入假 runner 验证备份命令、环境变量、轮转与校验逻辑；如环境具备 `pg_dump/pg_restore`，按上述步骤完成真实演练。

## 5. 备份失败处理

- CronJob 失败告警 → 立即检查 Postgres 存储/连接、PVC 容量、Secret；手工补备并记录。
- 备份校验失败（`.sha256` 不匹配/空文件）→ 视为无有效备份，禁止用于恢复；保留损坏文件排查。
- 保留策略：默认 7 份（约 7 天）；审计/评测数据长期保留策略按合规要求另行归档。
