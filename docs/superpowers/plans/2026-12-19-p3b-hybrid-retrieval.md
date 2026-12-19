# P3b 向量检索与 RRF 混合检索 Implementation Plan

> **For agentic workers:** 按任务顺序执行；每个任务先写失败测试/校验，再实现，最后跑定向测试 + `ruff` + `mypy` 并提交。

**Goal:** 在 P3a 代码情报之上补齐可插拔 embedding、pgvector 向量存储与检索、RRF 混合检索与可选 reranker，保持 FTS-only 默认行为与全部降级语义。

**Architecture:** 新增 `code_embeddings`（Postgres pgvector `vector` 列；SQLite 用自定义 `VectorType` 文本 JSON）与 `repo_commits.embedded_count`；`EmbeddingProvider` / `Reranker` 为 HTTP 客户端协议（OpenAI 兼容 `/embeddings`、TEI/Cohere 兼容 `/rerank`），另内置确定性 `hash` provider 仅供测试/冒烟；`build_code_search` 在配置了 embedder 时返回 `HybridCodeSearch`，按部署范围并行取 FTS/向量候选，RRF(k=60) 融合、可选重排；任一增强失败显式降级回 FTS/RRF 顺序。

**Tech Stack:** FastAPI、SQLAlchemy 2.0、Alembic、Pydantic v2、httpx、structlog、pytest（SQLite 内存库 + respx）、pgvector/pgvector:pg16（Docker 冒烟）。

**Spec:** `docs/superpowers/specs/2026-12-19-p3b-hybrid-retrieval-design.md`；与 spec 冲突时以 spec 为准。

## Global Constraints

- 每个 `.py` 文件带统一头注释：`@File`、`@Time`（新文件 `2026-12-19`）、`@Author`（Xiong Jie）、`@Desc`。
- Python 3.11；行宽 100；`uv run ruff check .`、`uv run mypy src`、`uv run pytest` 必须通过。
- 时间 UTC；`tenant_id` 强制过滤；结构变更走 Alembic；不新增运行时依赖（HTTP 用已有 `httpx`）。
- token/API key 不得出现在日志、异常消息、审计、指标或返回值；对外发送文本前 `redact()` + 截断。
- 默认 `embedding_provider="none"`：P3a 行为、返回类型（`SqliteCodeSearch`/`PostgresCodeSearch`）与测试断言零变化。
- 提交信息中文、Conventional Commits、只署本人，不加协作者尾注。

---

### Task 1: 配置、向量类型、表结构、迁移 0004、compose 与指标

**Files:**
- Modify: `src/logagent/config.py`
- Modify: `src/logagent/storage/models.py`
- Create: `migrations/versions/0004_code_embeddings.py`
- Modify: `src/logagent/observability/metrics.py`
- Modify: `docker-compose.yml`
- Test: `tests/unit/test_code_storage.py`（追加）

**Steps:**
- [x] `config.py` 末尾增加 Spec §5.1 全部字段（默认值与名称一致）。
- [x] `storage/models.py` 增加 `VectorType(UserDefinedType)`、`CodeEmbedding` 模型（含 `uq_code_embeddings_chunk_model`、两个索引、`chunk_id` FK `code_chunks.id` CASCADE），`RepoCommit` 增加 `embedded_count`（默认 0，`server_default="0"`），导出到 `__all__`。
  - `VectorType.get_col_spec()` 返回 `"vector"`；Postgres bind 为 `"[v1,v2,...]"`，其他方言为 JSON 文本；result 解析两种格式为 `list[float]`。
- [x] 迁移 `0004_code_embeddings.py`：`down_revision="0003_code_intel"`；Postgres 先 `CREATE EXTENSION IF NOT EXISTS vector`；`repo_commits` add column `embedded_count`；建 `code_embeddings`（Postgres 列用本地 `VectorType`，其他方言 `sa.Text`）与唯一约束/索引；downgrade 反向删除、不 drop extension。
- [x] `metrics.py` 新增 `CODE_EMBEDDING_JOBS`、`CODE_EMBEDDING_DURATION`、`CODE_RERANK_REQUESTS`、`CODE_SEARCH_FALLBACK` 并加入 `__all__`。
- [x] `docker-compose.yml` 镜像改为 `pgvector/pgvector:pg16`（更新注释）。
- [x] 测试（`test_code_storage.py` 追加）：`Settings(_env_file=None)` 新字段默认值；`CodeEmbedding` ORM 往返（SQLite）`embedding` 列表保持；`RepoCommit.embedded_count` 默认 0；唯一约束 `(chunk_id, model)` 验证。
- [x] 验证：`uv run pytest tests/unit/test_code_storage.py -v`；`uv run alembic upgrade 0003_code_intel:0004_code_embeddings --sql | grep -E "CREATE EXTENSION|vector|embedded_count|code_embeddings"`（离线生成需临时指向 PG URL/现有配置；确认 DDL 含 `vector` 与 GIN 无关项）；`ruff`、`mypy`。

