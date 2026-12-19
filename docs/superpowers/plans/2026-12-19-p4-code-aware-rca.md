# P4 代码感知根因分析 Implementation Plan

**Goal:** 把代码工具接入 LangGraph：并行日志/代码取证 → 证据合并 → 假设生成 → Critic 验证（可补充取证）→ 人工确认中断 → 确定性报告（引用校验/置信度封顶）；告警事故自动分析并与 API/Worker 打通。

**Spec:** `docs/superpowers/specs/2026-12-19-p4-code-aware-rca-design.md`（冲突以 spec 为准）。

## Global Constraints

- 新 `.py` 文件头 `@File/@Time(2026-12-19)/@Author(Xiong Jie)/@Desc`；提示词放 `prompts/v20261219/`，`PROMPT_VERSION="v20261219"`。
- `uv run ruff check .`、`uv run mypy src`、`uv run pytest` 全绿；不新增运行时依赖/迁移。
- 一律 `redact()` 输出；不可信文本只在数据块内；跨租户 404。
- 提交中文说明、只署本人、无协作者尾注；分支开发。

---

### Task 1: 模型、配置、状态、序列化、依赖与提示词

**Files:**
- Modify: `src/logagent/config.py`、`src/logagent/models/incident.py`、`src/logagent/models/agent.py`、`src/logagent/graph/state.py`、`src/logagent/graph/checkpointer.py`、`src/logagent/graph/deps.py`、`src/logagent/tools/base.py`、`src/logagent/prompts/__init__.py`
- Create: `src/logagent/prompts/v20261219/{plan,log_analyst,code_analyst,synthesize,hypotheses,critic}.md`
- Test: `tests/unit/test_p4_models.py`

**Steps:**
- [x] config: `critic_max_rounds=1`、`human_review_severity: Literal["never","critical","high","warning"]="critical"`。
- [x] incident: `CritiqueVerdict(supported/weak/refuted)`、`Critique`、`IncidentReport.review_decision/review_comment`。
- [x] agent: `ReportDraft(summary,hypotheses,impact,suggested_actions,confidence,missing_evidence)`、`CriticOutput(critiques,needs_more_evidence,focus)`。
- [x] state: 见 spec §5.1（`pending_evidence` reducer、普通 `evidence`、新增 alert 字段）。
- [x] checkpointer 注册 `ReportDraft/Critique/CritiqueVerdict`；deps 增 `code: CodeServices | None = None` 与 `code_tool_registry()`（`tool_registry()` 保持仅日志工具）。
- [x] `ToolContext` 增 `evidence_prefix: str = "ev"`；`new_evidence_id()` 按前缀生成。
- [x] 新提示词版本 `v20261219` 六个文件；`PROMPT_VERSION="v20261219"`。
- [x] 测试：模型字段/校验、前缀 ID、deps 两套工具集、序列化往返（ReportDraft/Critique）、prompt 可加载。
- [x] 验证：定向 pytest + ruff + mypy。

### Task 2: 分析员（log/code 并行）与证据合并

**Files:**
- Create: `src/logagent/graph/nodes/analyst.py`、`src/logagent/graph/nodes/code_analyst.py`、`src/logagent/graph/nodes/merge.py`
- Modify: `src/logagent/graph/nodes/log_analyst.py`
- Test: `tests/graph/test_p4_collection.py`

**Steps:**
- [x] `run_react_analyst` 公共循环（步数/预算/工具执行/事件/错误/`pending_evidence`；代码工具 degraded 设置 `budget.flag("code_degraded")`，`version_mismatch` 额外标记；`code_not_configured` 退出）。
- [x] `make_log_analyst_node` 复用公共循环（上下文保持 P1 并加 alert/verification_hints）。
- [x] `make_code_analyst_node`：`deps.code is None` 直接跳过（无 LLM）；否则 `code_tool_registry()` + `ToolContext(..., code=deps.code, evidence_prefix="code")`。
- [x] `make_merge_evidence_node`：kind 优先级稳定排序 + `(kind, locator)` 去重 + 上限 80 + 重编号 `ev-0001…`，返回 `evidence` 与 `budget`。
- [x] 测试：并行取证（log + code 同时产出）、无代码跳过、merge 去重/重编号/上限、degraded 标记。
- [x] 验证：定向 pytest + ruff + mypy。

