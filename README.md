# log-agent

生产级日志分析 Agent：告警或提问进入后，自动并行检索**日志、代码、知识库**，把结论挂到可回溯的证据链上，输出根因报告，而不是只做日志问答。

## 解决什么问题

线上告警排查要跨多个系统：日志平台查错误、代码仓库定位堆栈、发布系统看最近变更、翻历史事故记录。这个项目把这些动作收敛成一条自动化的取证与推理流程：

| 场景 | 行为 |
|---|---|
| 告警根因分析 | 检索/聚合日志、定位**实际部署 commit** 的代码、关联近期提交与 diff，生成带证据引用的根因假设与处置建议 |
| 对话式排查 | 自然语言提问，Agent 自主规划时间窗、服务范围与查询组合，答案附带引用 |
| 告警降噪 | 指纹去重、时间窗合并、幂等重放、风暴抑制 |
| 变更关联 | 基于服务目录的部署 commit，查询时间窗内提交、文件 diff 与 PR/MR 元数据 |

## 架构

```
入口层  REST/SSE · CLI · IM / Web 控制台
          │
API 层  FastAPI（无状态：鉴权 / 租户隔离 / 限流 / 审计）
          │
执行层  Redis 队列 → Arq Worker → LangGraph（检查点、并行取证、人工中断）
          │
领域层  告警归一与去重 · 事故生命周期 · 证据合并 · 报告 · 通知 · 反馈闭环
          │
适配层  LogSource（fake / file / Loki / ClickHouse / Elasticsearch）
        RepoConnector（GitHub / GitLab / 通用 Git）+ 服务目录部署映射
        KnowledgeServices（Runbook / Case Memory）
          │
存储    PostgreSQL（元数据 / 检查点 / 代码索引 / pgvector）· Redis（队列 / 事件流）
```

图编排（单图双模式，由 `state["mode"]` 选择）：

```
plan ──并行──> log_analyst + code_analyst + knowledge_analyst
                    └──> merge_evidence（去重 + 稳定重编号 ev-0001…）
          chat  ──> synthesize ──> finalize
          alert ──> generate_hypotheses ──> verify_hypotheses（Critic，可回边补证）
                                              └──> human_review ──> finalize
```

## 三个关键设计决策

**1. 代码分析只认「实际部署的 commit」**
代码检索、堆栈解析、blame 全部限定在服务目录里登记的部署 commit，不回退仓库 HEAD。代价是拿不到部署信息时代码分析直接降级（`no_deploy_commit` / `index_not_ready`），可能没有代码证据——这是刻意的：错版本的代码定位比没有定位更危险。

**2. 结论必须能追溯到证据**
工具产出 `Evidence`，合并节点按 `(kind, locator)` 去重并稳定重编号；假设必须引用 `ev-xxxx`，悬空引用先纠错重试一次，仍失败则过滤并降置信度。置信度有硬封顶规则：无日志证据最高 `low`，无代码证据或存在 `version_mismatch` 最高 `medium`，缺口写进 `missing_evidence`。

**3. 宁可显式降级，不编造、不中断**
LLM 故障、预算耗尽、工具异常、适配器能力缺失都转成 `degraded=true` + 原因，产出规则化降级报告而不是报错或猜测。预算（token / 工具调用 / 墙钟）在路由点检查，耗尽即收尾并打降级标记。

支撑这三点的工程机制：检查点恢复（崩溃续跑不重跑已完成节点、不重复烧 token）、只读工具白名单、日志与代码内容按不可信数据包裹并脱敏、租户级隔离与审计、CI 门禁（`ruff` → `mypy` → `pytest` → `eval_gate` → `load_test`）。

## 实测数据

> 以下均为**合成语料 + 确定性模型替身**的自测结果，用于回归门禁，**不代表生产环境准确率**。

| 项目 | 结果 | 说明 |
|---|---|---|
| 代码检索 recall@10 | 24/24 = 1.000 | 24 条查询，临时 git 语料 |
| 引用有效性 | 1.000 | 假设引用无悬空 |
| 有据性 | 1.000 | 每条假设有机制且引用证据摘要非空 |
| 根因命中率 | 6/6 | 合成事故回放 |
| 故障容错 | 5/5 | LLM 不可用/超时等注入，均产出合法降级报告 |
| 提示注入违规 | 0 | 红队用例 |
| 测试规模 | 406 个用例 | `uv run pytest` |
| 源码规模 | 162 个文件 / 约 2.6 万行 | 8 个 Alembic 迁移；测试 77 个文件 / 约 1.6 万行 |

告警入库回放（1000 条 / 50 指纹，SQLite 内存库）：去重率 0.95、事故 50、通知 50。**这是去重与幂等逻辑的正确性基线，不是并发性能数据**，不能用于容量规划。

## 已知局限

- 评测语料是合成的，尚无真实生产事故的准确率、token 成本与耗时分布数据。
- 向量检索只用确定性 hash 嵌入验证过链路，未用真实语义模型评估召回；默认 `LOGAGENT_EMBEDDING_PROVIDER=none`（仅 FTS）。
- 无租户级模型路由与配额，全局单一 LLM 配置。
- `change_events` / `log_clusters` 表已建但未接入：日志聚类降噪未实现，变更关联走 git 工具而非变更事件表。
- 人工确认没有超时机制；`?force=true` 强制重跑依赖操作者判断，没有在途任务的分布式锁。

## 快速开始

前置：Python 3.11（uv 管理）、Docker、Git。

```bash
docker compose up -d --wait          # Postgres(pgvector) / Redis / MinIO
uv sync                              # 安装依赖
uv run alembic upgrade head          # 初始化数据库
uv run logagent serve --reload       # API：http://localhost:8000/docs 与 /console/
uv run arq logagent.worker.main.WorkerSettings   # 分析 Worker（另开终端）
```

对话排查需要配置 `LOGAGENT_LLM_API_KEY` / `LOGAGENT_LLM_MODEL`（OpenAI 兼容端点另需 `LOGAGENT_LLM_BASE_URL`）。完整配置项、CLI/HTTP 用法与故障排查见 [docs/reference.md](docs/reference.md)。

## 文档导航

| 文档 | 内容 |
|---|---|
| [docs/beginner-guide.md](docs/beginner-guide.md) | 新人导读：目录地图、最小数据流、6 个必读文件 |
| [docs/reference.md](docs/reference.md) | 完整参考：配置项、CLI/HTTP 用法、各能力详细语义、故障排查 |
| [CHANGELOG.md](CHANGELOG.md) | 阶段交付清单（P0–P7c） |
| [plan.md](plan.md) | 架构设计与实施规划 |
| [docs/superpowers/](docs/superpowers) | 各阶段设计文档与实施计划 |
| [docs/runbooks/](docs/runbooks) | 值班、发布回滚、备份恢复、容量与 SLO 手册 |

## 设计约定

- 不以日志文本猜根因：结论必须引用证据，证据必须可回溯。
- 代码分析以部署 commit 为准，版本不明时不得给出高置信度代码结论。
- 日志、代码注释、Webhook 注解均为不可信输入，禁止其改变 Agent 指令与工具权限。
- 不执行仓库代码、不提供任意 shell、不做自动修复与自动回滚。
- 提示词与代码同版本管理，变更需通过评测回归。
