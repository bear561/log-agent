# P7c 语言扩展、Runbook 管理 API、反馈写回 Case Memory 与多 Agent 协作优化 Implementation Plan

**Goal:** 新增 PHP/Ruby 符号与堆栈解析、runbook 管理 API、反馈写回 case memory 与多 Agent 协作优化。

**Spec:** `docs/superpowers/specs/2026-12-21-p7c-langs-runbook-feedback-collab-design.md`（冲突以 spec 为准）。

## Global Constraints

- 新 `.py` 文件头 `@File/@Time(2026-12-21)/@Author(Xiong Jie)/@Desc`；不新增依赖。
- 路径白名单/租户隔离/原子写/审计；知识输出不可信包裹与脱敏；case memory 跨租户隔离；`ruff check .`、`mypy src`、`pytest` 全绿。
- 提交中文、只署本人、无协作者尾注；功能分支开发后合并回 `main`。

---

### Task 1: PHP / Ruby 语言与堆栈解析

**Files:**
- Modify: `src/logagent/models/code.py`、`src/logagent/repos/indexer/languages.py`、`src/logagent/repos/indexer/symbols.py`、`src/logagent/repos/stacktrace/__init__.py`、`src/logagent/repos/stacktrace/registry.py`、`src/logagent/tools/code_tools.py`
- Create: `src/logagent/repos/stacktrace/php.py`、`src/logagent/repos/stacktrace/ruby.py`
- Test: `tests/unit/test_p7c_languages.py`

**Steps:**
- [ ] languages 增加 `.php/.rb` 与 grammar；StackFrame language Literal 增加 `php`/`ruby`；code_tools 兼容映射。
- [ ] symbols：`_clean_comment` 支持 `#`；`_extract_php`（namespace/class/interface/trait/enum/method/function、命名空间回退、docblock）；`_extract_ruby`（module/class/method/singleton_method、作用域链、注释）；`extract_symbols` 分派。
- [ ] stacktrace：`PhpParser`（`#N path(line): ...` + fatal 回退）、`RubyParser`（`path:line:in \`method'`，可带 `from` 与 `block ... in` 清理）；registry/init 导出注册。
- [ ] 测试：语言检测/grammar、符号 fqname/kind/行号/签名/doc、损坏源码不抛、PHP/Ruby 堆栈字段与容错。
- [ ] 验证：定向 pytest + ruff + mypy。

### Task 2: Runbook 管理 API

**Files:**
- Modify: `src/logagent/config.py`、`src/logagent/knowledge/models.py`、`src/logagent/knowledge/runbooks.py`、`src/logagent/api/app.py`
- Create: `src/logagent/api/routes/knowledge.py`
- Test: `tests/unit/test_api_knowledge_runbooks.py`

**Steps:**
- [ ] config `runbook_max_bytes: int = 262_144`；models `RunbookDocument`。
- [ ] RunbookStore：`_validate_name`、`_tenant_dir_for_write`、`list_documents`、`read_document`、`write_document`（原子写/符号链接拒绝/根目录校验）、`delete_document`。
- [ ] routes/knowledge：GET 列表、GET 详情、PUT 写入（校验名称/空白/大小，审计 created/updated）、DELETE（审计 deleted），错误码 400/404/413；app.py 挂载。
- [ ] 测试：CRUD、租户隔离、路径/名称非法、空内容/超限、符号链接拒绝、审计、覆盖更新、404。
- [ ] 验证：定向 pytest + ruff + mypy。

### Task 3: 反馈写回 Case Memory

**Files:**
- Modify: `src/logagent/storage/models.py`、`src/logagent/knowledge/models.py`、`src/logagent/knowledge/cases.py`、`src/logagent/tools/knowledge_tools.py`、`src/logagent/api/routes/incidents.py`
- Create: `src/logagent/knowledge/feedback.py`、`migrations/versions/0006_knowledge_cases.py`
- Test: `tests/unit/test_p7c_case_feedback.py`

**Steps:**
- [ ] storage `KnowledgeCase` + migration 0006（唯一约束 tenant/incident、索引 tenant/status、FK CASCADE）。
- [ ] knowledge/feedback：`apply_feedback_to_case_memory`（correct/partial → active 提取 summary/root_cause/resolution；wrong → rejected；脱敏截断）。
- [ ] api/incidents feedback：调用写回、响应与审计增加 `case_memory`。
- [ ] knowledge/cases：合并 active 人工案例与未反馈历史事故，排除 rejected/已人工覆盖事故；`CaseHit` 增加 rating/curated；工具输出附 rating。
- [ ] 测试：写回/检索/脱敏/wrong 抑制/租户隔离/API 响应审计/未反馈历史兼容。
- [ ] 验证：定向 pytest + ruff + mypy。

### Task 4: 多 Agent 协作优化

**Files:**
- Modify: `src/logagent/graph/nodes/common.py`、`src/logagent/graph/nodes/log_analyst.py`、`src/logagent/graph/nodes/code_analyst.py`、`src/logagent/graph/nodes/knowledge_analyst.py`、`src/logagent/graph/nodes/analyst.py`、`src/logagent/graph/build.py`
- Test: `tests/graph/test_p7c_collab_graph.py`

**Steps:**
- [ ] `analyst_shared_context`（verification_hints / existing_evidence / previous_hypotheses）并合入三个分析员上下文。
- [ ] `select_analysts_for_retry`：可用分析员 + 证据缺口 + hint 关键词调度，空集回退；`after_verify` 使用。
- [ ] `run_react_analyst` 循环内相同工具调用去重（复用结果、不重复计数/执行、事件 `cached=true`）。
- [ ] 测试：调度选择、验证回边仅重跑相关分析员、共享上下文可见、重复调用去重且预算只记一次。
- [ ] 验证：定向 pytest + ruff + mypy。

### Task 5: README 与最终验收

**Files:**
- Modify: `README.md`、`docs/superpowers/plans/2026-12-21-p7c-langs-runbook-feedback-collab.md`、`docs/superpowers/specs/2026-12-21-p7c-langs-runbook-feedback-collab-design.md`
- Test: 全量

**Steps:**
- [ ] README：顶部阶段、配置表 `runbook_max_bytes`、P7c 章节（PHP/Ruby、runbook API、反馈写回、协作优化）、HTTP API 表、项目结构、路线图。
- [ ] 勾选计划任务；全量 `pytest`、`ruff check .`、`mypy src`；提交并合并回 `main`。
