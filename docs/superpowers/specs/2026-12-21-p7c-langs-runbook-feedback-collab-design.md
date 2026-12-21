# P7c 语言扩展、Runbook 管理 API、反馈写回 Case Memory 与多 Agent 协作优化设计文档

> 日期：2026-12-21
> 状态：已确认，随实施主线推进；实施计划见 `docs/superpowers/plans/2026-12-21-p7c-langs-runbook-feedback-collab.md`
> 上游基线：`plan.md` §3.2/§3.3/§5/§11 P7、`docs/superpowers/specs/2026-12-20-p7b-langs-es-knowledge-design.md`；P0~P7b 已完成（全部测试绿灯）

## 1. 意图与背景

P7b 已交付 Rust/C#、ES/OpenSearch、向量化 runbook/case memory 与 `knowledge_analyst`。P7c 完成 README 路线图列出的最后四项 P7 迭代：

1. **更多代码语言与堆栈解析**：新增 **PHP** 与 **Ruby** 的 tree-sitter 符号提取、语言检测与堆栈解析，并接入 `resolve_stacktrace` 语言兼容映射。
2. **Runbook 管理 API**：为租户提供 runbook 的列表、读取、写入（创建/更新）与删除接口，复用 `RunbookStore` 的租户目录隔离与路径白名单，写操作原子落盘并记审计。
3. **反馈闭环写回 Case Memory**：人工反馈 `correct/partial` 时把事故报告整理为可检索的案例条目；`wrong` 时将该事故标记为拒绝，后续 `case_search` 不再命中。case memory 检索合并「人工确认案例」与「未反馈的历史事故报告」，保持既有行为并支持人工纠偏。
4. **多 Agent 协作优化**：
   - 各分析员在验证回边轮次共享当前证据目录摘要与既有假设，避免重复取证；
   - Critic 提出补充取证后，按缺口与提示方向**仅调度相关分析员**，而不是无条件重跑全部并行分支；
   - ReAct 循环内对完全相同的工具调用（工具名 + 参数）做去重，重复调用直接复用上次结果，不重复消耗工具预算。

**本轮非目标**：栈外跨仓调用图、PHP/Ruby 之外的新语言、runbook 版本历史/审批流、case memory 独立管理 API、新日志源、多 Agent 通信协议或新模型调用范式、Grafana/Langfuse 部署。

## 2. 目标 / 非目标 / 反目标

**目标**

1. 语言与堆栈：
   - `languages.py` 增加 `.php → php`、`.rb → ruby`；`GRAMMAR_BY_LANGUAGE` 增加 `php`/`ruby`。
   - `symbols.py` 新增 `_extract_php`、`_extract_ruby`：
     - PHP：`namespace_definition` 取命名空间（支持 `namespace X;` 与 `namespace X { ... }`）；`class_declaration`→`class`、`interface_declaration`→`interface`、`trait_declaration`→`interface`、`enum_declaration`→`class`；`method_declaration`→`method`；顶层 `function_definition`→`function`；fqname 优先命名空间前缀，否则路径模块名；保留嵌套与文档注释（docblock）。
     - Ruby：`module`→`interface`、`class`→`class`、`method`/`singleton_method`→`method`；路径模块名作为前缀，模块/类常量构成嵌套作用域；`#` 注释支持 `_clean_comment`；顶层 `def` 为 `function`。
     - 解析失败/未知语言仍返回 `[]`（由 chunker 走 fallback），受 `MAX_SYMBOLS_PER_FILE` 截断。
   - 堆栈：
     - `PhpParser`：`#N /path/file.php(42): App\Pay\Payment->charge('id')` → `language="php"`，路径、行号、符号（`\`/`->`/`::` 归一化为 `.`，去掉参数）；无编号帧时回退 `PHP Fatal error: ... in /path/file.php:42` 生成无符号帧。
     - `RubyParser`：`app/services/payment.rb:42:in \`charge'`（可带 `from ` 前缀）→ `language="ruby"`，路径、行号、符号（去掉 `block ... in ` 前缀，`::`/`#` 归一化为 `.`）。
     - `StackFrame.language` Literal 增加 `php`/`ruby`；`default_registry()` 注册两种解析器；`stacktrace/__init__.py` 导出；`code_tools._FRAME_LANGUAGE_COMPAT` 增加 `php: {php}`、`ruby: {ruby}`。
