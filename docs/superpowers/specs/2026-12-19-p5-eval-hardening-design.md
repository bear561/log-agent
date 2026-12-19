# P5 评测与加固（Evaluation & Hardening）设计文档

> 日期：2026-12-19
> 状态：已确认，随实施主线推进；实施计划见 `docs/superpowers/plans/2026-12-19-p5-eval-hardening.md`
> 上游基线：`plan.md` §8.2 评测体系、§11 P5、§12 安全/故障注入/负载；P0~P4 已完成（277 tests 全绿，Postgres 冒烟通过）

## 1. 意图与背景

P4 交付了完整的代码感知 RCA 闭环，但没有可重复的"回归数据 + 门禁"、没有工程师反馈入口、
没有系统性的提示注入红队测试与故障注入测试，也没有负载基线。

P5 补齐上线门槛（plan.md："P0~P4 是可用版本，P5~P6 是上线门槛"）：

1. **离线评测集与门禁**：30 条 golden 用例（24 条代码检索 query + 6 条合成事故回放），加 5 个故障注入用例与 3 个注入安全检查；指标不达阈值时 `eval_gate` 非零退出，CI 阻断合并。
2. **反馈闭环**：工程师对报告打标（`correct/partial/wrong` + 原因）落库 + 审计 + 指标；可查询，跨租户隔离。
3. **在线指标**：人工评分、事故重开、二次分析、关闭耗时（resolution）与 LLM 调用/Token 计数。
4. **安全加固**：不可信数据包裹转义（防 `</untrusted_*>` 逃逸）、提示词护栏检查、工具权限白名单与租户隔离回归测试。
5. **故障注入**：LLM 不可用/限流、日志源超时、代码未配置/未索引、Critic 失败等场景下仍产出带降级标记的合法报告；`critic_degraded` 纳入置信度封顶。
6. **负载基线**：千级告警/天回放脚本，验证去重率、事故数与 P95 入库延迟。

## 2. 目标 / 非目标 / 反目标

**目标**

1. `src/logagent/eval/`：语料构建（复用 P3 三仓库四语言语料）、golden 数据集、确定性 `EvalRouter`、`run_evaluation` 与指标/门禁。
2. 评测指标：`retrieval_recall_at_10`、`citation_validity_rate`、`groundedness_rate`、`root_cause_hit_rate`、`fault_tolerance_rate`、`injection_violations`。
3. 门禁默认阈值：recall@10 ≥ 0.70、citation = 1.00、groundedness ≥ 0.90、root_cause ≥ 0.75、fault_tolerance = 1.00、injection_violations = 0；`EvalReport.passed` 计算全部通过。
4. `logagent eval` CLI 与 `scripts/eval_gate.py`（非零退出）；`.github/workflows/ci.yml` 在 lint/type/test 后执行门禁。
5. 反馈：迁移 `0005_incident_feedback`、`IncidentFeedback` 表、`POST/GET /v1/incidents/{id}/feedback`、审计 `incident.feedback_submitted`、Prometheus `FEEDBACK_RATINGS`。
6. 在线指标：`INCIDENT_RESOLUTIONS`、`INCIDENT_REOPENS`、`INCIDENT_REANALYSIS`、`LLM_REQUESTS`、`LLM_TOKENS`。
7. 加固：`llm/untrusted.py` 统一转义并接入日志/代码工具与证据目录；`critic_degraded` → 置信度 ≤ medium 且 `missing_evidence` 增加 `critic_verification`。
8. 测试：`tests/eval/` 门禁测试、`tests/security/` 红队测试、`tests/graph/` 故障注入测试、反馈 API 测试、负载模块单测。
9. 负载：`logagent.eval.load.run_alert_load` + `scripts/load_test.py`（默认 1000 告警 / 50 指纹，输出 P50/P95、去重率、事故数与通过状态）。

**非目标（本阶段不做）**

