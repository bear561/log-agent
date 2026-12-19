# P3b 向量检索与 RRF 混合检索 设计文档

> 日期：2026-12-19
> 状态：已确认，随实施主线推进；实施计划见 `docs/superpowers/plans/2026-12-19-p3b-hybrid-retrieval.md`
> 上游基线：`plan.md` §3.3/§3.5/§11 P3、P3a spec `docs/superpowers/specs/2026-12-15-p3a-code-intelligence-design.md` §5.3/§5.4/§7
> 前置：P3a 已完成——按部署 commit 的符号/切块存储、Postgres tsvector 全文检索、8 个只读代码工具、recall@10 = 24/24 基线

## 1. 意图与背景

P3a 交付了"按部署 commit 的结构化代码情报 + 全文检索"。plan.md 的代码感知设计明确要求
**混合检索：pgvector 语义 + 全文关键词，RRF 融合，再本地 reranker（bge-reranker）重排**，
同时约束"代码不进云端 embedding：默认本地 TEI/vLLM 跑 bge-m3；只有少量源码片段会发给 LLM"。

P3b 的目标是在不改动 `CodeSearch` 协议、不破坏 P3a 全文检索行为的前提下，为检索补齐向量一侧：

- 索引管线在切块入库后生成 embedding（可配置 provider；默认关闭，保持 FTS-only 行为）；
- Postgres 使用 pgvector 存向量并做余弦检索；SQLite 测试路径做等价内存余弦实现；
- 新增 `HybridCodeSearch`：FTS 与向量两路候选经 RRF 融合，可选 reranker 重排；
- 任一可选组件缺失/失败都走显式降级（FTS 兜底 + `degraded`/`reason`），不阻断代码定位。

## 2. 目标 / 非目标 / 反目标

**目标**

1. 可插拔 `EmbeddingProvider`：`none`（默认）/ `openai_compatible`（TEI、vLLM、OpenAI 等兼容 `/embeddings`）/ `hash`（确定性词袋特征哈希，仅测试、冒烟与离线演示）。
2. `code_embeddings` 表（迁移 `0004_code_embeddings`，Postgres 列类型为 pgvector `vector`）；`repo_commits.embedded_count` 暴露嵌入覆盖数。
3. 索引管线按 batch 生成 embedding；embedding 失败/超时不影响 FTS 索引成功（`status=ready`、`embedded_count=0`），指标与日志留痕。
4. 向量检索：Postgres 用 `embedding <=> CAST(:qvec AS vector)` 精确余弦检索；SQLite 用 Python 余弦实现，语义一致。
5. `HybridCodeSearch`：FTS 候选 + 向量候选 → RRF(k=60) 融合 → 可选 reranker（TEI/Cohere 风格 `/rerank`）重排 → 沿用 P3a 的部署 commit 范围、prod 优先去重、租户隔离与 limit 上限。
6. 降级矩阵明确且可测：embedding 未配置（FTS-only，不降级）、query embedding 失败、作用域内无 embedding、reranker 失败。
7. docker-compose 切换为 `pgvector/pgvector:pg16`；`scripts/smoke_p3b.py` 在 Docker Postgres 上验证 pgvector 列、向量查询、RRF 混合路径与 recall 基线。
8. 文档、配置示例、指标、README 同步更新。

**非目标（明确不做）**

- 远端/云端 embedding 托管接入与密钥管理（密钥仍走环境变量；Vault/K8s Secret 是 P6）。
- ANN 索引（HNSW/IVFFlat）：P3b 默认精确扫描（按 tenant/repo/commit/model 过滤后 ≤ 单 commit 切块数）；HNSW 留作容量优化。
- 重排模型服务部署（只提供 HTTP 客户端与配置）。
- `code_analyst` 子图、聊天图接线、提示词改动 → P4。
- 跨语言语义评测集/门禁 → P5；P3b 只记录混合检索 recall 并保留 P3a FTS 基线。
- 自动回填历史 commit 的 embedding（未嵌入的旧 commit 检索时显式降级为 FTS，重索引即可补齐）。

**反目标（做成这样算失败）**

