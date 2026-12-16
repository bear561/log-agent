# P3a 结构化代码情报 设计文档

> 日期：2026-12-15
> 状态：独立施工评审已完成，全部问题已落定，已批准（2026-12-16）；实施计划见 `docs/superpowers/plans/2026-12-16-p3a-code-intelligence.md`
> 上游基线：`plan.md` §3（代码感知根因分析）、§11 P3 里程碑
> 决策记录：P3 拆分为 P3a / P3b（方案 B，用户 2026-12-15 确认）。P3a 只做结构化代码情报，不依赖任何 embedding 设施；P3b 再补 pgvector + 本地 embedding + RRF 混合检索。

## 1. 意图与背景

P0~P2 已完成：基座（FastAPI + Postgres + Redis + Arq + 可观测性）、LangGraph 对话排查核心、告警闭环。系统的核心主张是"根因判断必须结合代码库"，而代码关联的前提是 P3 的代码情报能力。

P3a 交付后，系统能够：维护"服务 → 仓库 → 部署 commit"的服务目录；按 commit 拉取并索引代码（tree-sitter 符号 + 切块 + 全文检索）；把四种语言的堆栈解析到部署版本的具体符号与行号；向 Agent 提供一组只读代码工具。这满足 P3 验收的核心项——"给定堆栈能定位到正确符号与部署 commit"，并为 P4 的 code_analyst 子图备好全部工具。

## 2. 目标 / 非目标 / 反目标

**目标**

1. 服务目录：YAML 文件 + DB 存储 + 同步 API，含部署 commit 记录（手工维护 + API 更新）。
2. RepoConnector：通用 Git 为核心，GitHub / GitLab 作为托管变体（凭据/URL 处理 + 托管 API 元数据增强），契约测试覆盖三种实现。
3. bare 仓库缓存：按 repo 缓存，fetch 指定 commit，只读。
4. 代码索引管线：语言检测 → tree-sitter 符号提取 → 符号级切块 → Postgres 存储 + FTS；按 commit 索引，异步 Arq 任务，按需触发，保留最近 N 个 commit。
5. 混合检索的"全文一半"：Postgres tsvector（simple 配置）检索；为 P3b 的向量融合预留接口与数据模型。
6. 堆栈解析器注册表：Java / Python / Go / Node 四种内置格式，识别不了时降级为关键词检索。
7. 八个代码工具（plan.md §3.4 全表）：resolve_stacktrace、code_search、symbol_lookup、read_code、recent_changes、blame、owners、related_tests。
8. 多语言降级：未支持语言 / 解析失败 → 固定 token 窗口切块，仍可检索。
9. 检索 recall 基线：在 fixture 语料上测 code_search recall@10 并记录数值（P3b 对比改进）。
10. 管理 API + CLI + 审计 + Prometheus 指标 + smoke_p3 脚本。
11. 日志源路由接入服务目录（设计决定：评审 Q6。plan.md §3.1 明确"与日志源的映射决定 log_analyst 查哪个源"，现有 `SourceRegistry.resolve()` 注释已预留 P3 接入）：给定 service 且目录有 `log_sources` 时只路由到声明的源；无目录条目/未声明时保持现状（全部已注册源为候选），不改变无目录租户的行为。

**非目标（明确不做）**

- embedding / pgvector / RRF / reranker → P3b（compose 保持 `postgres:16`，迁移不引入 vector 列）。
- code_analyst 子图、并行取证、假设生成 → P4。P3a 不改现有图拓扑；工具注册进 ToolRegistry 即可。
- 部署 commit 自动解析链（发布 Webhook → K8s 注解 → CI 变量）→ P3a 只做目录手工值 + API 更新；`ChangeEvent` 表已存在，自动接入后续阶段。
- ClickHouse/SLS 日志源、Drain3 聚类、日报 → 各自里程碑。
- 代码写入、执行仓库内代码/脚本、任意 shell → 永久反目标。

**反目标（做成这样算失败）**

