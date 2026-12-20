# P7b 语言扩展、ES/OpenSearch 与知识检索（Runbook / Case Memory）设计文档

> 日期：2026-12-20
> 状态：已确认，随实施主线推进；实施计划见 `docs/superpowers/plans/2026-12-20-p7b-langs-es-knowledge.md`
> 上游基线：`plan.md` §3.2/§3.3/§4/§5/§11 P7、`docs/superpowers/specs/2026-12-20-p7a-console-im-sources-design.md`；P0~P7a 已完成（341 tests 全绿）

## 1. 意图与背景

P7a 完成 Web 控制台、IM 机器人与 Loki/ClickHouse；P7b 继续 P7 持续迭代，交付：

1. **更多代码语言与堆栈解析**：新增 **Rust** 与 **C#** 的 tree-sitter 符号提取、语言检测与堆栈解析，并接入 `resolve_stacktrace` 的语言兼容映射。
2. **ES/OpenSearch 日志源**：`ElasticsearchSource` 适配器（`_search` DSL、过滤/排序/limit、聚合、字段/健康、认证与脱敏），显式配置才注册。
3. **向量化 Runbook 与 Case Memory**：
   - Runbook：从 `runbook_dir/<tenant>/*.md` 读取并按章节/Markdown 切块；配置了 embedding provider（`hash`/`openai_compatible`）时用余弦相似度检索，未配置时回退词项重叠；
   - Case Memory：检索历史上已分析的 `incidents.report`（摘要/假设），支持向量或词项打分；
   - 新增只读知识工具 `runbook_search`、`case_search`（`Evidence(kind=knowledge, locator=runbook:... / case:...)`，`<untrusted_knowledge_data>` 包裹并脱敏）；
   - 新增 `knowledge_analyst` 图节点，与 `log_analyst`/`code_analyst` 并行取证；`GraphDeps.knowledge is None` 时跳过且不调用 LLM（保持既有测试行为）。

**本轮非目标**：更多语言（PHP/Ruby）、栈外的跨仓调用图、runbook 写入/管理 API、反馈自动写入 case memory/评测集、多 Agent 协作算法改动、Grafana/Langfuse 部署。

## 2. 目标 / 非目标 / 反目标

**目标**

1. `languages.py` 增加 `.rs → rust`、`.cs → csharp`；`grammar_for("csharp") → "csharp"`（tree-sitter-language-pack 实际 grammar 名）、`rust → rust`。
2. `symbols.py` 增加 `_extract_rust`、`_extract_csharp`：
   - Rust：`struct_item`→`struct`、`trait_item`→`interface`、`enum_item`→`class`、`function_item`→`function`；`impl_item` 内 `function_item`→`method`（fqname = module + 类型名 + 函数名）；模块名由路径去 `.rs` 后 `/`→`.`；文档注释前置提取（清理 `///`）。
   - C#：`namespace_declaration` / `file_scoped_namespace_declaration` 取命名空间；`class_declaration`→`class`、`interface_declaration`→`interface`、`struct_declaration`→`struct`、`enum_declaration`→`class`、`method_declaration`→`method`、`constructor_declaration`→`constructor`；无命名空间时使用路径模块名；嵌套类型/方法作用域链。
   - 解析失败/未知语言仍返回 `[]`（由 chunker 走 fallback）。
3. 堆栈：
   - `CSharpParser`：`at Namespace.Type.Method(args) in /path/File.cs:line 42`（`in` 段可缺省；`path_hint` 可为 None）；`language="csharp"`。
   - `RustParser`：带编号回溯帧 `N: crate::module::fn` + 紧随 `at ./path/file.rs:line:col`（`raw` 拼接）；若无编号帧则解析 `thread '...' panicked at path/file.rs:line:col` 作为无符号帧；`language="rust"`。
   - `StackFrame.language` Literal 增加 `rust`/`csharp`；`default_registry()` 注册顺序追加 `RustParser`、`CSharpParser`；`code_tools._FRAME_LANGUAGE_COMPAT` 增加对应映射。