- 配置了 embedding 但检索失败时抛异常或静默伪装成正常混合结果。
- 部署范围之外的 commit（HEAD/未部署提交）因向量检索被带出。
- 跨租户向量/嵌入行泄漏。
- embedding/rerank API key 出现在日志、错误、指标或返回值。
- embedding 失败让索引任务整体失败或丢掉已提取的符号/切块。
- 把未配置 embedding 的默认行为变成 `degraded=True`（破坏 P3a 既有语义与测试）。

## 3. 约束（沿用仓库既有约定）

- 每个 `.py` 文件带 `@File/@Time/@Author/@Desc` 头；P3b 新文件 `@Time` 用 `2026-12-19`。
- Python 3.11；行宽 100；`ruff check .`、`mypy src`、`pytest` 全绿。
- 时间一律 UTC（`ensure_utc`/`utcnow`）。
- 所有业务表带 `tenant_id`，查询强制过滤；跨租户查无结果。
- 结构变更走 Alembic，新增 `migrations/versions/0004_code_embeddings.py`（`down_revision = "0003_code_intel"`）。
- 新增运行时依赖尽量为零：HTTP 客户端用既有 `httpx`；pgvector 列用自定义 SQLAlchemy `UserDefinedType`（DDL 为 `vector`），不引入 `pgvector` Python 包。
- CI 测试只依赖 SQLite 内存库、respx、fakeredis 与本地临时 git 仓库；pgvector 真实路径由 `scripts/smoke_p3b.py` 在 Docker 环境验证。
- 代码内容、查询文本、堆栈片段均视为不可信数据：送出前 `redact()`、截断长度；仅作为 JSON 数据发送，不拼接命令/SQL。
- 提交按 Conventional Commits、中文说明、只署本人，不加协作者尾注。

## 4. 关键决策

| 决策点 | 选定 | 备选与放弃理由 |
|---|---|---|
| 嵌入存储 | 外挂 `code_embeddings` 表（`chunk_id` 外键级联 + `model`/`dimensions`/`embedding`） | 在 `code_chunks` 加列：模型切换/多模型共存困难，违反 P3a spec "主键设计允许外挂 embedding 表" |
| 向量列维度 | Postgres 列类型 `vector`（无 typmod），行级 `dimensions`；检索按 `model` + `dimensions` 过滤 | `vector(1024)` 固定维度：换模型即需迁移；ANN 索引留到后续 |
| pgvector 访问方式 | 原生 SQL `embedding <=> CAST(:qvec AS vector)`，ORM 自定义 `VectorType` 负责往返序列化 | 引入 `pgvector` 包：只为类型映射增加依赖；其固定维度 `Vector(n)` 也不适配可切换模型 |
| 默认行为 | `embedding_provider="none"` → `build_code_search` 仍返回 P3a 的 FTS 实现，行为零变化 | 默认开启：无端点时无法工作，且改变既有部署语义 |
| embedding 协议 | OpenAI 兼容 `POST {base}/embeddings`（TEI `/v1/embeddings`、vLLM、OpenAI 通用）；Bearer key 可选；按 `data[].index` 对齐 | 各家私有协议：适配成本高；TEI/vLLM 都提供兼容端点 |
| reranker 协议 | `POST {base}/rerank`，`{query, texts, truncate, model?}`；响应兼容 TEI `[{index, score}]` 与 Cohere `{results: [{index, relevance_score|score}]}` | 仅支持一种响应：自托管与托管混用时易碎 |
| 嵌入失败处理 | 索引侧：记警告 + `embedded_count=0`，索引仍 `ready`；检索侧：FTS 兜底 + `degraded=True` | 索引失败：embedding 是增强项，FTS 仍可定位代码；静默降级：违反"能力声明 + 降级" |
| 部分覆盖 | 作用域内只要有向量就用混合；一行为 0 向量才判 `embeddings_missing` 并降级 | 逐块要求 100% 覆盖：旧 commit 永久降级；完全忽略缺口：不可观测（用 `embedded_count` 与 `reason` 观测） |
| RRF 参数 | `k=60`，每路候选上限 `code_search_candidate_limit=50`（可配）；融合后按 `rerank_max_candidates=20` 截取再重排 | 可学习融合：无训练数据；固定加权分数：两路分数量纲不可比 |
| 测试/冒烟 embedding | 内置 `hash` provider（词袋特征哈希 + L2 归一化，确定性）；明确标注非语义质量、仅测试/冒烟/演示 | 测试依赖外网模型：CI 不可用；纯 fake 常量向量：无法验证 pgvector 距离与召回行为 |
| 降级语义 | `embedding_unavailable`（query 嵌入失败/维度不符）、`embeddings_missing`（作用域无向量）、`rerank_unavailable`（重排失败，返回 RRF 顺序） | 新增顶层字段：`CodeSearchResult` 已具备 `degraded/reason`，工具层已会透传 |