- 堆栈定位到 HEAD 而非部署 commit，且未标注版本错位。
- 索引/检索工具把仓库 token 泄漏进日志、审计、错误消息或 LLM 可见内容。
- 未支持语言直接报错而不是降级切块。
- 跨租户能读到别人的仓库/索引/目录。

## 3. 约束（沿用仓库既有约定）

- 每个 `.py` 文件带 `@File/@Time/@Author/@Desc` 头；新文件 `@Time` 用 `2026-12-15`。
- Python 3.11；行宽 100；公开函数类型标注；`ruff check .`、`mypy src` 通过。
- 时间一律 UTC（`ensure_utc`/`parse_time`/`utcnow`）。
- 所有业务表带 `tenant_id`，查询强制过滤，跨租户 404。
- 结构变更走 Alembic（新增 `0003_code_intel`）。
- CI 测试只依赖 SQLite 内存库、fakeredis、respx + 本地临时 git fixture 仓库（git CLI 是 CI 标准工具）；Postgres 专属能力（FTS）由 smoke_p3 脚本在 Docker 环境验证。
- 日志、代码内容、webhook 注解均为不可信数据：工具输出包裹、不拼接 SQL/命令、注释中的提示注入不改变行为。
- 新增运行时依赖仅限：`tree-sitter`、`tree-sitter-language-pack`、`pyyaml`。git 操作用 subprocess 调 git CLI，不引入 GitPython/dulwich。

## 4. 方案取舍（Approaches）

**阶段切分**（已与用户确认）：A 一次做完 P3 / **B 拆 P3a+P3b（选定）** / C 最小纵切。B 的理由：embedding 设施不确定，结构化部分独立满足核心验收，每段可独立合并。

**P3a 内部关键选型**（设计决定，供评审推翻）：

| 决策点 | 选定 | 备选与放弃理由 |
|---|---|---|
| Git 访问 | subprocess 调 git CLI（bare clone/fetch/log/blame/diff） | GitPython/dulwich：新增重依赖，Windows 兼容成本；CLI 足够且行为可预期 |
| 语法解析 | `tree-sitter-language-pack`（一个 wheel 内置四语言 grammar） | 每语言单独包：Windows 上多个编译依赖，安装脆弱 |
| 托管平台 | 通用 Git 连接器承载全部 fetch/读操作；GitHub/GitLab 变体只加托管 API 元数据（commit 关联 PR） | 三套独立实现：重复劳动；bare clone + token 对三家都可用 |
| FTS 可测性 | `CodeSearch` 协议 + 两实现：Postgres tsvector / SQLite LIKE 降级（按 dialect 选择） | 只写 Postgres FTS：CI 无法覆盖检索路径；testcontainers：违反既有测试约束 |
| 凭据存储 | repo 记录存 `credential_env`（环境变量名），token 不落库 | token 存 DB：P3a 没有密钥加密设施，落库即明文；Vault/K8s Secret 是 P6 项 |
| 索引触发 | 管理 API 显式触发 + resolve_stacktrace 发现未索引时异步 enqueue 并立即降级返回 | 同步等待索引：阻塞工具调用，违反预算守卫 |

## 5. 组件设计

### 5.1 服务目录（`src/logagent/catalog/`）

- `models.py`：Pydantic `ServiceEntry`（service、team、repos[]、log_sources[]、deploys{env: {commit, deployed_at, by}}、runbook、owners），字段对齐 plan.md §3.1 的 YAML。
- `loader.py`：从 `catalog_dir/<tenant>/*.yaml`（按租户子目录）加载校验；非法条目报具体文件与字段错误，不半批入库。**（设计决定：评审 Q3。全局单目录会让两个租户同步同一目录时互相覆盖/inactive 对方的服务，违反租户隔离反目标；按租户子目录最简单且隔离天然成立。）**
- `sync.py`：只加载调用方租户的子目录；YAML → DB upsert（按 tenant + service 名），删除 YAML 中已移除的服务时标记 inactive 而非物理删除（inactive 判定仅限本租户）。
- **目录与 repos 表的关联（设计决定：评审 Q1）**：YAML 是事实来源。`repos[]` 条目沿用 plan.md §3.1 基线字段（provider/project/path_prefix/language），sync 时按自然键 `(tenant, provider, project)` 自动 upsert `repos` 表行；`POST /v1/repos` 是无目录时的手工注册入口，两者写同一张表。服务 → 仓库 → 部署 commit → 索引的 join 路径全部经由此自然键。
- `deploy_resolver.py`：`resolve_deploy(tenant, service, env="prod") -> DeployRef | None`；P3a 只读目录值。返回 None 时调用方必须走 `code_degraded` 降级。
- DB：`services` 表（tenant_id、name 唯一、entry JSONB、is_active、时间戳）。deploys 存 JSONB，更新走 API 单字段合并。