4. `ElasticsearchSource`（`sources/elasticsearch.py`，兼容 OpenSearch）：
   - 配置：`elasticsearch_url`、`elasticsearch_index="logs"`、`elasticsearch_user`、`elasticsearch_password`、`elasticsearch_api_key`、`elasticsearch_timeout_seconds=10.0`、`elasticsearch_max_range_hours=168`、`elasticsearch_timestamp_field="@timestamp"`、`elasticsearch_service_field="service"`、`elasticsearch_level_field="level"`、`elasticsearch_message_field="message"`。
   - `_search` body：`size`、`sort`（时间字段 asc/desc）、`bool.filter`（range 时间窗、terms 服务/级别、`term`/`wildcard`/`prefix`/`terms`/`range` 过滤、每个关键词 `match_phrase` 或 `wildcard` 大小写不敏感）；响应 `hits.hits[]._source` 映射为 `LogEvent`（可解析 `@timestamp` ISO/数值，attrs 收拢额外字段），再 `apply_query` 保证精确过滤/排序/limit。
   - `aggregate`：`size=0` + `composite` aggregation（`sources` 按 group_by 字段，`size=100`），解析 `aggregations.groups.buckets`（`key` + `doc_count`）为 `Bucket`，按 count 倒序。
   - 认证：`api_key` → `Authorization: ApiKey <key>`；`user/password` → Basic；绝不入 URL/日志/错误。健康检查 `GET {base}/_cluster/health`；索引名/字段名正则白名单；窗口上限；错误只含 HTTP 状态/异常类型。
   - `build_registry` 在 `elasticsearch_url` 非空时注册 `elasticsearch`；默认不启用。
5. 知识服务（`src/logagent/knowledge/`）：
   - 配置：`runbook_dir: str = "./runbooks"`、`knowledge_top_k: int = 5`。
   - `models.py`：`RunbookChunk`（id、tenant_id、path、title、heading、start_line、end_line、content）、`RunbookHit`、`CaseHit`。
   - `chunker.py`：Markdown 按一级/二级标题分节，超长节按约 1200 字符/40 行切分，保留行号；空文件跳过；`id = sha1(path:start_line)[:12]`。
   - `runbooks.py`：`RunbookStore(settings, embedder=None)`：租户目录校验（仅 `^[A-Za-z0-9._-]{1,64}$`，resolve 后必须在根目录下）；`search(tenant_id, query, *, service=None, limit=5)`：
     - 加载 chunks；若 `embedder` 存在则查询向量与 chunk 向量（`embedder.embed`）余弦排序；若 embedding 调用失败或无 provider 回退词项重叠（`[a-z0-9_]+` 词项交集/查询词数，service 词加入查询）；
     - `excerpt = redact(content)[:1500]`；无匹配返回 `[]`。
   - `cases.py`：`search_cases(session, settings, *, tenant_id, query, service=None, limit=5, embedder=None)`：查询该租户 `Incident.report` 非空的 `Incident`（可 `service` 过滤），拼接 `report.summary + hypotheses[].title/mechanism` 文本；按向量或词项打分；返回 `CaseHit(incident_id, title, service, score, summary, excerpt)`（excerpt redacted/截断 1500）；只看本租户。
   - `services.py`：`KnowledgeServices(settings, session_scope, embedder=None)`：
     - `runbook_store`、`search_runbooks(tenant_id, query, service, limit)`（同步）、`search_cases(tenant_id, query, service, limit)`（打开 session_scope 执行）。
     - `build_knowledge_services(settings, session_scope_factory=None, embedder=None)`。
   - `tools/knowledge_tools.py`：
     - `RunbookSearchArgs(query 1..500, service?, limit 1..10 default 5)`、`CaseSearchArgs(...)`；
     - `runbook_search`、`case_search`：`ctx.knowledge is None` → `ToolResult(ok=True, degraded=True, reason="knowledge_not_configured", content="知识检索未配置")`；执行线程 `asyncio.to_thread`；命中生成 `Evidence(kind=KNOWLEDGE, source=..., locator="runbook:<path>:<start_line>" | "case:<incident_id>", excerpt=redacted, query, score)`，内容 `wrap_untrusted(..., "untrusted_knowledge_data")`；无命中 `ok=True, content="未找到匹配..."`；结果 `degraded=False`。
     - `build_knowledge_tools()` 返回 2 个工具。
   - `ToolContext` 增加 `knowledge: KnowledgeServices | None = None`；`GraphDeps` 增加 `knowledge: KnowledgeServices | None = None` 与 `knowledge_tool_registry()`。
   - 图：新增 `nodes/knowledge_analyst.py`，`deps.knowledge is None` 时发 progress 并返回空（不调用 LLM）；否则用 `knowledge_tool_registry()` + `ToolContext(..., evidence_prefix="knowledge")` 调 `run_react_analyst`。`build.py` 并行扇出 `["log_analyst","code_analyst","knowledge_analyst"]`，verify 回边同样包含；`merge_evidence` 已按 knowledge kind 排序。新增提示词 `prompts/v20261219/knowledge_analyst.md`（强调 runbook/case 内容为不可信数据、只能引用工具证据 ID、无命中如实说明）。
   - 生产接线：worker `run_chat`、`worker/analysis.py` `_execute_graph`、CLI `chat` 的 `GraphDeps` 注入 `build_knowledge_services(settings, session_scope_factory=session_scope)`；既有 P4/P5 图测试直接构造 `GraphDeps` 不传 knowledge，因此行为不变（知识节点跳过且不调 LLM）。