## 5. 组件设计

### 5.1 配置（`src/logagent/config.py`）

```python
# P3b 向量检索 / RRF 混合检索 / 重排
embedding_provider: Literal["none", "openai_compatible", "hash"] = "none"
embedding_base_url: str | None = None      # 如 http://localhost:8080/v1（TEI）或 vLLM/OpenAI 兼容端点
embedding_api_key: str | None = None       # Authorization: Bearer；不落日志/错误
embedding_model: str = "bge-m3"            # 送入请求体并作为 code_embeddings.model
embedding_dimensions: int = 1024           # 必须与模型实际输出一致；hash provider 用它定长
embedding_timeout_seconds: float = 10.0
embedding_batch_size: int = 32
embedding_max_chars: int = 4000            # 发送前截断（redact 之后）
rerank_base_url: str | None = None         # 设置即启用重排；默认附加 /rerank
rerank_api_key: str | None = None
rerank_model: str | None = None
rerank_timeout_seconds: float = 10.0
rerank_max_candidates: int = 20
code_search_rrf_k: int = 60
code_search_candidate_limit: int = 50
```

构建规则：
- `embedding_provider=="none"` → `None`；
- `"hash"` → `HashEmbeddingProvider(model=embedding_model, dimensions=embedding_dimensions)`；
- `"openai_compatible"` 且 `embedding_base_url` 为空 → 记 warning 并返回 `None`（按未配置处理，保持 FTS-only）；
- URL 拼接：base 去尾斜杠后若已以 `/embeddings`（或 `/rerank`）结尾则原样使用，否则追加。

### 5.2 领域/表结构（迁移 `0004_code_embeddings`）

- `repos` 等既有表不动；`repo_commits` 新增 `embedded_count INTEGER NOT NULL DEFAULT 0`（模型默认 0）。
- 新表 `code_embeddings`：
  - `id String(36) PK`、`tenant_id String(64) NOT NULL`、`repo_id String(36) FK repos.id ON DELETE CASCADE`、`commit String(64)`、`chunk_id String(36) FK code_chunks.id ON DELETE CASCADE`、`model String(128)`、`dimensions Integer`、`embedding vector`（Postgres；SQLite/其他方言为文本 JSON）、`created_at DateTime(timezone=True)`。
  - 约束：`uq_code_embeddings_chunk_model(chunk_id, model)`。
  - 索引：`ix_code_embeddings_lookup(tenant_id, repo_id, commit)`、`ix_code_embeddings_model(tenant_id, repo_id, commit, model)`。
- Postgres 迁移先 `CREATE EXTENSION IF NOT EXISTS vector`；downgrade 反序 drop 表/索引/列，**不删除 extension**（共享资源，避免破坏同库其他应用）。

自定义 `VectorType`（`storage/models.py`）：
- `get_col_spec()` 返回 `"vector"`；
- bind：Postgres 写 `"[v1,v2,...]"` 文本（配合 `CAST(... AS vector)` 或列赋值由 PG 解析）；SQLite 写 JSON 数组文本；
- result：解析 `"[v1, v2, ...]"` 或 JSON 为 `list[float]`。

### 5.3 Embedding 客户端（`src/logagent/repos/indexer/embedder.py`）

```python
class EmbeddingError(RuntimeError): ...

class EmbeddingProvider(Protocol):
    model: str
    dimensions: int
    def embed(self, texts: list[str]) -> list[list[float]]: ...

class HashEmbeddingProvider:  # 测试/冒烟/离线演示
    def __init__(self, *, model: str, dimensions: int) -> None: ...

class HttpEmbeddingProvider:
    def __init__(self, *, base_url: str, api_key: str | None, model: str,
                 dimensions: int, timeout_seconds: float, batch_size: int,
                 max_chars: int) -> None: ...
    def embed(self, texts: list[str]) -> list[list[float]]: ...

def build_embedding_provider(settings: Settings) -> EmbeddingProvider | None: ...
```