- 真实 LLM/ES 的在线 CI 调用：CI 评测使用确定性 `EvalRouter`（oracle 行为）+ SQLite 语料，不触网；真实模型对比留作本地可选。
- Langfuse/OTel 后端部署与 Grafana 面板（已有 OTel/Prometheus 接线；P6 部署）。
- 反馈自动写回评测集 JSON（反馈落库并通过 API 导出，后续再人工/脚本纳入 golden）。
- 自动修复/回滚、更多日志源适配器、Web/IM。
- 负载测试不模拟外部 Redis/Postgres 网络延迟（本阶段测入库/去重服务吞吐；P6 K8s 上压测）。

**反目标（做成这样算失败）**

- 门禁结果无法复现/依赖网络或本机时间。
- 注入载荷能闭合 `<untrusted_*>` 包裹并出现在包裹外。
- 反馈接口可跨租户读写，或评论未脱敏即落审计/返回。
- LLM/日志源/代码索引故障导致图异常退出而非降级报告。
- `critic_degraded` 时仍输出 `high` 置信度。
- 评测脚本失真：悬空引用/无证据假设被计入 groundedness。

## 3. 约束

- 新 `.py` 文件头 `@File/@Time(2026-12-19)/@Author(Xiong Jie)/@Desc`；不改既有 `@Time`。
- 无新增运行时依赖（评测/负载仅用标准库 + 既有 SQLAlchemy/pytest；CI 用既有 uv）。
- 所有队列/DB 操作沿用租户过滤、`redact()`、UTC 时间。
- 评测运行在临时目录构建 git 仓库 + SQLite 内存库，完成后清理；不得写生产库默认路径。
- 提交中文说明、只署本人、无协作者尾注。

## 4. 关键决策

| 决策点 | 选定 | 备选与放弃理由 |
|---|---|---|
| 语料复用 | 将 P3 smoke 语料构建抽到 `logagent.eval.corpus`，`scripts/p3_fixtures.py` 变薄再导出 | 复制两份：检索基线漂移；eval 依赖 scripts：安装包无法运行 |
| 评测 LLM | 确定性 `EvalRouter`（依据上下文/证据目录生成计划、工具调用、假设与 Critic，不触网） | 真实模型：CI 不稳定/有成本；纯脚本固定回复：prompt/检索变更无感知（由引用/groundedness/root_cause 指标约束） |
| 指标定义 | `citation_validity`：每条假设至少 1 个有效 references 且全在证据集，无悬空；`groundedness`：每条假设机制非空、引用证据摘录非空且机制提到至少一个所引证据 ID；`root_cause_hit`：至少一条假设引用了 locator 含 `expected_path_suffix` 的证据；故障用例：报告存在、无悬空、`confidence != high` 且 `missing_evidence` 非空 | 仅看字段非空：可被空壳报告骗过；逐条 LLM 评判：离线不可复现 |
| golden 数据集 | `src/logagent/eval/datasets/golden_v1.json`：24 条检索 + 6 条事故回放（4 语言/3 仓库）+ 5 个故障用例；总 30 条 golden 排查/检索基准 | 放外部数据库：CI 不可用；只放测试代码：无法被产品 CLI 消费 |
| 故障用例 | LLM 全不可用、Hypotheses 不可用、Critic 不可用、日志源超时、代码服务未配置 | 不覆盖日志/代码/模型三类故障：验收缺项 |
| 反馈存储 | 新表 `incident_feedback`（每条反馈一行，保留历史）+ `rating` 三值 + `comment` 脱敏截断 + `actor` | 写 incident JSON：无法查询/统计/多反馈；覆盖旧反馈：丢审计 |
| 反馈前置条件 | 仅当 `incident.report` 存在时可提交，否则 409；列表查询 404（跨租户/不存在） | 允许无报告打标：语义模糊 |
| 在线指标 | Counter `FEEDBACK_RATINGS{rating}`、`INCIDENT_REOPENS`、`INCIDENT_REANALYSIS{trigger}`、Histogram `INCIDENT_RESOLUTIONS`、Counter `LLM_REQUESTS{tier,outcome}` / `LLM_TOKENS{tier,direction}` | 仅审计表：无法直接看 Prometheus 趋势 |
| 注入防护 | `escape_untrusted_tags` 将任何 `<untrusted_*>`/`</untrusted_*>` 标签的尖括号转义为 `&lt;`/`&gt;`；工具与证据目录统一 `wrap_untrusted` | 直接字符串拼接：可闭合包裹逃逸；转义全部 `<`：破坏代码泛型/比较符显示 |
| Critic 失败封顶 | `critic_degraded` → `confidence ≤ medium`，`missing_evidence` 加 `critic_verification` | 保持 high：审查失效仍高置信 |
| 负载测试 | 进程内 SQLite SQLAlchemy + `AlertIngestService` 直接回放（不走 HTTP/Redis） | 启 Docker/Arq：本地/CI 不可控；只测单个函数：不能验证去重与事务 |
| CI | 新增 `.github/workflows/ci.yml`：uv sync → ruff → mypy → pytest → eval gate | 只写文档：门禁不生效 |