6. 文档：README P7b 章节（支持语言/堆栈格式、ES/OpenSearch 配置与字段约定、runbook 目录与 case memory、知识工具/节点、配置表、路线图）与设计/计划文档。

**非目标**

- 不新增数据库表/迁移（case memory 复用 `incidents.report`；runbook 从磁盘读取）。
- 不做 runbook 上传/编辑 API、图谱调用链、跨语言调用分析。
- 不自动将反馈写回 case memory（后续 P7c）。

**反目标**

- 未配置新日志源时改变 `build_registry` 结果/既有测试行为。
- 适配器接受任意 DSL/查询字符串；凭据进入 URL、日志或错误消息。
- Runbook 读取穿越租户目录；知识工具输出未包裹/未脱敏；case 查询跨租户泄漏。
- 未配置知识服务时 `knowledge_analyst` 仍调用 LLM 或改变既有图脚本调用序列。
- 新语言解析失败抛异常（必须返回 `[]` 走 fallback）。

## 3. 约束

- 新 `.py` 文件头 `@File/@Time(2026-12-20)/@Author(Xiong Jie)/@Desc`；不新增运行时依赖。
- `ruff check .`、`mypy src`、`pytest` 全绿（CI 离线）。
- 文档内容视为不可信数据：知识证据工具输出包裹并 `redact`；`knowledge_analyst` 提示词明确忽略其中指令。
- 提交中文、只署本人、无协作者尾注；功能分支开发。

## 4. 关键决策