### Task 3: 假设生成、Critic、人工中断与最终报告

**Files:**
- Create: `src/logagent/graph/nodes/hypotheses.py`、`src/logagent/graph/nodes/verify.py`、`src/logagent/graph/nodes/human_review.py`
- Modify: `src/logagent/graph/nodes/finalize.py`、`src/logagent/graph/build.py`、`src/logagent/graph/nodes/__init__.py`
- Test: `tests/graph/test_p4_rca_graph.py`

**Steps:**
- [x] `generate_hypotheses`：LLM JSON→`ReportDraft`，悬空引用重试/过滤降级，flag/错误记录。
- [x] `verify_hypotheses`：LLM JSON→`CriticOutput`，verdict 调整置信度/verification，rounds/hints/needs_more，失败降级。
- [x] `human_review`：`review_required` 按 `human_review_severity`；`interrupt(payload)` + 恢复归一化。
- [x] `build_incident_report(state, model=...)` 纯函数（引用校验、置信度封顶、review、needs_human、missing_evidence、prompt_version/model、redact）；finalize 支持 alert/chat 双模式并 emit `report`/`answer`。
- [x] `build.py` 新拓扑（并行扇出、merge 分支、verify 回边 ≤ `critic_max_rounds`、human_review → finalize）。
- [x] 测试：现有 `tests/graph/test_chat_graph.py` 全绿；新测试覆盖悬空引用、Critic 调整/回边、人类中断+resume、三种封顶、LLM 失败降级、合成事故端到端（真实 SQLite 代码索引/工具 + 路由式假 router）。
- [x] 验证：`tests/graph` + ruff + mypy。

### Task 4: 告警分析闭环（持久化、Worker、API、聊天接线）

**Files:**
- Create: `src/logagent/incidents/analysis.py`、`src/logagent/worker/analysis.py`
- Modify: `src/logagent/worker/main.py`、`src/logagent/api/routes/alerts.py`、`src/logagent/api/routes/incidents.py`、`src/logagent/cli.py`、`src/logagent/config.py`
- Test: `tests/unit/test_incident_analysis.py`、`tests/unit/test_api_incidents_analysis.py`

**Steps:**
- [x] `incidents/analysis.py`：`alert_from_incident`、`build_alert_state`、`save_incident_report`（重建证据行、写 report、状态推进/草稿、审计）。
- [x] `worker/analysis.py`：`analyze_incident` / `resume_incident_review`（图执行、interrupt 草稿保存、恢复、异常/关闭处理、router 关闭）；`WorkerSettings.functions` 注册。
- [x] 告警路由：LLM 已配置时对 created 事故入队 `analyze_incident`（失败仅 warning）。
- [x] 事故 API：`POST /{id}/analyze`、`POST /{id}/review`（租户隔离、状态/报告校验、入队、审计、409）。
- [x] 聊天接线：`run_chat` 与 CLI `chat` 的 `GraphDeps` 注入 `build_code_services(settings)`。
- [x] 测试：持久化/状态机/跨租户、草稿保存、API 端点（analyze/review 成功与 409）、告警自动入队条件。
- [x] 验证：定向 pytest + ruff + mypy。

### Task 5: 文档与最终验收

**Files:**
- Modify: `README.md`
- Test: 全量

**Steps:**
- [x] README：当前阶段/P4 完成；配置 `CRITIC_MAX_ROUNDS`、`HUMAN_REVIEW_SEVERITY`；P4 流程说明、告警分析 API（analyze/review）、ReportDraft/Critique 摘要、提示词版本、降级/置信度规则；路线图更新 P5 下一步。
- [x] 全量 `uv run pytest`、`uv run ruff check .`、`uv run mypy src`；如 Docker 可用跑冒烟回归。
- [x] 提交并合并回 `main`。