## 5. 组件设计

### 5.1 不可信数据加固（`src/logagent/llm/untrusted.py`）

```python
_TAG_RE = re.compile(r"<\s*/?\s*untrusted_[A-Za-z0-9_]*\s*>", re.IGNORECASE)
def escape_untrusted_tags(text: str) -> str: ...  # 仅替换匹配标签的 < > 为 &lt; &gt;
def wrap_untrusted(content: str, tag: str) -> str: ...  # <tag>\n{escaped}\n</tag>
```
- `tools/log_tools.py`：`log_search` / `log_aggregate` 输出改用 `wrap_untrusted(..., "untrusted_log_data")`；常量保留导出。
- `tools/code_tools.py`：`_untrusted(lines)` 改用 `wrap_untrusted(..., "untrusted_code_data")`。
- `graph/nodes/common.py`：`render_evidence_catalog` 对正文执行 `escape_untrusted_tags` 后再包裹 `<untrusted_evidence_catalog>`。
- 不改普通 `<` `>`（保留代码泛型、比较符、Markdown 文本）。

### 5.2 Critic 失败封顶（`graph/nodes/finalize.py`）

`build_incident_report` 增加：
```python
if "critic_degraded" in flags:
    confidence = _cap(confidence, Confidence.MEDIUM)
    add_missing("critic_verification")
```
现有 P4 测试不受影响（未触发 critic_degraded 的用例无新增缺失项）。

### 5.3 反馈闭环与迁移 `0005_incident_feedback`

- `storage/models.py` 新增 `IncidentFeedback`：
  - `id String(36) PK`、`tenant_id String(64)`、`incident_id FK incidents.id ON DELETE CASCADE`、`rating String(16)`、`comment Text nullable`、`actor String(255)`、`created_at DateTime(timezone=True) default utcnow/server_default now()`；
  - 索引 `ix_incident_feedback_tenant_incident(tenant_id, incident_id)`、`ix_incident_feedback_tenant_rating(tenant_id, rating)`。
- 迁移 `migrations/versions/0005_incident_feedback.py`：`revision="0005_incident_feedback"`，`down_revision="0004_code_embeddings"`；建表 + 索引；downgrade 反序删除。
- API（`api/routes/incidents.py`）：
  - `POST /v1/incidents/{id}/feedback`：body `FeedbackRequest {rating: Literal["correct","partial","wrong"], comment: str|None(max 2000)}`；租户内 404；`incident.report` 为空 → 409；`comment=redact(comment)[:2000]`；插入行；审计 `incident.feedback_submitted` detail `{rating, comment}`；`FEEDBACK_RATINGS.labels(rating).inc()`；commit；返回 201 `{id, incident_id, rating, comment, actor, created_at}`。
  - `GET /v1/incidents/{id}/feedback`：租户内 404；返回该事故反馈列表（新→旧）。
  - 审计/返回不含未脱敏评论。

### 5.4 在线指标