2. Runbook 管理 API（`/v1/knowledge/runbooks`，`Depends(require_api_token)`，按 `X-Tenant-Id` 租户隔离）：
   - `GET /v1/knowledge/runbooks` → `{"tenant": ..., "runbooks": [{"name", "size_bytes", "modified_at"}]}`，按名称排序。
   - `GET /v1/knowledge/runbooks/{name}` → `{"name", "content", "size_bytes", "modified_at"}`；非法名称 400，不存在 404。
   - `PUT /v1/knowledge/runbooks/{name}` body `{"content": "..."}` → 200 `{"name", "created", "size_bytes", "modified_at"}`；名称为 `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.md$`，内容不能为空白，UTF-8 字节数不超过 `runbook_max_bytes`（超限 413），否则 400；原子写（同目录临时文件 + `os.replace`），拒绝符号链接目标；审计 `runbook.created`/`runbook.updated`（detail 含 name、size_bytes）。
   - `DELETE /v1/knowledge/runbooks/{name}` → 200 `{"deleted": true, "name": ...}`；不存在 404；审计 `runbook.deleted`。
   - `RunbookStore` 增加 `list_documents`、`read_document`、`write_document`、`delete_document` 与文档模型 `RunbookDocument`；所有路径经租户名白名单 + resolve 后必须在租户目录内；写入时按需创建 `runbook_dir/<tenant>` 并校验根目录约束。
   - 新增配置 `runbook_max_bytes: int = 262_144`。
3. 反馈写回 Case Memory：
   - 新表 `knowledge_cases`（迁移 `0006_knowledge_cases`）：`id`、`tenant_id`、`incident_id`（FK incidents CASCADE，与 tenant 唯一约束）、`title`、`service`、`summary`、`root_cause`、`resolution`、`feedback_rating`、`feedback_comment`、`actor`、`status`（`active`/`rejected`）、`created_at`、`updated_at`；索引 `(tenant_id, status)`。
   - `knowledge/feedback.py`：`apply_feedback_to_case_memory(session, incident, *, rating, comment, actor) -> str`：
     - `correct`/`partial`：从 `incident.report` 提取 summary、top 假设的 title/mechanism 拼 `root_cause`、suggested_actions 拼 `resolution`，连同脱敏后的 comment 落库或更新为 `active`；返回 `stored`/`updated`。
     - `wrong`：将该事故条目置 `rejected`（不存在则创建 rejected 条目以抑制旧报告回退命中），返回 `rejected`。
   - `POST /v1/incidents/{id}/feedback` 在同一事务中调用写回；响应增加 `case_memory` 字段（`stored`/`updated`/`rejected`），审计 detail 同步记录。
   - `search_cases` 合并检索：先取本租户 `knowledge_cases`，`active` 条目以人工确认内容（含反馈评语）参与打分并设 `CaseHit.curated=True`、`rating`；`rejected` 事故从回退候选排除；其余未反馈的历史事故继续按 `incidents.report` 参与打分（保持 P7b 行为）。按分数汇总排序后截断 limit；租户/服务过滤不变。
   - `CaseHit` 增加可选字段 `rating: str | None = None`、`curated: bool = False`；`case_search` 工具输出附 `rating=<rating>`（有值时），仍包裹 `<untrusted_knowledge_data>` 并脱敏。