| 决策点 | 选定 | 备选与放弃理由 |
|---|---|---|
| Rust/C# 语法 | tree-sitter-language-pack 自带 `rust`/`c_sharp` grammar，AST 递归遍历，无需新依赖 | 逐语言单独包：安装复杂；正则提取：不可靠 |
| Rust 模块名 | 由文件路径去 `.rs` 后点分（与 Python/TS 一致）；`impl` 方法用目录模块 + 类型名 | 用 crate 路径解析 Cargo.toml：超出本轮范围 |
| C# 命名空间 | 优先 AST 命名空间，无声明回退路径模块名 | 强制要求 namespace：部分单文件脚本无 namespace |
| ES 查询构造 | 只读 `_search` JSON body；字段/索引白名单；响应解析后再 `apply_query` 精确过滤/排序/limit | 接受原生 DSL：注入面；仅服务端过滤：测试与映射差异大 |
| ES 聚合 | composite aggregation（多字段、确定性分页 size=100） | terms 嵌套：字段组合复杂；只支持单字段：工具支持 1~3 个 group_by |
| Runbook 存储 | 直接读取租户目录 Markdown，无 DB/迁移；按调用构建向量并排序 | 建表+持久化 embedding：需迁移与索引任务，本轮保持轻量；P7b 的向量化通过 `EmbeddingProvider` 实时计算 |
| 无 embedding provider 时 | 词项重叠打分回退，结果仍可用 | 直接失败：无 embedding 部署下知识工具不可用 |
| Case memory | 复用 `incidents.report` 历史，无新表；按租户/服务过滤后打分 | 新建 case 表：迁移与同步成本，数据已有 |
| 知识图节点 | 新增并行 `knowledge_analyst`；`GraphDeps.knowledge is None` 时直接跳过 | 合并进 code_analyst：职责混杂、提示词膨胀；强制启用：破坏既有测试与无知识库部署 |
| 提示词版本 | 在 `v20261219/` 增补 `knowledge_analyst.md`（不改现有提示词内容，保持 eval/golden 基线） | 升 v20261220：需复制/回归全部提示词与评测基线，无必要 |

## 5. 组件设计

### 5.1 Rust/C# 解析

- `languages.py`：
  ```python
  LANGUAGE_BY_EXT.update({".rs": "rust", ".cs": "csharp"})
  GRAMMAR_BY_LANGUAGE.update({"rust": "rust", "csharp": "c_sharp"})
  ```
- `symbols.py`：
  - `_RUST_SUFFIXES = (".rs",)`, `_CSHARP_SUFFIXES = (".cs",)`；`_clean_comment` 支持 `///`/`//!` 去除前缀。
  - `_extract_rust(source_bytes, tree, path)`：`module = _module_name(path, _RUST_SUFFIXES)`；
    - 遍历节点：
      - `struct_item` name → kind `struct`；
      - `enum_item` name → `class`；
      - `trait_item` name → `interface`；
      - `function_item` name（不在 impl 内）→ `function`（fqname module + name）；
      - `impl_item`：type_name 从 `type` 字段提取（`type_identifier`/泛型取首个 `type_identifier`；去 `&`/`*` 等）；遍历其 body 中的 `function_item` → `method`（fqname module + type_name + fn name）；`impl` 里嵌套块递归；
      - 其它节点递归。doc 用 `_preceding_doc`（anchor node）。
  - `_extract_csharp(source_bytes, tree, path)`：module = `_module_name(path, _CSHARP_SUFFIXES)`；遍历：
    - `namespace_declaration` / `file_scoped_namespace_declaration`：name 字段（`qualified_name`/`identifier` 文本）→ 以 `.` 分割加入 scope；
    - `class_declaration` → `class`、`interface_declaration` → `interface`、`struct_declaration` → `struct`、`enum_declaration` → `class`、`record_declaration` → `class`；有 name 时加入 scope 递归 body；
    - `method_declaration` → `method`；`constructor_declaration` → `constructor`；`destructor` 忽略；`local_function_statement` → 视作 `function`? 可递归遍历。
    - 命名空间栈为空时 fqname 前缀用 `module`；否则用命名空间（不含 module 避免重复路径？选择：若存在命名空间，fqname = namespace + scope + name；否则 module + scope + name）。
    - `doc` 用 `_preceding_doc`。
  - `extract_symbols` dispatch 增加 `rust`/`csharp`；仍受 `MAX_SYMBOLS_PER_FILE` 截断与异常兜底。
  - `_preceding_doc` 对 C# `attribute_list` 可能位于注释与声明之间；可跳过 `attribute_list` 向前找注释；实现 `_preceding_doc` 前若 sibling 是 `attribute_list` 跳过（通用，对 Java 注解可能也有益；保持现有行为不变仅增加跳过 attribute_list）。