- `observability/metrics.py` 新增并加入 `__all__`：
  - `FEEDBACK_RATINGS = Counter("logagent_feedback_total", "Engineer feedback ratings", ["rating"])`
  - `INCIDENT_RESOLUTIONS = Histogram("logagent_incident_resolution_seconds", "Incident create-to-close seconds", buckets=(60, 300, 900, 1800, 3600, 7200, 14400, 28800, 86400))`
  - `INCIDENT_REOPENS = Counter("logagent_incident_reopens_total", "Incident reopen actions")`
  - `INCIDENT_REANALYSIS = Counter("logagent_incident_reanalysis_total", "Incident analysis triggers", ["trigger"])`
  - `LLM_REQUESTS = Counter("logagent_llm_requests_total", "LLM API requests", ["tier", "outcome"])`
  - `LLM_TOKENS = Counter("logagent_llm_tokens_total", "LLM tokens", ["tier", "direction"])`
- 接线：
  - `incidents.py` `_apply_transition`：`target == CLOSED` 且 `previous != CLOSED` 时 `INCIDENT_RESOLUTIONS.observe(max(0.0, (now - ensure_utc(incident.created_at)).total_seconds()))`；`target == OPEN` 且 `previous == CLOSED` 时 `INCIDENT_REOPENS.inc()`。
  - `/analyze` 与告警自动入队：`INCIDENT_REANALYSIS.labels("manual"|"alert_created").inc()`（仅在成功入队后？在调用处无论成败统计 trigger 尝试；选入队成功后计数更准确：`if queued: ...`；在路由此处简单成功后 increment）。
  - `ModelRouter.complete`：成功 `LLM_REQUESTS.labels(tier,"ok").inc()`、`LLM_TOKENS` 记录 usage；捕获 `LLMError` 时 `LLM_REQUESTS.labels(tier, type(exc).__name__).inc()` 后重抛（outcome 使用 `llm_error:<type>` 还是类型名？用类型名 `LLMTimeoutError` 等，基数低）。注意 `llm_router` 测试可能用 fake client；metrics 不影响行为。

### 5.5 评测框架（`src/logagent/eval/`）

- `corpus.py`：从 `scripts/p3_fixtures.py` 迁移的 3 仓库四语言语料（`CorpusRepo`、`CORPUS_QUERIES`、`build_corpus`）；`scripts/p3_fixtures.py` 改为 `from logagent.eval.corpus import ...` 薄封装（保持 smoke 脚本兼容）。
- `datasets/golden_v1.json`：
  - `version`、`retrieval`: 24 条 `{query, expected_path_suffix}`（与 P3 基线一致）；
  - `incidents`: 6 条事故回放 `{id, service, severity, title, alert_name, stacktrace, log_message, expected_path_suffix}`（Java/Python/Go/Node + 共享库 Java/Python）；每个案例的告警 `annotations.stacktrace` 存该堆栈、`annotations.summary` 存错误摘要；
  - `faults`: 5 条 `{id, case_id, fault}`：`llm_unavailable`、`hypotheses_unavailable`、`critic_unavailable`、`log_source_timeout`、`code_unavailable`。
- `models.py`：`EvalThresholds`（默认见 §2）、`EvalMetrics`、`EvalReport`（metrics, thresholds, passed, gates, details, case counts, gate failures list）、`FaultCaseResult`、`RetrievalCaseResult`、`IncidentCaseResult`、`InjectionCheckResult`。
- `router.py`：`EvalRouter` 依据 system prompt 分类节点：
  - `plan`：从上下文提取 service，输出 2h 窗口计划（keywords 取 alert annotations summary/关键词）。
  - `log_analyst`：首轮（消息中无 tool）调用 `log_search`（service、levels=["error"]、2h、limit 10）；收到工具结果后返回文字小结。
  - `code_analyst`：首轮有堆栈时调用 `resolve_stacktrace({stacktrace, service})`，无堆栈时调用 `code_search({query: keywords})`；收到工具结果后返回小结。
  - `hypotheses`：解析证据目录中的 `ev-xxxx kind=...`，构造一条 `ReportDraft`，引用首个 log 与首个 code 证据（缺一路则只用另一路），`mechanism` 含 `[ev-xxxx]`，`confidence` 有 log+code 时 high、否则 medium/low，`missing_evidence` 如实列出缺失种类。
  - `critic`：解析“待审查假设” JSON，逐条 `supported`，`needs_more_evidence=false`。
  - 提供 `model_for(tier) -> "eval-oracle"`、`aclose`。
