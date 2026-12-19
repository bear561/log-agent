# P5 评测与加固 Implementation Plan

**Goal:** 交付可复现的离线评测集与 CI 门禁、反馈闭环与在线指标、提示注入/故障注入加固测试、千级告警负载基线。

**Spec:** `docs/superpowers/specs/2026-12-19-p5-eval-hardening-design.md`（冲突以 spec 为准）。

## Global Constraints

- 新 `.py` 文件头 `@File/@Time(2026-12-19)/@Author(Xiong Jie)/@Desc`；无新增运行时依赖。
- `uv run ruff check .`、`uv run mypy src`、`uv run pytest` 全绿；评测/负载不触网。
- 输出与审计统一 `redact()`；跨租户 404；评测使用临时目录不污染仓库。
- 提交中文、只署本人、无协作者尾注；功能分支开发。

---

### Task 1: 评测语料、数据集与评测框架

**Files:**
- Create: `src/logagent/eval/__init__.py`、`corpus.py`、`models.py`、`router.py`、`runner.py`、`load.py`、`datasets/golden_v1.json`
- Modify: `scripts/p3_fixtures.py`（改为从 `logagent.eval.corpus` 再导出）
- Test: `tests/eval/test_eval_gate.py`、`tests/unit/test_load_eval.py`

**Steps:**
- [x] 迁移/复制 P3 语料到 `eval/corpus.py`（`CorpusRepo`、`CORPUS_QUERIES`、`build_corpus`），`scripts/p3_fixtures.py` 薄封装保持 smoke 兼容。
- [x] `datasets/golden_v1.json`：24 条检索 + 6 条事故回放（Java/Python/Go/Node + 共享库 Java/Python，含 stacktrace/log_message/expected_path_suffix）+ 5 个故障用例（llm_unavailable、hypotheses_unavailable、critic_unavailable、log_source_timeout、code_unavailable）。
- [x] `models.py`：`EvalThresholds`（recall 0.7、citation 1.0、groundedness 0.9、root_cause 0.75、fault_tolerance 1.0、max_injection_violations 0）、`GateResult`、`RetrievalCaseResult`、`IncidentCaseResult`、`FaultCaseResult`、`InjectionCheckResult`、`EvalMetrics`、`EvalReport`（`passed` 属性与 `failed_gates`）。
- [x] `router.py`：确定性 `EvalRouter`（按 prompt 分类处理 plan/log/code/hypotheses/critic；工具调用 resolve_stacktrace 优先、log_search；动态引用证据目录中的证据并写机制 `[ev-xxxx]`）。
- [x] `runner.py`：`run_evaluation(dataset_path=None, thresholds=None)`：临时目录建语料、SQLite create_all、目录 sync、索引；跑 recall、6 事故回放、5 故障注入、3 注入检查；汇总 metrics/gates/details。
- [x] `load.py`：`LoadReport`、`run_alert_load(alerts=1000, groups=50, ...)` SQLite 内存回放 `AlertIngestService`，P50/P95、去重率、事故/通知数、门禁。
- [x] 测试：`tests/eval/test_eval_gate.py` 调用 `run_evaluation()` 断言全部门禁通过、阈值提高时 `passed=False`、用例数量（24/6/5）；`tests/unit/test_load_eval.py` 小规模 load（alerts=100, groups=10）断言去重率与事故数。
- [x] 验证：定向 pytest + ruff + mypy。

### Task 2: 不可信数据加固、Critic 封顶与 LLM/在线指标

**Files:**
- Create: `src/logagent/llm/untrusted.py`
- Modify: `src/logagent/tools/log_tools.py`、`src/logagent/tools/code_tools.py`、`src/logagent/graph/nodes/common.py`、`src/logagent/graph/nodes/finalize.py`、`src/logagent/observability/metrics.py`、`src/logagent/llm/router.py`、`src/logagent/api/routes/incidents.py`、`src/logagent/api/routes/alerts.py`
- Test: `tests/security/test_redteam.py`、`tests/graph/test_p5_faults.py`