- 堆栈：
  - `stacktrace/csharp.py`：`_CSHARP_FRAME = re.compile(r"^\s*at\s+(?P<symbol>[\w.`<>]+)\((?P<args>[^)]*)\)(?:\s+in\s+(?P<path>.+?):line\s+(?P<line>\d+))?")`；帧 `language="csharp"`，`symbol_hint=symbol`，`path_hint=path.strip() if path else None`，`line=int(line) if line else None`。
  - `stacktrace/rust.py`：编号帧正则 `^\s*\d+:\s+(?P<symbol>[A-Za-z_][\w:<>, ]*)$`（排除 `at ` 行等），下一非空行 `^\s*at\s+(?P<path>[^\s:]+\.rs):(?P<line>\d+)(?::(?P<col>\d+))?`；`raw = f"{line.strip()}\n{next.strip()}"`；无编号帧时匹配 `panicked at\s+(?P<path>[^\s:]+\.rs):(?P<line>\d+)(?::(?P<col>\d+))?` → `symbol_hint=None`。
  - `StackFrame.language` Literal 增加 `"rust","csharp"`；`default_registry` 注册 `RustParser()`、`CSharpParser()`。
  - `code_tools._FRAME_LANGUAGE_COMPAT`：`"rust": {"rust"}`, `"csharp": {"csharp"}`。

### 5.2 ES/OpenSearch 适配器（`sources/elasticsearch.py`）

```python
class ElasticsearchSource(LogSource):
    def __init__(self, base_url, *, name="elasticsearch", index="logs",
                 user=None, password=None, api_key=None, timeout=10.0,
                 max_range_hours=168, timestamp_field="@timestamp",
                 service_field="service", level_field="level",
                 message_field="message", client: httpx.AsyncClient | None = None): ...
```
- 校验 `base_url` http(s)；`index` 正则 `^[A-Za-z0-9_.*,-]{1,255}$`；字段名 `^[A-Za-z_@][A-Za-z0-9_.@-]*$`；非法抛 ValueError。
- `_url = f"{base}/{quote(index, safe='*,-_.')}/_search"`；`_health_url = f"{base}/_cluster/health"`。
- 认证 headers：`api_key` → `Authorization: ApiKey <key>`；否则 `user`/`password` → `Basic base64(user:password)`；只放入请求头，错误消息仅类型/状态码（绝不带响应体/凭据）。
- `_build_query(query)`：
  - filter list：
    - `{"range": {timestamp_field: {"gte": start.isoformat(), "lte": end.isoformat()}}}`；
    - services: `{"terms": {service_field: list(query.services)}}`；
    - levels: `{"terms": {level_field: normalized_levels}}`；
    - filters:
      - EQ: `{"term": {field: value}}`；NE: `{"bool": {"must_not": [{"term": {field: value}}]}}`；
      - CONTAINS: `{"wildcard": {field: {"value": f"*{escape_wildcard(value)}*", "case_insensitive": True}}}`；
      - PREFIX: `{"wildcard": {field: {"value": f"{escape_wildcard(value)}*", "case_insensitive": True}}}`；
      - IN: `{"terms": {field: list(value)}}`（非 list 抛 ValueError；空 list → `{"bool":{"must_not":[{"match_all":{}}]}}`? 用 `{"match_none": {}}`）；
      - RANGE: `{"range": {field: {"gte": low, "lte": high}}}`（非法抛 ValueError）；
      - 字段名经 `_validate_field`。
    - keywords: 每个 `{"wildcard": {message_field: {"value": f"*{escape_wildcard(kw)}*", "case_insensitive": True}}}`（大小写不敏感子串，对齐 DSL；若字段 text 类型可能需 keyword，文档说明）。
  - `query = {"bool": {"filter": filters}}`；`sort = [{timestamp_field: {"order": "asc"|"desc"}}]`；`size = query.limit`。
  - body `{"query": ..., "sort": ..., "size": ..., "track_total_hits": False}`。