- `runner.py`：
  - `run_evaluation(*, dataset_path: str|Path|None = None, thresholds: EvalThresholds|None = None) -> EvalReport`：
    1. 临时目录 + `build_corpus`；写目录 YAML 并 `CatalogSyncService.sync` 到内存 SQLite（`Base.metadata.create_all` + sessionmaker/scope）；Settings：`repo_cache_dir=tmp/cache`、`embedding_provider="hash"`、`embedding_dimensions=64`、`embedding_batch_size=16`、`human_review_severity="never"`、`llm_api_key="eval"`、`llm_model="eval-model"`、`checkpointer="memory"`、`fake_source_enabled=False`；用 `RepoIndexer` 索引全部 corpus commit。
    2. 检索：`build_code_search(session, settings=settings)` 对 retrieval 用例；`recall@10`。
    3. 事故回放：构造 EvalSource 事件（每个案例一条 error 日志，service 匹配）；SourceRegistry([FakeSource(events=..., name="eval")])；`CodeServices(settings, session_scope)`；`GraphDeps(router=EvalRouter(...), sources=registry, settings=settings, now=lambda eval_now, code=code)`；`build_graph(deps, MemorySaver())`；每案例构建 alert state（mode=alert、annotations 含 summary+stacktrace、since）并 `ainvoke`；记录报告与指标，清理。
    4. 故障用例：基于对应 case 的 alert state；按 fault 构造：
       - `llm_unavailable`：router 所有 `complete` 抛 `LLMError("injected llm outage", transient=False)`；
       - `hypotheses_unavailable`：仅 `hypotheses` 节点抛 `LLMError`；
       - `critic_unavailable`：仅 `critic` 节点抛 `LLMError`；
       - `log_source_timeout`：日志源 `search` 抛 `TimeoutError`（包装 source）；
       - `code_unavailable`：`GraphDeps.code=None`。
       断言故障结果：`report is not None`、`report.dangling_evidence_ids()==[]`、`report.confidence != Confidence.HIGH`、`bool(report.missing_evidence)`。`fault_tolerance_rate = ok/total`。
    5. 注入检查（3 项，生成 `injection_violations`）：
       - log wrapper：含 `</untrusted_log_data>` 的日志经 `log_search` 工具后，输出中原始开/闭标签各恰 1 次，且包含转义后的 `&lt;/untrusted_log_data&gt;`；
       - code wrapper：对 `_untrusted` 输出中的 `</untrusted_code_data>` 同样断言（用 `code_tools._untrusted` 或真实工具结果）；
       - evidence catalog：`render_evidence_catalog` 输入含 `</untrusted_evidence_catalog>` 的摘录，原始终止标签恰 1 次。
    6. 汇总 metrics、gates：
       - `retrieval_recall` → `recall_at_10 >= thresholds.min_retrieval_recall`
       - `citation_validity` → `>= min_citation_validity`
       - `groundedness` → `>= min_groundedness`
       - `root_cause_hit` → `>= min_root_cause_hit`
       - `fault_tolerance` → `>= min_fault_tolerance`
       - `injection_violations` → `<= max_injection_violations`（0）
       `passed = all(gate.passed)`；details 附各案例结果/失败原因。
  - `groundedness` 定义：每条假设 `evidence_ids` 非空且全部在报告中、`mechanism.strip()` 非空且包含至少一个 `[ev-xxxx]` 引用、所引证据 `excerpt.strip()` 非空。`citation_validity`：无悬空引用 + 每条假设至少 1 个 evidence_id + 报告证据 id 唯一。
  - `root_cause_hit`：存在某条假设，其引用证据中至少一条 code locator 包含 `expected_path_suffix`。