**精确规则：**
- Http：对每个 batch（`batch_size` 截断到 ≥1）：文本先 `redact(t)[:max_chars]`；POST JSON `{"model": model, "input": batch}`；headers 含 `Authorization: Bearer <key>`（仅 key 非空）；`timeout=timeout_seconds`。解析 `data` 列表为 `{index, embedding}`，按 index 排序（缺失 index 时按返回顺序）；返回向量数必须等于 batch 大小、每个向量长度等于 `dimensions` 且全为有限数，否则 `EmbeddingError`。任何 HTTP/解析异常转 `EmbeddingError`，消息仅含异常类型名/HTTP 状态码，不含 key、请求头或响应体。空 `texts` 直接返回 `[]`。
- Hash：小写分词 `[a-z0-9]+`（下划线/驼峰按字面切分为连续字母数字段），对每个 token 取 `sha256(token)` 前 4 字节映射桶、第 5 字节最低位定符号，累加后 L2 归一化；零向量返回零向量；输出维度 `dimensions`；同输入必同输出。
- 空字符串文本按空 token 处理（零向量）。

### 5.4 Reranker 客户端（`src/logagent/repos/indexer/rerank.py`）

```python
class RerankError(RuntimeError): ...

class Reranker(Protocol):
    def rerank(self, query: str, documents: list[str]) -> list[float]: ...

class HttpReranker:
    def __init__(self, *, base_url: str, api_key: str | None, model: str | None,
                 timeout_seconds: float = 10.0, max_chars: int = 2000) -> None: ...
    def rerank(self, query: str, documents: list[str]) -> list[float]: ...

def build_reranker(settings: Settings) -> Reranker | None: ...
```

**精确规则：**
- 请求体 `{"query": redact(query)[:max_chars], "texts": [redact(d)[:max_chars] ...], "truncate": true}`，`model` 非空时附加 `"model"`；可选 `Authorization: Bearer <key>`。
- 响应兼容：列表 `[{index, score}]`；或 dict `{results: [{index, relevance_score|score}]}`；缺 index 时按数组顺序。必须得到与 `documents` 等长的有限分数列表，否则 `RerankError`。
- 异常消息同样只含类型/状态码；空 `documents` 返回 `[]`。`build_reranker`：`rerank_base_url` 为空返回 `None`。

### 5.5 索引管线（`src/logagent/repos/indexer/pipeline.py`）

- `RepoIndexer.__init__` 增加 `embedder: EmbeddingProvider | None = None`；未传时 `build_embedding_provider(settings)`。
- 成功写入路径（FTS 成功的同一事务语义内）：
  1. 删除该 `(tenant, repo, commit)` 旧 `CodeEmbedding`、`CodeSymbol`、`CodeChunk`；
  2. 插入新 symbols/chunks 并 `flush()` 取得 chunk id；
  3. 若 `embedder` 非空且存在 chunks：分批（`embedding_batch_size`）调用 `embedder.embed([redact(content)[:embedding_max_chars] ...])`，每批前检查 `monotonic() > deadline` → 抛 `EmbeddingTimeout`；校验返回数量与向量维度；
  4. 构造 `CodeEmbedding` 行（`model`、`dimensions` 取自 provider）写入；`row.embedded_count = len(embedding_rows)`。
  5. **embedding 阶段任意异常**：记 `code.embedding_failed` warning（类型 + 脱敏截断消息）、`CODE_EMBEDDING_JOBS["failed"]` +1，放弃本次 embedding（不写入任何 embedding 行），`embedded_count=0`，**索引仍 `ready`**；成功则 `CODE_EMBEDDING_JOBS["embedded"]` +1 并记录耗时 `CODE_EMBEDDING_DURATION`。
- `prune_old_commits` 删除被清理 commit 时同时删除其 `CodeEmbedding` 行。
- 失败路径 `_record_failure` 重置 `embedded_count=0`。
- 未配置 embedder（`None`）时与 P3a 行为完全一致，`embedded_count=0`。

### 5.6 向量检索（`src/logagent/repos/indexer/vector.py`）