4. 多 Agent 协作优化：
   - `graph/nodes/common.py` 增加 `analyst_shared_context(state)`：返回 `verification_hints`、`existing_evidence`（当前已合并证据的 `id/kind/locator` 摘要，最多 40 条）与 `previous_hypotheses`（当存在 draft 时，id/title/mechanism/evidence_ids）。
   - `log_analyst`、`code_analyst`、`knowledge_analyst` 都把 `analyst_shared_context` 合入上下文（保留各自原有字段与键名）。
   - `build.py` 增加 `select_analysts_for_retry(state, deps) -> list[str]`：可用分析员 = `log_analyst` + 已配置的 `code_analyst`/`knowledge_analyst`；结合证据缺口（缺少该 kind 证据则必选）与 `verification_hints` 的领域关键词选择；若命中结果为空则回退为全部可用分析员。`after_verify` 需要补充取证时仅返回该子集。
   - `analyst.py` 的 `run_react_analyst` 记录本轮已执行工具调用（`name + 规范化 JSON arguments`）；同一循环内重复调用直接复用上次 `content`（不执行工具、不计入 `tool_calls_used`、不新增证据），并输出 `tool_result` 事件带 `cached=true`。
5. 文档：更新 README 顶部阶段说明、配置表、P7c 章节、HTTP API 表、项目结构说明与路线图（P7c ✅）。

**非目标**

- 不引入新的运行时依赖；不改变既有 `PROMPT_VERSION` 与提示词内容（保持 eval/golden 基线）。
- 不改变 ES/OpenSearch、Loki、ClickHouse 等日志源行为。
- 不提供 runbook Web 控制台页面（仅 API；控制台后续迭代再接入）。
- 不做反馈自动生成新假设或自动重跑事故分析。

**反目标**

- 语言解析失败抛异常；新语言破坏既有语言符号/堆栈解析与测试。
- Runbook API 接受路径穿越、绝对路径、符号链接越界或任意扩展名；写操作无审计；把内容写出租户目录。
- 反馈写回跨租户、未脱敏，或 `wrong` 后仍被 `case_search` 命中；破坏未反馈历史事故的既有 P7b 检索测试。
- 多 Agent 优化改变默认 P4 图行为导致既有测试调用序列/计数回归；重复工具调用去重把不同参数误判为相同；未配置分析员被调度。
- 任何写操作绕过审计或把原始密钥/PII 写入日志。

## 3. 约束

- 新 `.py` 文件头 `@File/@Time(2026-12-21)/@Author(Xiong Jie)/@Desc`，遵循仓库既有格式。
- `ruff check .`、`mypy src`、`pytest` 全绿（CI 离线、SQLite 测试库）。
- 日志/代码/runbook/历史报告均视为不可信数据；知识工具输出包裹并 `redact`。
- 提交信息中文、只署本人、无协作者尾注；功能分支 `feat/p7c-knowledge-collab` 开发后合并回 `main`。

## 4. 关键决策

| 决策点 | 选定 | 备选与放弃理由 |
|---|---|---|
| PHP 命名空间 | 优先 AST `namespace_definition`，无声明回退路径模块名 | 只用路径模块名：忽略命名空间语义；强制命名空间：单文件脚本无 namespace |
| Ruby 作用域 | 路径模块名 + `module`/`class` 常量链 | 仅用常量链：顶层方法无归属；要求文件路径与模块一致：Ruby 常见不一致 |
| PHP/Ruby 堆栈格式 | 只支持主流 CLI/Web 行格式（PHP `#N path(line): Symbol->method`、Ruby `path:line:in \`method'`），提供 fatal/无帧容错 | 解析任意自定义格式：范围膨胀；引入外部解析库：新依赖 |
| Runbook 写入 | 复用 `RunbookStore` 磁盘目录，无 DB 表/索引任务；临时文件 + `os.replace` 原子写 | 建表存 runbook：与 P7b 文件目录设计冲突、需同步；直接覆盖写：并发/半写风险 |
| Runbook API 校验 | 文件名白名单 + `.md` 后缀 + 内容大小上限 + 拒绝符号链接；空内容拒绝 | 接受任意 Markdown 名/路径：路径穿越与混乱；不限制大小：磁盘滥用 |
| Case memory 写回存储 | 新表 `knowledge_cases` 记录人工确认/拒绝结果，检索时与 `incidents.report` 合并去重 | 直接改写 `incidents.report`：污染原始报告与引用；只存内存：重启丢失 |
| `partial`/`correct` 处理 | 两者都写 active 条目，`feedback_rating` 区分；`wrong` 写 rejected 抑制 | 只写 correct：partial 的人工纠偏信息丢失；wrong 删除行：无法阻止旧报告回退命中 |
| 重试轮调度 | 缺口 + critic 提示关键词决定分析员子集，空集回退全部可用 | 始终全量重跑：成本高且与「协作优化」目标相悖；完全按 hint 路由：hint 为空时误跳过 |
| 重复工具调用 | 仅循环内 `name + 规范化参数` 完全相同才复用结果 | 跨轮次持久缓存：检查点状态膨胀、参数语义可能随上下文变化 |
| 提示词 | 不改内容与 `PROMPT_VERSION`，通过上下文共享字段 + 调度/去重实现协作优化 | 新增提示词版本：复制全部提示词并影响 eval 基线，本轮无必要 |