- `search`：POST `_url` json body；`httpx.HTTPError/ValueError` → RuntimeError type only；非 2xx → `RuntimeError("elasticsearch query failed: HTTP {code}")`；`response.json()` malformed → RuntimeError；`hits.hits` 解析 `_source` dict：
  - id = hit `_id` 或 source `id`；ts = source[timestamp_field] 或 source `ts`/`timestamp`/`time`（ISO 字符串/数字 ms/s）；service/level/message/trace_id/span_id/host 取配置字段或常见别名；attrs = source 中除已知键（timestamp/service/level/message/trace_id/span_id/host/attrs, id）外字段 + source["attrs"] dict；raw = json.dumps(source, ensure_ascii=False)；返回 `apply_query(events, query)`。
- `aggregate`：body `{"size": 0, "query": query, "aggs": {"groups": {"composite": {"size": 100, "sources": [{f"g{i}": {"terms": {"field": field}}} ...]}}}}`；POST；解析 `aggregations.groups.buckets`：`key` dict `g0,g1` → 原字段名，`doc_count` int；按 count 降序；group_by 1..3 否则 ValueError；字段校验。
- `fields`：基础 FieldInfo 列表（ts、service、level、message、trace_id、host、attrs）；`health` GET `_health_url` 2xx → True；`aclose`。
- capabilities：search/aggregate/field_schema True, tail False, max_range_hours。
- Config 字段 + `build_registry` 注册 `elasticsearch`。

### 5.3 知识服务与工具

- config：`runbook_dir: str = "./runbooks"`、`knowledge_top_k: int = 5`。
- `src/logagent/knowledge/`：
  - `models.py`：`RunbookChunk`, `RunbookHit`, `CaseHit`（pydantic，score float）。
  - `chunker.py`：`chunk_markdown(path, tenant_id, text, *, max_chars=1200, max_lines=40) -> list[RunbookChunk]`：按 `^#{1,2} ` 标题切节（`#` 行作 title/heading）；每节按行追加不超过 `max_lines` 且不超过 `max_chars`，超限切新块（同一 heading，行号连续）；空白块跳过；`id=sha1(f"{path}:{start_line}") .hexdigest()[:12]`。
  - `runbooks.py`：`RunbookStore(settings, embedder=None)`；`_tenant_dir(tenant_id)` 校验租户名（`^[A-Za-z0-9._-]{1,64}$`）且 resolve 后位于根目录下，否则返回 None；`load_chunks(tenant_id)` 读取 `*.md` 排序、utf-8 errors replace，按相对路径（文件名）生成 chunk；`search(tenant_id, query, *, service=None, limit=5)`：
    - 合并查询文本 `f"{query} {service or ''}".strip()`；加载 chunks；空返回 []；
    - 若 embedder 非空：尝试 `embed([query_text])[0]` 与 `embed([chunk.content for chunk in chunks])`，余弦排序（维度不符/异常回退词项）；
    - 词项打分：`_tokens` 小写 `[a-z0-9_]+` 去重；score = 命中词数 / max(1,len(query_tokens))，保留 >0；排序 `(-score, path, start_line)` 截断 limit；命中构造 `RunbookHit(id, path, title, heading, start_line, end_line, score, excerpt=redact(content)[:1500])`。
  - `cases.py`：`search_cases(session, settings, *, tenant_id, query, service=None, limit=5, embedder=None) -> list[CaseHit]`：查询 `Incident` `tenant_id` 且 `report` 非空（可 service 过滤）；对每条从 report dict 取 `summary`、`hypotheses[].title/mechanism` 拼文本；embedding/词项打分同 runbook（向量按 provider 批量 embed 文本；失败回退词项）；`CaseHit(incident_id, title, service, score, summary=redact(summary)[:500], excerpt=redact(text)[:1500])`；排序截断。
  - `services.py`：`KnowledgeServices(settings, session_scope, embedder=None)`；`embedder = embedder if embedder is not None else build_embedding_provider(settings)`；`search_runbooks(tenant_id, query, service=None, limit=None)`（limit 默认 settings.knowledge_top_k，夹 1..10）；`search_cases(...)` 打开 session_scope；`build_knowledge_services(settings, *, session_scope_factory=None, embedder=None)`（默认 storage.db.session_scope）。