```python
def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float: ...

class VectorSearcher(Protocol):
    backend: str
    def search(self, *, tenant_id: str, query_vector: list[float], model: str,
               scope: list[ScopeEntry], language: str | None,
               limit: int) -> list[tuple[CodeChunk, float]]: ...

class SqliteVectorSearch: ...   # 载入作用域内同 model 的 (CodeChunk, CodeEmbedding) 计算余弦
class PostgresVectorSearch: ...  # JOIN code_embeddings，ORDER BY embedding <=> CAST(:qvec AS vector) LIMIT
def build_vector_search(db: Session) -> VectorSearcher: ...  # 按 dialect 选择
```

**精确规则：**
- 两实现都强制过滤 `tenant_id`、`code_embeddings.model == model`、`code_embeddings.dimensions == len(query_vector)`、`_scope_filter(scope)`（仅部署范围/显式范围）、可选 `language`；SQLite 跳过维度不符/零向量（余弦 0）。
- Postgres 结果 `score = 1 - distance`（余弦相似度），按距离升序、`limit` 截断；SQL 参数化，向量序列化为 `[v1,v2,...]` 文本。
- 返回 `(CodeChunk, similarity)`，再由上层套用 `prod 优先` 优先级、逻辑键去重与截断；SQLite 与 Postgres 语义一致。

### 5.7 混合检索（`src/logagent/repos/indexer/hybrid.py` + `search.py`）

- 保持 `CodeSearch` 协议与 `build_code_search(db) -> CodeSearch` 兼容；扩展
  `build_code_search(db, *, settings: Settings | None = None, embedder: EmbeddingProvider | None = None, reranker: Reranker | None = None)`：
  - 解析 `settings or get_settings()`；`embedder` 显式传入优先，否则 `build_embedding_provider(settings)`；
  - `embedder is None` → 返回 P3a FTS 实现（Sqlite/Postgres）；
  - 否则返回 `HybridCodeSearch(db, fts=..., vector=build_vector_search(db), embedder=..., reranker=reranker or build_reranker(settings), settings=settings)`。
- **重构 FTS 类**：抽出 `_ranked_chunks(tenant_id, query, scope, language, top_k)`（按 `(部署优先级, -分数, path, start_line)` 排序的原始候选）与 `_dedupe_ranked(rows, scope, collapse_commits, limit)`；`SqliteCodeSearch` / `PostgresCodeSearch._search` 复用它们，原有测试语义不变。
- `HybridCodeSearch.search` 流程：
  1. 复用参数校验（query 非空、commit 需 repo、limit 截断到 `min(settings.code_search_max_limit, 10)`）；`_resolve_scope` 得到 `scope/collapse/degraded`；作用域降级（`no_catalog_deploys` 等）直接原样返回，**不调用 embedding**。
  2. `query_vec = embedder.embed([query])[0]`；异常/维度不符 → FTS 兜底：`degraded=True, reason="embedding_unavailable"`，`CODE_SEARCH_FALLBACK["embedding_unavailable"]` +1，仍只检索原作用域。
  3. 并行（顺序调用即可）取两路候选：FTS `top_k=code_search_candidate_limit`、向量 `limit=code_search_candidate_limit`；各自按逻辑键去重保持各自排序。
  4. 向量候选为空 → FTS 兜底：`degraded=True, reason="embeddings_missing"`，指标 +1；有 FTS 命中仍返回。
  5. 否则 RRF 融合：`score(key) += 1/(k + rank)`（rank 从 1 开始，按路内去重后的顺序）；同一逻辑键取更高部署优先级（prod 优先）的 chunk；按 `(优先级, -rrf, path, start_line)` 排序。
  6. 若 `reranker` 非空且融合候选非空：取前 `rerank_max_candidates` 个，`scores = reranker.rerank(query, [redact(content)...])`；成功则这些候选按重排分数降序（稳定排序）排在最前、其余保持 RRF 顺序；失败 → 保持 RRF 顺序并 `degraded=True, reason="rerank_unavailable"`，指标 +1。
  7. 截断到 `limit`，组 `ChunkHit`（`score` 为重排分或 RRF 分），`scoped_commits` 同 P3a；`CODE_SEARCH_LATENCY.labels("hybrid")` 计时。
- `backend = "hybrid"`。
- 工具接线：`code_tools.py` 两处 `build_code_search(session)` 改为 `build_code_search(session, settings=ctx.settings)`；工具响应继续透传 `degraded/reason`，证据 locator/包裹规则不变。

### 5.8 降级矩阵