### 5.2 RepoConnector 与 bare 缓存（`src/logagent/repos/`）

- `base.py`：`RepoConnector` 协议，能力声明风格对齐 `sources/base.py`：
  - `capabilities() -> RepoCapabilities`（fetch/read/blame/log/diff/hosted_meta）
  - `ensure_commit(repo_ref, commit) -> Path`（返回 bare 仓库路径，内部 fetch）
  - `read_file(repo_ref, commit, path, start, end) -> str`
  - `list_tree(repo_ref, commit) -> list[FileEntry]`
  - `log(repo_ref, commit, since, until, paths) -> list[CommitInfo]`
  - `diff(repo_ref, old, new) -> list[FileDiff]`
  - `blame(repo_ref, commit, path, lines) -> list[BlameLine]`
  - `hosted_meta(commit) -> HostedMeta | None`（仅托管变体；通用 Git 返回 None，能力缺失降级）
- `generic_git.py`：subprocess 实现。bare 缓存目录 `settings.repo_cache_dir/<tenant>/<repo_id>.git`；`git fetch origin <commit>` 失败时回退 fetch 全量再校验 commit 存在。所有 git 调用：超时、`--no-optional-locks`、禁用交互（`GIT_TERMINAL_PROMPT=0`）、token 经 URL 注入但**任何日志/异常消息先做 token 脱敏**。
- `github.py` / `gitlab.py`：继承通用 Git，`hosted_meta` 用 httpx 调托管 API（commit → 关联 PR），respx 测试。API 失败降级为 None，不阻塞。
- `registry.py`：按 repo 记录的 provider 构造连接器；repo 记录存 DB `repos` 表（tenant_id、name、provider、url、credential_env、path_prefix、default_language）。
- 路径安全：`read_file`/`list_tree` 拒绝绝对路径与 `..` 穿越；只读，永不 checkout 工作区执行内容。

### 5.3 索引管线（`src/logagent/repos/indexer/`）

```
index_repo_commit(tenant, repo_id, commit)   # Arq 任务
  → ensure_commit（bare fetch）
  → list_tree → 语言检测（扩展名映射；四种主语言 + 其余降级）
  → symbols.py：tree-sitter 提取 包/类/函数/方法/签名/行范围/注释首行
  → chunker.py：符号级切块（含 import/注解上下文）；超长符号二次切分；
     未支持语言/解析失败 → 固定 token 窗口切块（带重叠），标记 chunk_kind="fallback"
  → 入库：code_symbols + code_chunks（先删该 repo@commit 旧数据，幂等重跑）
  → repo_commits 状态更新：pending → indexing → ready / failed（error 脱敏）
  → 保留策略：每 repo 按 indexed_at 倒序保留最近 N 个 ready commit
     （settings.code_index_keep_commits，默认 5）；**被任一服务目录 deploys
     （任意环境）引用的 commit 一律豁免清理**（设计决定：评审 Q2。
     否则新索引会把仍在部署的旧 prod commit 挤掉，resolve_stacktrace
     对最核心场景永久降级，直接违反版本对齐反目标）
```