---

### Task 2: EmbeddingProvider 与 Reranker HTTP 客户端

**Files:**
- Create: `src/logagent/repos/indexer/embedder.py`
- Create: `src/logagent/repos/indexer/rerank.py`
- Test: `tests/unit/test_code_embedding.py`

**Interfaces:** 见 Spec §5.3、§5.4。

**Steps:**
- [x] 实现 `EmbeddingError`、`EmbeddingProvider`、`HashEmbeddingProvider`、`HttpEmbeddingProvider`、`build_embedding_provider`：
  - `HttpEmbeddingProvider.embed`：`texts` 为空返回 `[]`；按 `batch_size` 分批；文本 `redact(t)[:max_chars]`；POST `{endpoint}` JSON `{"model", "input": batch}`，可选 `Authorization: Bearer <key>`；解析 `data` 为 `{index, embedding}` 按 index 对齐；校验数量/维度/有限数，失败抛 `EmbeddingError`（消息只含异常类型或 HTTP 状态码，绝不含 key/请求头/响应体）。
  - `HashEmbeddingProvider`：`[a-z0-9]+` 分词、sha256 桶+符号、L2 归一化，确定性。
  - `build_embedding_provider`：`none`→None；`hash`→Hash；`openai_compatible` 缺 `embedding_base_url` 时 warning 并 None。
- [x] 实现 `RerankError`、`Reranker`、`HttpReranker`、`build_reranker`：请求 `{"query", "texts", "truncate": True, "model"?}`，兼容 TEI 列表与 Cohere `results` 两种响应，异常脱敏，空文档返回 `[]`。
- [x] 测试（respx）：URL 拼接（`/v1`→`/v1/embeddings`，已带 `/embeddings` 不重复）、Bearer 头仅 key 非空时存在、分批调用次数、按 `index` 重排、维度不符抛 `EmbeddingError`、500/超时脱敏且不含 key、`max_chars` 截断与 `redact()`（邮箱变 `[REDACTED:email]`）、hash 确定性与归一化/零向量；reranker TEI/Cohere 响应解析、数量不符报错、异常脱敏、`build_reranker` 无 URL 返回 None。
- [x] 验证：`uv run pytest tests/unit/test_code_embedding.py -v`；`ruff`、`mypy`。

---

### Task 3: 向量检索与 FTS 候选重构

**Files:**
- Create: `src/logagent/repos/indexer/vector.py`
- Modify: `src/logagent/repos/indexer/search.py`
- Test: `tests/unit/test_code_search.py`（保证既有全绿）、`tests/unit/test_hybrid_search.py`（向量部分）

**Interfaces:**
```python
# vector.py
def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float: ...
class VectorSearcher(Protocol):
    backend: str
    def search(self, *, tenant_id: str, query_vector: list[float], model: str,
               scope: list[ScopeEntry], language: str | None,
               limit: int) -> list[tuple[CodeChunk, float]]: ...
class SqliteVectorSearch: ...
class PostgresVectorSearch: ...
def build_vector_search(db: Session) -> VectorSearcher: ...
```
**Steps:**
- [x] `vector.py` 实现 SQLite 内存余弦与 Postgres `<=>` 查询（过滤 tenant、model、dimensions、scope、language；PG `score = 1 - distance`；参数化 `CAST(:qvec AS vector)`）。
- [x] `search.py` 抽出 `_ranked_chunks(tenant_id, query, scope, language, top_k)`（Sqlite/Postgres）与模块级 `_dedupe_ranked(rows, scope, collapse_commits, limit)`；`_search` 复用它们，保持原排序/去重/limit/降级语义与既有测试。
- [x] 测试：SQLite 向量检索能召回 FTS 匹配不到的块（向量相似度排序正确）、模型/维度不符跳过、跨租户与范围外 commit 不返回、language 过滤；既有 `test_code_search.py` 全绿。
- [x] 验证：`uv run pytest tests/unit/test_code_search.py tests/unit/test_hybrid_search.py -v`；`ruff`、`mypy`。

---

### Task 4: HybridCodeSearch（RRF + rerank + 降级）与工具接线

**Files:**
- Create: `src/logagent/repos/indexer/hybrid.py`
- Modify: `src/logagent/repos/indexer/search.py`（`build_code_search` 扩展）
- Modify: `src/logagent/tools/code_tools.py`（两处传 `settings=ctx.settings`）
- Test: `tests/unit/test_hybrid_search.py`

