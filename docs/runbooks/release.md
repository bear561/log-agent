# 发布、灰度与回滚手册

> 关联：[值班手册](oncall.md)、[备份恢复](backup-restore.md)

## 1. 发布前门禁

```bash
uv sync --frozen
uv run ruff check .
uv run mypy src
uv run pytest -q
uv run python scripts/eval_gate.py
uv run python scripts/load_test.py --alerts 1000 --groups 50
```

- CI（`.github/workflows/ci.yml`）必须全绿；任何评测门禁失败阻断发布。
- 镜像 tag 使用 **git commit sha**（例如 `registry.example.com/logagent:3de19fc`），禁止生产使用 `latest`。
- 提示词随代码版本发布（`PROMPT_VERSION` 记录到报告 `prompt_version` 字段），不做运行时热改。

## 2. 构建与推送镜像

```bash
docker build -t registry.example.com/logagent:${GIT_SHA} .
docker push registry.example.com/logagent:${GIT_SHA}
```

## 3. 数据库迁移

- 迁移以独立 Job `logagent-migrate` 的镜像运行：`alembic upgrade head`。
- 发布顺序：**先迁移（向后兼容）→ 再滚动应用**；迁移必须是 expand/contract 兼容（新增列/表先上线，删除/重命名延后一个版本）。
- 执行：更新 overlay 镜像 tag 后 `kubectl apply -k deploy/k8s/overlays/<env>`（Job 已带 Argo hook 注解；手工执行前先删除旧 Job）。

```bash
kubectl -n logagent delete job logagent-migrate --ignore-not-found
kubectl apply -k deploy/k8s/overlays/staging
kubectl -n logagent wait --for=condition=complete job/logagent-migrate --timeout=300s
kubectl -n logagent logs job/logagent-migrate
```

## 4. Staging 验证

```bash
uv run python scripts/verify_deploy.py --base-url https://staging.logagent.example.com --expect-version <version>
```

- 检查 `/healthz`、`/readyz`、`/metrics` 与版本一致；做一条告警/对话冒烟；确认 Worker 消费任务。

## 5. 生产滚动发布

1. 修改 `deploy/k8s/overlays/prod/kustomization.yaml` 的 `newTag` 为 `REPLACE_WITH_PROD_SHA` 对应 commit。
2. `kubectl apply -k deploy/k8s/overlays/prod`。
3. 观测滚动：`kubectl -n logagent rollout status deploy/logagent-api`、`deploy/logagent-worker`。
4. 校验：`scripts/verify_deploy.py --base-url https://logagent.example.com --expect-version <version>`。
5. 观察 15~30 分钟：HTTP 5xx/P95、`analysis_runs` 失败率、`llm_requests` 限流率、队列积压、`code_index` 新鲜度、`feedback_total`。

Deployment 已配置 `maxUnavailable: 0`、`maxSurge: 1`、就绪/存活/启动探针、`preStop sleep 5`、API 宽限 60s、Worker 宽限 120s（配合 Arq `job_completion_wait` 完成在途任务）。

## 6. 灰度（Canary）

- `overlays/canary` 基于 prod 并额外部署 `logagent-api-canary`（1 副本）与 Service `logagent-api-canary`；镜像使用 `REPLACE_WITH_CANARY_SHA`（即待发布 tag）。
- 应用：`kubectl apply -k deploy/k8s/overlays/canary`。
- 通过网关/Ingress 权重或内部 Header（如 `X-Canary: 1`）将 1%~5% 流量导入 canary Service；Worker 不参与灰度（或将 canary 仅用于 API 只读/对话接口）。
- 观察指标：5xx、延迟、LLM 失败率、引用/反馈质量；持续 ≥ 30 分钟无异常：
  1. 将 canary tag 晋级为 prod overlay `newTag`，执行第 5 节滚动发布；
  2. 删除 canary：`kubectl -n logagent delete -k deploy/k8s/overlays/canary`（或仅删 canary 资源）并恢复网关权重。
- 任何异常立即将网关权重切回 0 并删除 canary。

## 7. 回滚

### 7.1 应用回滚（首选）

```bash
kubectl -n logagent rollout undo deploy/logagent-api
kubectl -n logagent rollout undo deploy/logagent-worker
kubectl -n logagent rollout status deploy/logagent-api
uv run python scripts/verify_deploy.py --base-url https://logagent.example.com
```

或把 overlay `newTag` 改回上一版本 commit 后 `kubectl apply -k deploy/k8s/overlays/prod`。

### 7.2 数据库迁移回滚策略

- 不自动执行 `alembic downgrade`；生产优先向前修复（forward fix）。
- 仅当确认无兼容数据且停机窗口允许时：
  1. 停止 API/Worker 写入（缩容到 0 或切流量）；
  2. 先按[备份恢复手册](backup-restore.md)备份当前库；
  3. `alembic downgrade -1`（镜像内执行）；
  4. 回滚应用到上一版本并验证。
- 出现数据损坏时按备份恢复流程执行，记录 RPO/RTO 实际值。

## 8. 发布检查清单

- [ ] CI + eval gate + load test 通过
- [ ] 镜像 tag = commit sha，已在 registry 可拉取
- [ ] 迁移 Job 成功，且兼容上一版本应用（可回滚）
- [ ] staging `verify_deploy.py` 通过
- [ ] prod 滚动完成，PDB 未阻断，全部 Pod Ready
- [ ] canary（如使用）观察期无回归
- [ ] 记录发布版本、时间、负责人到值班日志