**Steps:**
- [x] `untrusted.py`：`escape_untrusted_tags`、`wrap_untrusted`；接入 log/code 工具与 `render_evidence_catalog`。
- [x] `finalize.py`：`critic_degraded` → 置信度封顶 medium + `critic_verification` 缺失项。
- [x] `metrics.py`：`FEEDBACK_RATINGS`、`INCIDENT_RESOLUTIONS`、`INCIDENT_REOPENS`、`INCIDENT_REANALYSIS`、`LLM_REQUESTS`、`LLM_TOKENS` 并加入 `__all__`。
- [x] `router.py`（LLM）：成功/失败记录 `LLM_REQUESTS` 与 `LLM_TOKENS`。
- [x] `incidents.py` 状态转换/分析触发与 `alerts.py` 自动分析记录在线指标；`INCIDENT_REANALYSIS` 在 `/analyze` 和告警自动入队计入（成功入队后）。
- [x] 红队测试：转义保留普通 `<T>`/`<`；日志/代码真实工具 wrapper 开闭标签各 1 次且含转义；证据目录转义；6 个提示词含注入防护；未知工具拒绝。
- [x] 故障注入测试：LLM 全不可用/限流、Hypotheses 失败、Critic 失败、日志源超时、代码未配置/无目录，均产出降级报告且无悬空引用；断言 critic 封顶。
- [x] 验证：`tests/security` + `tests/graph/test_p5_faults.py` + 既有 P4 图测试 + ruff + mypy。

### Task 3: 反馈闭环（迁移 0005 + 模型 + API）

**Files:**
- Modify: `src/logagent/storage/models.py`、`src/logagent/api/routes/incidents.py`、`src/logagent/observability/metrics.py`
- Create: `migrations/versions/0005_incident_feedback.py`
- Test: `tests/unit/test_api_incident_feedback.py`

**Steps:**
- [x] `IncidentFeedback` 模型 + `0005_incident_feedback` 迁移（`down_revision="0004_code_embeddings"`）+ 索引。
- [x] `POST /v1/incidents/{id}/feedback`：404 跨租户；无报告 409；rating 枚举校验（422）；comment `redact`/截断；落库；审计（脱敏）；`FEEDBACK_RATINGS`；201 返回。
- [x] `GET /v1/incidents/{id}/feedback`：租户内 404；列表新→旧。
- [x] 测试：提交/查询/多租户隔离/无报告 409/非法 rating 422/审计与响应脱敏/指标递增；迁移离线 SQL 检查。
- [x] 验证：定向 pytest + ruff + mypy + alembic SQL。

### Task 4: CLI/脚本/CI、负载脚本与文档

**Files:**
- Create: `scripts/eval_gate.py`、`scripts/load_test.py`、`.github/workflows/ci.yml`
- Modify: `src/logagent/cli.py`、`README.md`
- Test: `tests/eval/test_eval_gate.py`（脚本子进程 exit 0/1）、全量

**Steps:**
- [x] CLI `logagent eval [--json]`；`scripts/eval_gate.py` 带阈值参数与 `--output`；`scripts/load_test.py` 参数化。
- [x] `.github/workflows/ci.yml`：ruff → mypy → pytest → eval_gate → load_test。
- [x] 测试：脚本子进程玩法（正/负门禁）；CLI eval 输出断言（可选 monkeypatch）。
- [x] README：当前阶段/路线图 P5 完成、P6 下一步；配置/指标、评测门禁（指标定义/阈值/运行方式/30 条 golden）、反馈 API 与表、加固措施（转义/critic 封顶）、故障注入/负载结果、CI 说明；API 表新增 feedback 端点。
- [x] 全量 `uv run pytest`、`ruff check .`、`mypy src`；运行 `scripts/eval_gate.py` 与 `scripts/load_test.py` 记录结果。
- [x] 提交并合并回 `main`。
