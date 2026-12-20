# P7b 语言扩展、ES/OpenSearch 与知识检索 Implementation Plan

**Goal:** 新增 Rust/C# 符号与堆栈解析、ES/OpenSearch 日志源适配器、向量化 runbook/case memory 知识与 `knowledge_analyst` 并行取证节点。

**Spec:** `docs/superpowers/specs/2026-12-20-p7b-langs-es-knowledge-design.md`（冲突以 spec 为准）。

## Global Constraints

- 新 `.py` 文件头 `@File/@Time(2026-12-20)/@Author(Xiong Jie)/@Desc`；不新增依赖。
- 适配器只读/白名单/脱敏；知识内容不可信包裹；跨租户隔离；`ruff check .`、`mypy src`、`pytest` 全绿。
- 提交中文、只署本人、无协作者尾注；功能分支开发。

---

### Task 1: Rust / C# 语言与堆栈解析

**Files:**
- Modify: `src/logagent/models/code.py`、`src/logagent/repos/indexer/languages.py`、`src/logagent/repos/indexer/symbols.py`、`src/logagent/repos/stacktrace/__init__.py`、`src/logagent/repos/stacktrace/registry.py`、`src/logagent/tools/code_tools.py`
- Create: `src/logagent/repos/stacktrace/rust.py`、`src/logagent/repos/stacktrace/csharp.py`
- Test: `tests/unit/test_p7b_languages.py`（或追加到 test_code_symbols/test_stacktrace）

**Steps:**
- [x] languages 映射 `.rs/.cs` + grammar；StackFrame language 增加 rust/csharp；code_tools 语言兼容映射。
- [x] symbols：`_extract_rust`（struct/trait/enum/function/impl 方法、模块路径、doc）、`_extract_csharp`（namespace/class/interface/struct/enum/record/方法/构造、命名空间回退、嵌套作用域）；`_preceding_doc` 跳过 attribute_list；`extract_symbols` 分派。
- [x] stacktrace：RustParser（编号帧 + panicked 行回退）、CSharpParser（`at ... in file.cs:line N`）；registry 默认注册并导出。
- [x] 测试：Rust/C# 符号 fqname/kind/行号/签名/doc、未知/损坏源码不抛；Rust/C# 堆栈解析字段与兜底；`resolve_stacktrace` 语言兼容可用。
- [x] 验证：定向 pytest + ruff + mypy。

### Task 2: ES/OpenSearch 日志源

**Files:**
- Create: `src/logagent/sources/elasticsearch.py`
- Modify: `src/logagent/config.py`、`src/logagent/sources/__init__.py`
- Test: `tests/unit/test_elasticsearch_source.py`

**Steps:**
- [x] config 字段（url/index/user/password/api_key/timeout/max_range/字段配置）；`build_registry` 条件注册。
- [x] 实现标识符校验、认证头、`_build_query`（range/terms/term/wildcard/prefix/range/keywords）、`search` 解析 `_source` + `apply_query`、`aggregate` composite、`fields`、`health`、错误脱敏、窗口上限。
- [x] 测试：responses/headers/body 断言、解析/过滤/排序/limit、聚合、认证两种方式、健康、非法配置/窗口/错误脱敏、默认不启用。
- [x] 验证：定向 pytest + ruff + mypy。

### Task 3: 知识服务、工具与 knowledge_analyst

**Files:**
- Create: `src/logagent/knowledge/{__init__,models,chunker,runbooks,cases,services}.py`、`src/logagent/tools/knowledge_tools.py`、`src/logagent/graph/nodes/knowledge_analyst.py`、`src/logagent/prompts/v20261219/knowledge_analyst.md`
- Modify: `src/logagent/config.py`、`src/logagent/tools/base.py`、`src/logagent/graph/deps.py`、`src/logagent/graph/nodes/__init__.py`、`src/logagent/graph/build.py`、`src/logagent/worker/main.py`、`src/logagent/worker/analysis.py`、`src/logagent/cli.py`
- Test: `tests/unit/test_knowledge.py`、`tests/graph/test_p7b_knowledge_graph.py`；更新 `tests/unit/test_incident_analysis.py` router

**Steps:**
- [x] config `runbook_dir`、`knowledge_top_k`。
- [x] knowledge 模块：chunker、runbook store（租户目录安全、向量+词项回退）、case search（incidents.report、租户/服务过滤）、KnowledgeServices/Builder。
- [x] knowledge_tools：args、执行、`<untrusted_knowledge_data>`、Evidence(kind=knowledge)、未配置降级、无命中。
- [x] ToolContext.knowledge、GraphDeps.knowledge/knowledge_tool_registry、knowledge_analyst 节点与提示词、build 扇出/回边加入 knowledge_analyst。
- [x] 生产接线（worker/analysis/cli）；worker 测试 router 支持知识节点文本响应（无工具）。
- [x] 测试：chunker/隔离/vector+词项/工具/图节点证据合并/默认跳过不调 LLM。
- [x] 验证：定向 pytest + ruff + mypy。

### Task 4: README 与最终验收

**Files:**
- Modify: `README.md`
- Test: 全量

**Steps:**
- [x] README：支持语言/堆栈格式、ES/OpenSearch 配置与字段约定、runbook 目录/case memory、知识工具与节点、配置表、路线图（P7b 完成 / P7c 后续）。
- [x] 全量 `pytest`、`ruff check .`、`mypy src`；提交并合并回 `main`。