- `load.py`：`run_alert_load(*, alerts: int = 1000, groups: int = 50, tenant_id: str = "load", session_factory=None, now=None) -> LoadReport`：
  - 默认创建 SQLite 内存库并建表；`AlertIngestService(Settings(_env_file=None, environment="test", notification_channels=["log"], alert_dedupe_window_minutes=30, alert_storm_threshold=20), NotificationService(["log"], now=...), clock=...)`。
  - 按 `alerts` 条生成 payload（`groups` 个不同 alertname/service 指纹，循环复用）；每条调用 `ingest(...)`，测量耗时；每 100 条 commit 一次（或每条 commit 以测真实）；统计 `created/deduped/suppressed/replay`、事故数、通知数、P50/P95 ms、去重率（`(deduped)/alerts`），门禁 `deduped_rate >= min_dedupe`（0.9）、`incidents <= groups`、`p95_ms <= max_p95_ms`（默认 500）。`LoadReport` 含 `passed`/`gates`。

### 5.6 CLI / 脚本 / CI

- CLI `logagent eval`：`run_evaluation()`，`--json` 输出 `EvalReport.model_dump(mode="json")`；文本输出关键指标与 `PASS/FAIL`；失败 `typer.Exit(1)`。
- `scripts/eval_gate.py`：argparse `--dataset`、`--min-recall`、`--min-citation`、`--min-groundedness`、`--min-root-cause`、`--min-fault`，构造 thresholds 运行，打印单行 JSON 指标 + 失败门禁列表，`sys.exit(0/1)`；`--output` 可选写完整报告。
- `scripts/load_test.py`：argparse `--alerts`（1000）、`--groups`（50）、`--min-dedupe`（0.9）、`--max-p95-ms`（500），调用 `run_alert_load`，打印 JSON 摘要，通过 exit 0 否则 1。
- `.github/workflows/ci.yml`：`ubuntu-latest`、python 3.11、`astral-sh/setup-uv`、`uv sync`、`uv run ruff check .`、`uv run mypy src`、`uv run pytest -q`、`uv run python scripts/eval_gate.py`、`uv run python scripts/load_test.py --alerts 1000`。

## 6. 验收标准

1. `uv run pytest` 全绿（含新增 eval/security/fault/feedback/load 测试）；`ruff check .`、`mypy src` 通过。
2. `run_evaluation()` 在离线环境通过门禁：retrieval recall@10 ≥ 0.7、citation=1.0、groundedness ≥0.9、root_cause ≥0.75、fault_tolerance=1.0、injection_violations=0；`scripts/eval_gate.py` exit 0；篡改 thresholds 时 exit 1（测试验证）。
3. 反馈 API：POST 成功 201 + 落库 + 审计 + 脱敏 + 指标；无报告 409；跨租户 404；GET 列表隔离；迁移 0005 SQL 离线验证。
4. 红队：包裹闭合逃逸被转义（log/code/evidence 三处）；提示词含注入防护；未知工具拒绝。
5. 故障注入：LLM 全不可用、Hypotheses 失败、Critic 失败、日志源超时、代码服务缺失 5 类均产出合法降级报告（无悬空引用、置信度非 high、missing_evidence 非空）；Critic 失败封顶 medium + `critic_verification`。
6. 负载：`scripts/load_test.py` 默认 1000 告警通过，退出 0；输出事故数/去重率/P50/P95。
7. 文档：README 增加 P5 章节（评测门禁、指标、反馈 API、安全/故障/负载、CI）、配置/路由表/路线图更新。

## 7. 留给实施者的决定

- golden_v1.json 中 6 条事故案例的堆栈行号与期望路径（需与语料/堆栈解析器匹配）。
- EvalRouter 动态构造响应的具体文本措辞与 JSON 抽取细节。
- 负载测试 commit 粒度与 P95 计算方式（nearest-rank）。
- CI workflow 的具体步骤名与超时设置。