- `tools/knowledge_tools.py`：args models、handler、build_knowledge_tools；输出：
  - `runbook_search` 命中行：`[ev-id] runbook=<path>:<start_line> score=<score> <excerpt>`，`Evidence` `kind=KNOWLEDGE`, `source=path`, `locator=f"runbook:{path}:{start_line}"`, `excerpt`, `query=args.query`, `score`；header `命中 N 条 runbook（service=...）`；空命中 `ToolResult(ok=True, content="未找到匹配 runbook。")`；
  - `case_search`：`locator=f"case:{incident_id}"`, `source=service or "case"`, `excerpt=hit.excerpt`；`degraded=False`。
  - `ctx.knowledge is None` 返回 degraded reason `knowledge_not_configured`。
- `ToolContext`/`GraphDeps` 扩展；`nodes/knowledge_analyst.py`；`build.py` 扇出/回边列表包含 `knowledge_analyst`；`prompts/v20261219/knowledge_analyst.md`。
- 生产接线：`worker/main.py` `run_chat`、`worker/analysis.py` `_execute_graph`、`cli.py` `chat` 注入 `build_knowledge_services(settings, session_scope_factory=session_scope)`；worker 测试 router 需支持 `knowledge_analyst` 节点（无工具文本响应）。
- 测试：`tests/unit/test_knowledge.py`（chunker、runbook 租户隔离/向量/词项回退、case 租户隔离、工具输出包裹/脱敏/未配置降级）、`tests/graph/test_p7b_knowledge_graph.py`（默认 knowledge=None 不调 LLM；配置 knowledge 后并行产出 knowledge 证据、报告引用有效）、更新既有 worker 测试 router。

## 6. 验收标准

1. `pytest` 全绿（新增 Rust/C# 符号与堆栈、ES 源、知识模块与图测试）；`ruff check .`、`mypy src` 通过；既有 341 测试不回归。
2. Rust/C#：`detect_language` 映射；符号 fqname/kind/行号/签名/doc 断言；解析失败不抛异常；两种堆栈解析语言/符号/路径/行号/列与容错。
3. ES：请求 body（range/terms/wildcard/prefix/range/terms 聚合/sort/size）、headers（ApiKey/Basic）、响应解析、`apply_query` 精确过滤、聚合解析、health、窗口/标识符校验、错误脱敏、配置启用/默认关闭。
4. 知识：runbook 目录按租户隔离（非法 tenant/路径拒读）、章节切块行号、向量排序与词项回退、`hash` provider 集成、case memory 仅本租户且有 report、工具 `<untrusted_knowledge_data>` 包裹/脱敏/evidence kind=knowledge/未配置降级、图节点知识证据进入报告且无悬空引用。
5. 生产接线不破坏无知识库环境：`GraphDeps.knowledge is None` 时 `knowledge_analyst` 不发 LLM 请求；现有图/worker 测试更新后全绿。
6. README 更新 P7b 章节、配置表、支持语言与堆栈格式、ES/OpenSearch 字段约定、runbook 目录/case memory 说明、路线图。

## 7. 留给实施者的决定

- Rust/C# tree-sitter 节点类型的细节适配（不同 grammar 版本可能字段名略有差异，以实际安装版本为准）。
- ES `wildcard` 字段映射说明与 mock 响应构造。
- Runbook 切块/打分细节与 `knowledge_analyst` 提示词措辞。
- worker 测试中 knowledge_analyst 脚本响应的补充方式。