- `code_symbols` 表：tenant_id、repo_id、commit、path、symbol（fqname）、kind、language、start_line、end_line、signature、doc。
- `code_chunks` 表：tenant_id、repo_id、commit、path、symbol、language、start_line、end_line、chunk_kind（symbol/fallback）、content（脱敏后）、content_tsv（Postgres 生成列 `to_tsvector('simple', content)` + GIN 索引，仅 postgres dialect 建）。
- 切块上限：单块 ≤ 80 行（对齐工具 excerpt 上限）；单文件符号数/块数上限防超大文件撑爆索引（超限截断并标记）。
- 入库前跑现有 `redact` 脱敏。
- 索引失败不重试超过 Arq max_tries；failed 状态可被 API 重新触发。

### 5.4 检索（`src/logagent/repos/indexer/search.py`）

- `CodeSearch` 协议：`search(tenant, query, *, repo_id?, commit?, language?, limit≤10) -> list[ChunkHit]`（hit 含 chunk 字段 + score）。
- Postgres 实现：`plainto_tsquery('simple', …)` + ts_rank，租户/commit 过滤。
- SQLite 实现（测试用）：分词 LIKE AND 匹配 + 简单词频打分；接口语义一致，契约测试跑同一组断言。
- `build_code_search(settings/session)` 按 dialect 选实现。
- **默认 commit 范围（设计决定：评审 Q5，依据 plan.md "代码检索永远针对实际部署的 commit"）**：省略 repo/commit 参数时，只检索服务目录 deploys 引用的 commit（全部环境），同一 `(repo, path, symbol)` 跨版本去重、优先保留 prod 部署版本；显式传 repo+commit 可覆盖。目录无任何部署记录时返回带 `degraded` 标记的结果说明，**不静默回退到 HEAD/最新索引**。recall@10 基线按此语义测。
- P3b 扩展点：协议不变，新增向量实现与 RRF 融合层；`code_chunks` 主键设计允许外挂 embedding 表。

### 5.5 堆栈解析（`src/logagent/repos/stacktrace/`）

- `registry.py`：解析器注册表，`parse(text) -> list[StackFrame]`（path_hint、symbol_hint、line、language、raw）。按语言特征探测，逐个尝试，全部失败返回空列表（调用方降级关键词检索）。
- 内置：`java.py`（`at pkg.Class.method(File.java:123)`）、`python.py`（traceback `File "…", line N, in func`）、`go.py`（panic goroutine 栈 `pkg.func(...)\n\t/path:line`）、`node.py`（`at fn (file.ts:line:col)`）。
- 帧数上限 20（plan.md §3.4）。
- 解析结果是"提示"不是证据：必须经符号索引在**部署 commit** 上命中才成为强证据；文件/行号对不上时标注 `version_mismatch`。

### 5.6 代码工具（`src/logagent/tools/code_tools.py`）

八个工具全部注册进现有 `ToolRegistry`，参数 Pydantic 白名单校验，输出统一 `Evidence(kind="code", locator="repo@sha:path:line")`，内容按不可信数据包裹（沿用现有工具约定）。

| 工具 | 实现要点 | 硬限制 |
|---|---|---|
| resolve_stacktrace | 解析帧 → deploy_resolver 取 commit → 符号索引匹配 path+line → 读源码片段；未索引 commit → enqueue 索引 + 返回 degraded；无部署 commit → code_degraded。**帧 → 仓库路由（设计决定：评审 Q1）**：在该服务的 repos 中先按 path_prefix + language 匹配，匹配不唯一/不中时逐仓库尝试（上限 3 个），全部未命中则该帧降级关键词检索 | ≤20 帧 |
| code_search | CodeSearch.search | TopK ≤10，片段 ≤80 行 |
| symbol_lookup | code_symbols 精确 fqname 查询；引用/调用方用 bare 仓库 grep 启发式 | 需精确符号名 |
| read_code | connector.read_file，校验 commit 归属 | ≤200 行，路径穿越拒绝 |
| recent_changes | connector.log + diff；托管变体附 PR 元数据 | 时间窗强制上限 |
| blame | connector.blame | 只读 |
| owners | 解析 CODEOWNERS（bare 仓库内），回退目录 owners 字段 | — |
| related_tests | 启发式：符号名/路径匹配 test 文件 | 供人工验证 |