**Steps:**
- [x] `hybrid.py`：`HybridCodeSearch`（`backend="hybrid"`）：
  - `search` 复用 `_validate`/`_resolve_scope`；作用域降级直接返回；
  - query embed 失败/维度不符 → FTS 兜底 `degraded=True, reason="embedding_unavailable"`；
  - 取 FTS/向量各 `code_search_candidate_limit` 去重候选；向量为空 → FTS 兜底 `reason="embeddings_missing"`；
  - `rrf_fuse`：`1/(k+rank)` 累加，同逻辑键保留高优先级 chunk；
  - 可选 rerank 前 `rerank_max_candidates` 个：成功按分数稳定排序，失败 `reason="rerank_unavailable"` 保留 RRF 顺序；
  - 输出 `ChunkHit`（score 为 rerank 或 RRF 分）、`scoped_commits`；`CODE_SEARCH_LATENCY["hybrid"]`、`CODE_SEARCH_FALLBACK[reason]` 指标。
- [x] `build_code_search(db, *, settings=None, embedder=None, reranker=None)`：默认 settings 下 provider none 时返回原 FTS 类；否则返回 `HybridCodeSearch`（可注入 embedder/reranker）。
- [x] `code_tools.py` 两处 `build_code_search(session, settings=ctx.settings)`。
- [x] 测试：默认 settings 仍返回 `SqliteCodeSearch`；hash provider 下返回 `HybridCodeSearch`；融合排序、向量独有命中、prod 优先跨 commit 去重、limit/language、三种降级 reason 与兜底命中、reranker 重排与失败回退、query 不调用 embedder 的场景（作用域降级）、`code_search` 工具透传 degraded 与证据 locator。
- [x] 验证：`uv run pytest tests/unit/test_code_search.py tests/unit/test_hybrid_search.py tests/unit/test_code_tools_core.py tests/unit/test_code_tools_extra.py tests/unit/test_p3_tools_wiring.py -v`；`ruff`、`mypy`。

---

### Task 5: 索引管线生成 embedding、清理、API 与 CLI

**Files:**
- Modify: `src/logagent/repos/indexer/pipeline.py`
- Modify: `src/logagent/api/routes/repos.py`
- Modify: `src/logagent/cli.py`
- Test: `tests/unit/test_index_pipeline.py`（保证既有全绿）、新建 `tests/unit/test_index_embeddings.py`、`tests/unit/test_api_repos_index.py`（追加断言）

**Steps:**
- [x] `RepoIndexer.__init__(..., embedder=None)`：未传时 `build_embedding_provider(settings)`。
- [x] 索引成功路径：删除旧 `CodeEmbedding`/符号/切块 → 插入 chunks 并 `flush()` → 分批 embed（每批前检查 deadline，文本 `redact()[:embedding_max_chars]`，校验数量/维度）→ 写入 `CodeEmbedding`，`row.embedded_count` 记录；embedding 阶段任意异常（含 `EmbeddingTimeout`）只记 warning（`code.embedding_failed`）与 `CODE_EMBEDDING_JOBS["failed"]`、`embedded_count=0`，索引仍 `ready`；成功记 `embedded` 与耗时指标。
- [x] `prune_old_commits` 清理 `CodeEmbedding`；`_record_failure` 置 `embedded_count=0`。
- [x] `api/routes/repos.py`：索引请求重置 `embedded_count=0`；状态响应增加 `embedded_count`。`cli.py` `index-repo` 输出 `embedded=N`。
- [x] 测试：注入记录文本的 fake embedder 验证 `CodeEmbedding` 数量/模型/维度、`embedded_count`、内容已脱敏且按 `max_chars` 截断、分批调用；重索引幂等（行数不增长、旧 embedding 被替换）；embedding 抛错与超时后 `status=ready`、`embedded_count=0`；保留策略清理旧 commit 时删除对应 embedding；默认配置不生成 embedding；API 重置/返回 `embedded_count`。
- [x] 验证：`uv run pytest tests/unit/test_index_pipeline.py tests/unit/test_index_embeddings.py tests/unit/test_api_repos_index.py tests/unit/test_cli_code.py -v`；`ruff`、`mypy`。

---

### Task 6: 冒烟脚本、文档与最终验收

**Files:**
- Create: `scripts/smoke_p3b.py`
- Modify: `README.md`
- Test: 全量 `uv run pytest`

**Steps:**
- [x] `scripts/smoke_p3b.py` 按 Spec §5.9 实现（Docker Postgres + `alembic upgrade head` 前置；校验扩展/列/索引；hash provider 索引语料；hybrid recall@10 与 FTS 基线对比打印；`code_search` 工具验收；清理 smoke 租户；输出 `P3b smoke OK`）。
- [x] README：当前阶段/路线图 P3b 完成；配置表新增字段；P3b 使用说明（TEI/vLLM 端点示例、hash 仅测试/冒烟、降级原因表、`embedded_count`、compose 镜像、`smoke_p3b.py` 与混合 recall 数值）。
- [x] 全量：`uv run pytest`、`uv run ruff check .`、`uv run mypy src`；若本机 Docker 可用，切镜像后跑 `alembic upgrade head` + `uv run python scripts/smoke_p3.py` + `scripts/smoke_p3b.py`。
- [x] 提交（中文、只署本人）。