## 5. 组件设计

### 5.1 PHP / Ruby 解析

- `languages.py`：
  ```python
  LANGUAGE_BY_EXT.update({".php": "php", ".rb": "ruby"})
  GRAMMAR_BY_LANGUAGE.update({"php": "php", "ruby": "ruby"})
  ```
- `symbols.py`：
  - `_PHP_SUFFIXES = (".php",)`, `_RUBY_SUFFIXES = (".rb",)`。
  - `_clean_comment` 增加 `#` 注释前缀去除；`_extract_php(source_bytes, tree, path)`：
    - 递归 `walk(node, namespace: list[str], scope: list[str])`，维护 `current_ns`；
    - `namespace_definition`：取 name 文本按 `\` 拆分；有 `body` 字段则进入 body，否则更新后续兄弟节点的 `current_ns`；
    - 类声明节点映射 kind；`method_declaration`→`method`（`body` 字段用于签名）；`function_definition`→`function`；
    - fqname = `[*(namespace or [module]), *scope, name]` 用 `.` 连接；doc 用 `_preceding_doc`。
  - `_extract_ruby(source_bytes, tree, path)`：
    - `walk(node, scope)`；`module`→`interface`、`class`→`class`（`name` 字段为常量文本），进入 `body`（`body_statement`）时 scope 追加名称；
    - `method`/`singleton_method`→`method`（顶层且方法节点不在类/模块作用域时可标 `function`? 统一 `method` 保持实现简单，顶层函数按 `function` 处理若 `scope` 为空）；
    - fqname = `[module, *scope, name]`；`body` 字段用于签名；doc 用 `_preceding_doc`。
  - `extract_symbols` 分派增加 `"php"`、`"ruby"`。
- 堆栈：`src/logagent/repos/stacktrace/php.py`、`ruby.py` 按 §2 正则实现；`models/code.py` Literal 与 registry/init/`code_tools.py` 兼容映射同步更新。
- 测试：`tests/unit/test_p7c_languages.py` 覆盖语言检测/grammar、PHP/Ruby 符号 fqname/kind/行号/签名/doc、损坏源码降级、PHP/Ruby 堆栈解析与容错。

### 5.2 Runbook 管理 API

- 模型（`knowledge/models.py`）：
  ```python
  class RunbookDocument(BaseModel):
      name: str
      content: str = ""
      size_bytes: int
      modified_at: datetime
  ```
- `RunbookStore`：
  - `_validate_name(name) -> str`：正则 + 禁止 `.`/`..` 分隔；非法抛 `ValueError`。
  - `_tenant_dir_for_write(tenant_id) -> Path`：租户名校验后 `mkdir(parents=True, exist_ok=True)`，resolve 校验在根目录下。
  - `list_documents(tenant_id) -> list[RunbookDocument]`：读取租户目录 `*.md` 文件元数据（不读内容或读空），按 name 排序。
  - `read_document(tenant_id, name) -> RunbookDocument`：不存在/越界/符号链接抛 `FileNotFoundError` 或 `ValueError`（路由映射 404/400）。
  - `write_document(tenant_id, name, content) -> tuple[RunbookDocument, bool]`：校验名称/内容 UTF-8 字节数受调用方限制或内部参数 `max_bytes`；返回 `(doc, created)`；目标存在且为符号链接拒绝。
  - `delete_document(tenant_id, name) -> None`：不存在抛 `FileNotFoundError`。
- 路由 `src/logagent/api/routes/knowledge.py`：`router = APIRouter(prefix="/v1/knowledge", tags=["knowledge"], dependencies=[Depends(require_api_token)])`；`get_runbook_store()` 依赖便于测试覆盖；`actor_name` 与 `_client_ip` 同其他路由；异常映射见 §2；写/删操作 `record_audit` + `db.commit()`。
- `app.py` 注册 `knowledge.router`。
- 测试：`tests/unit/test_api_knowledge_runbooks.py`（CRUD、租户隔离、非法名称/路径、超限 413、空内容 400、审计、覆盖更新、删除 404、符号链接拒绝）。

### 5.3 反馈写回 Case Memory

- `storage/models.py` 新增 `KnowledgeCase(Base, TimestampMixin)`（字段见 §2），加入 `__all__`；迁移 `migrations/versions/0006_knowledge_cases.py`（`down_revision = "0005_incident_feedback"`）。
- `knowledge/feedback.py`：
  ```python
  def apply_feedback_to_case_memory(
      session, incident: Incident, *, rating: str, comment: str | None, actor: str
  ) -> str: ...
  ```
  - 从 `incident.report`（仅 dict）提取：`summary = redact(str(report.get("summary") or ""))[:2000]`；假设列表取前 3 条拼 `root_cause`（`title: mechanism`，脱敏截断 4000）；`suggested_actions` 取前 5 条拼 `resolution`（脱敏截断 4000）。
  - 查询 `KnowledgeCase`（tenant_id, incident_id）；`rating in ("correct","partial")` → `status="active"`，`feedback_rating=rating`，`feedback_comment=comment`，`actor`，同步 report 提取字段；`rating == "wrong"` → `status="rejected"`，`feedback_rating="wrong"`，`feedback_comment`/`actor` 更新；新建时 title/service 来自 incident。
  - 返回值：新建 active=`stored`、更新 active=`updated`、wrong=`rejected`。
- `api/routes/incidents.py` 在 `submit_incident_feedback` 中调用，response 添加 `case_memory`，审计 detail 添加 `case_memory`。
- `knowledge/cases.py` 改造：
  - 查询 `KnowledgeCase`（tenant_id、可选 service）；`curated_ids` 记录所有 incident_id；active 行生成候选（text = summary + root_cause + resolution + "\n" + feedback_comment，title=row.title，service=row.service，rating=row.feedback_rating，curated=True，excerpt 含人工结论，脱敏截断 1500）。
  - 历史事故查询排除 `curated_ids` 且仅已分析报告（`report.isnot(None)`），沿用 `_report_text`。
  - 所有候选统一 `score_texts` 打分，过滤 >0，按 `(-score, incident_id)` 排序截断 limit；`CaseHit` 带 `rating`/`curated`。
- `knowledge/models.py` `CaseHit` 增加字段；`tools/knowledge_tools.py` 输出行附 rating（当 `hit.rating` 非空）。
- 测试：更新/新增 `tests/unit/test_p7c_case_feedback.py`（correct/partial 写回并检索命中、comment 脱敏、wrong 后不再命中、跨租户隔离、旧历史未反馈仍可命中、API 响应与审计）。

### 5.4 多 Agent 协作优化

- `graph/nodes/common.py` 增加 `analyst_shared_context(state: AgentState) -> dict[str, Any]`：
  - `verification_hints`: `list(state.get("verification_hints") or [])`；
  - `existing_evidence`: `[{"id": e.id, "kind": e.kind.value, "locator": e.locator[:300]} for e in evidence[:40]]`（仅在非空时返回或始终返回空列表均可，保持上下文稳定：始终返回 `verification_hints` 与 `existing_evidence`）；
  - `previous_hypotheses`: 当 `state.get("draft")` 非空时返回假设摘要列表。
- `log_analyst.py`、`code_analyst.py`、`knowledge_analyst.py`：基础 context 合并 `analyst_shared_context(state)`（保留原有问答/计划/告警等字段）。
- `build.py`：新增
  ```python
  def select_analysts_for_retry(state: AgentState, deps: GraphDeps) -> list[str]
  ```
  - available = `["log_analyst"]` + (`code_analyst` if deps.code) + (`knowledge_analyst` if deps.knowledge)；
  - `evidence_kinds = {item.kind.value for item in state.get("evidence", [])}`；
  - hint 文本为 `" ".join(state.get("verification_hints") or []).lower()`；
  - 关键词表：log 含 `log/日志/error rate/错误率/exception/异常/keyword/关键词`，code 含 `code/代码/commit/提交/symbol/符号/stacktrace/堆栈/file/文件/function/函数`，knowledge 含 `runbook/手册/case/案例/历史/knowledge/知识/remediation/处置`；
  - 对每个可用分析员：对应 kind 缺失则选中，或 hint 命中其关键词则选中；结果为空则回退 available。
  - `after_verify` 使用该函数替换固定三节点列表；条件边目标列表保持不变。
- `analyst.py`：在 `run_react_analyst` 中新增 `executed_calls: dict[str, str]`（key 为 `f"{call.name}:{json.dumps(call.arguments, sort_keys=True, ensure_ascii=False, default=str)}"`）；命中缓存时不调用 `tools.execute`、不 `record_tool_calls`，追加 tool 消息为 `上次结果（重复调用已跳过）:\n{cached}`，并 emit `tool_result`（`cached: True`, `evidence_count: 0`, `ok: True`）；未命中时执行后缓存 `result.content`。保留既有预算/降级/步骤逻辑。
- 测试：`tests/graph/test_p7c_collab_graph.py`：
  - `select_analysts_for_retry` 覆盖缺口驱动、hint 驱动、未配置跳过、空集回退；
  - 图中首次轮次产出 log+knowledge 证据，Critic 提示 `runbook` 需要补充时，仅 `knowledge_analyst` 被再次调用，`log_analyst` 不重跑；
  - 分析员收到 `existing_evidence`/`previous_hypotheses`（检查 router 收到的 user 消息 context）；
  - 同一分析员循环内重复相同工具调用只执行一次、预算只记一次、证据不重复。

## 6. 验收标准

1. `pytest` 全绿（新增 PHP/Ruby、runbook API、反馈写回、协作用例）；`ruff check .`、`mypy src` 通过；既有测试不回归。
2. PHP/Ruby：检测与 grammar 映射正确；符号 fqname/kind/行号/签名/doc 断言；损坏源码不抛异常；两种堆栈解析语言/符号/路径/行号与容错。
3. Runbook API：CRUD 全链路、租户隔离、路径/名称白名单、大小/空内容校验、符号链接拒绝、原子写、审计记录、404/400/413 状态码。
4. 反馈写回：correct/partial 写入 active 案例并可被 `case_search` 检索到人工评语；wrong 后不再命中；跨租户不可见；未反馈历史事故行为保持；API 响应与审计包含 `case_memory`。
5. 多 Agent 协作：验证回边按需调度相关分析员、未配置分析员不被调度；共享上下文含证据摘要与假设；重复工具调用去重且既有 P4/P5/P7b 图测试不回归。
6. README 更新阶段说明、配置表（`runbook_max_bytes`）、P7c 章节、HTTP API 表、项目结构说明、路线图 P7c 完成。

## 7. 留给实施者的决定

- PHP/Ruby tree-sitter grammar 节点字段差异以实际安装版本为准；解析失败静默降级。
- Runbook API 响应/状态码细节与文件元数据时间格式（UTC ISO8601）。
- `analyst_shared_context` 字段大小上限与仓库实际上下文体积的平衡。
- 协作调度关键词表的覆盖范围（以现有提示词/测试为准，避免误伤既有序列断言）。