- `ToolContext` 扩展：新增可选 `code: CodeServices | None`（聚合 catalog resolver、connector registry、code search、索引 enqueue 回调）。为 None 时所有代码工具返回"代码情报未配置"的降级 ToolResult。
- **聊天图接线（用户 2026-12-15 拍板：评审 Q4）**：P3a **不**把代码工具接入现有聊天图的 LLM。工具本体交付后仅供测试、CLI 与 smoke 使用；`GraphDeps.tool_registry()` 保持只含日志工具，聊天行为零变化。P4 的 code_analyst 子图统一接线（届时再改提示词、接 DB session/Arq enqueue、补回归）。
- 降级规则（对齐 plan.md §2.4/§3.5）：无部署 commit / 索引未就绪 / 版本不匹配 → 结果带 `degraded` 标记与原因，禁止编造代码位置。

### 5.7 API / CLI / Worker / 配置

- 路由（全部租户隔离 + 审计，风格沿用现有 routes）：
  - `GET /v1/catalog/services`、`POST /v1/catalog/sync`（从 YAML 目录同步）
  - `PUT /v1/catalog/services/{name}/deploys/{env}`（更新部署 commit）
  - `GET/POST /v1/repos`（注册/列出；响应永不回显 token，credential_env 只存变量名）
  - `POST /v1/repos/{id}/index`（body: commit）→ 202 + 索引状态；`GET /v1/repos/{id}/index/{commit}` 查状态
- CLI（typer 子命令）：`logagent catalog sync`、`logagent index-repo <repo> <commit>`、`logagent resolve-stack <file>`（调试/ smoke 用）。
- Worker：`functions` 增加 `index_repo_commit`；与 run_chat 共用 WorkerSettings。
- Settings 新增：`repo_cache_dir`、`catalog_dir`、`code_index_keep_commits=5`、`code_index_timeout_seconds=300`、`git_timeout_seconds=60`、`code_search_max_limit=10`、`stacktrace_max_frames=20`。
- 指标（现有 metrics 模块）：索引任务数/时长/失败数、索引新鲜度（ready commit 的 indexed_at 年龄）、检索延迟、堆栈解析命中率。
- 迁移 `0003_code_intel`：services、repos、repo_commits、code_symbols、code_chunks（tsvector 生成列与 GIN 索引用 postgres dialect 条件创建）。

## 6. 验收标准（P3a）

1. 四种语言各给一段真实格式堆栈 + fixture 仓库 + 目录部署记录，resolve_stacktrace 定位到正确符号与部署 commit；版本错位/未索引/无 commit 三种降级路径各有测试。
2. fixture 语料上 code_search recall@10 基线数值测出并记录（smoke_p3 输出；FTS 路径在 Docker Postgres 上验证）。
3. 未支持语言文件走 fallback 切块且可检索；tree-sitter 解析失败同样降级。
4. 三种连接器通过同一套契约测试（本地 fixture git 仓库 + respx mock 托管 API）。
5. 跨租户访问仓库/索引/目录一律 404；token 不出现在任何日志/审计/错误/工具输出（有专项测试）。
6. `ruff check .`、`mypy src`、`pytest` 全绿；`scripts/smoke_p3.py` 在 Docker 环境通过。
7. 重复索引同一 commit 幂等；保留策略清理旧 commit 正确。

## 7. 留给实施者的决定

- git CLI 调用的具体封装（asyncio.to_thread vs create_subprocess_exec）、token 注入方式（URL vs http.extraHeader），以满足"不泄漏"为准。
- 符号提取各语言 tree-sitter query 的具体写法、fallback 切块的窗口/重叠参数。
- SQLite LIKE 检索的分词与打分细节（语义对齐契约测试即可）。
- recall 基线 fixture 语料的构造规模（建议 ≥3 仓库 × 4 语言、含已知根因文件的查询集 ≥20 条）。
- 表索引细节、API 响应模型字段命名（对齐现有 routes 风格）。