| 场景 | 行为 | `degraded` | `reason` |
|---|---|---|---|
| 未配置 embedding（`none`/缺 base_url） | P3a FTS 行为不变 | 沿用原值（通常 False） | 原值 |
| 作用域无部署记录 / 无索引 commit | 沿用 P3a，不调用 embedding | True | `no_catalog_deploys` 等 |
| query embedding 请求失败/维度不符 | FTS 兜底（原作用域） | True | `embedding_unavailable` |
| 作用域内无当前 model 向量 | FTS 兜底（原作用域） | True | `embeddings_missing` |
| reranker 配置但调用失败 | RRF 顺序返回 | True | `rerank_unavailable` |
| 索引时 embedding 失败/超时 | 索引 `ready`，`embedded_count=0` | — | 日志 `code.embedding_failed` + 指标 |

### 5.9 API / CLI / 指标 / 运维

- `GET /v1/repos/{id}/index/{commit}` 响应增加 `embedded_count`；`POST /v1/repos/{id}/index` 重置 `embedded_count=0`（既有字段语义不变）。
- CLI `index-repo` 输出增加 `embedded=N`。
- 指标新增：`CODE_EMBEDDING_JOBS`（status: `embedded`/`failed`）、`CODE_EMBEDDING_DURATION`、`CODE_RERANK_REQUESTS`（status: `applied`/`failed`）、`CODE_SEARCH_FALLBACK`（reason）。
- `docker-compose.yml`：Postgres 镜像改为 `pgvector/pgvector:pg16`（数据卷兼容同主版本 PG16）。
- 冒烟脚本 `scripts/smoke_p3b.py`（要求 Docker Postgres + `alembic upgrade head`）：
  - 校验 `vector` 扩展存在、`code_embeddings.embedding` 列类型为 `vector`、`repo_commits.embedded_count` 列存在；
  - 构造 P3a fixture 语料（`p3_fixtures.build_corpus`），以 `embedding_provider="hash"` + 临时 `repo_cache_dir` 建索引；断言 `embedded_count == chunk_count == code_embeddings 行数`；
  - `build_code_search(session, settings=settings)` 为 `HybridCodeSearch` 且 `backend == "hybrid"`；对 `CORPUS_QUERIES` 跑默认部署范围检索，打印 hybrid recall@10 并要求 `>= 0.7` 且不低于 FTS 基线（同语料 FTS 亦跑一次对比打印）；
  - 断言一条查询走通 `code_search` 工具（证据 locator 含部署 commit，`<untrusted_code_data>` 存在）；
  - 清理 smoke 租户数据后退出，输出 `P3b smoke OK`。

## 6. 验收标准

1. `pytest` 全绿（新增 provider/reranker/vector/hybrid/pipeline 测试），`ruff check .`、`mypy src` 无错误。
2. 默认配置（`embedding_provider="none"`）下所有 P3a 测试与行为不变；`build_code_search` 仍返回原 FTS 实现。
3. 混合检索在 SQLite 契约下：RRF 融合顺序可验证、prod 优先去重保持、部署范围不外溢、跨租户不可见、language/limit 生效。
4. 三种降级路径（`embedding_unavailable` / `embeddings_missing` / `rerank_unavailable`）各有测试且返回兜底结果。
5. embedding API key 不出现在异常/日志/响应（respx 失败用例断言）；发送前执行 `redact()` 且按 `embedding_max_chars` 截断。
6. 索引：配置 embedder 时按批写入 `code_embeddings` 并更新 `embedded_count`；重复索引幂等；embedding 失败/超时仍 `ready` 且 `embedded_count=0`；清理旧 commit 同步删除 embedding。
7. 迁移 `0004_code_embeddings` 离线 SQL 含 `CREATE EXTENSION IF NOT EXISTS vector`、`embedding vector`、唯一约束/索引与 `embedded_count` 列；`docker-compose.yml` 使用 `pgvector/pgvector:pg16`。
8. `scripts/smoke_p3b.py` 在 Docker Postgres 通过并打印 hybrid recall@10。

## 7. 留给实施者的决定

- RRF 候选去重前的原始行数、SQL 细节与辅助函数拆分。
- `hash` provider 的分词细节与哈希桶实现（只需确定性、同 token 同贡献）。
- 测试 fixture 的具体语料构造（需覆盖：向量能召回 FTS 漏掉的块、跨 commit 去重、失败注入）。
- 文档措辞与 README 章节组织。
