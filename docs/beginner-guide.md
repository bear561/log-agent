# 新人导读：怎么读懂这个 Python 项目

> 适合：会一点 Python 基础、但一看到多层目录就头疼的人。
> 目标：读完这一页，能在纸上画出项目骨架，并知道接下来按顺序看哪 6 个文件。

## 一句话

告警或问题进来 → 程序自动去查日志、查代码、查历史知识 → 收集「证据卡片」→ 让大模型根据证据写结论 → 把带出处的报告存起来。

## 目录为什么这么多？先认「角色」，别认目录

项目按「角色」分层，不按页面分。把 `src/logagent/` 想成一家公司：

| 角色 | 目录 / 文件 | 说明 |
|---|---|---|
| 前台 | `api/`、`cli.py` | 接待用户（HTTP 或命令行），只登记需求，不干重活 |
| 调度 | `worker/` | 后台把活派给「大脑」 |
| 大脑 | `graph/` | 决定先做什么、后做什么 |
| 手 | `tools/` | 真正去查：日志、代码、知识 |
| 外部世界 | `sources/`、`repos/`、`knowledge/` | 日志系统、代码仓库、文档 |
| 档案室 | `models/`、`storage/` | 数据结构、数据库 |
| 配套 | `config.py`、`prompts/`、`observability/`、`eval/`、`ops/` | 配置、提示词、运行日志、测试集、运维 |

先不用看的：`migrations/`、`deploy/`、`scripts/`、`docs/`、`tests/`（除了下面点名的测试文件）。

## 先认识的 6 个文件（按这个顺序）

| 顺序 | 文件 | 看什么 | 一句话 |
|---|---|---|---|
| 1 | `src/logagent/models/log.py` | `LogEvent`、`LogQuery` | 数据长什么样：一条日志是一个对象，一次查询是一张表 |
| 2 | `src/logagent/sources/base.py` | `LogSource` | 每种日志系统要会哪几件事（只有 5 个方法） |
| 3 | `src/logagent/tools/log_tools.py` | `build_log_tools` | AI 的查日志工具：检查参数，再把查询交给日志源 |
| 4 | `src/logagent/graph/build.py` | `build_graph` | 整个流程图：有哪些节点、怎么连 |
| 5 | `src/logagent/graph/nodes/analyst.py` | `run_react_analyst` | 一个分析员怎么反复问 AI、调工具、收集证据 |
| 6 | `src/logagent/worker/main.py` | `run_chat` | 后台入口：建依赖 → 跑图 → 把结果落库 |

读完这 6 个，主流程就通了；其余 150 多个文件都是它的变体或配套。

## 数据是怎么走的

```
用户提问 / 告警 webhook
   │  api/routes/chat.py 或 api/routes/alerts.py      登记 + 入队
   ▼
worker/main.py（对话） / worker/analysis.py（告警）   后台跑图
   │
   ▼
graph/build.py
   plan.py                 想：要查哪些服务、哪段时间
   ├─ log_analyst.py       查日志（tools/log_tools.py → sources/*）
   ├─ code_analyst.py      查代码（tools/code_tools.py → repos/*）
   └─ knowledge_analyst.py 查知识（tools/knowledge_tools.py → knowledge/*）
   │
   ▼
merge.py                   合并证据：去重、编号 ev-0001
   │
   ├─ 对话：synthesize.py  写答案 + 校验引用
   └─ 告警：hypotheses.py → verify.py → human_review.py
   │
   ▼
finalize.py                脱敏 + 置信度封顶 + 输出
   │
   ▼
worker 把结果写回数据库（agent_runs / incidents）
```

## 三条命令，先让它在你眼前动起来

```bash
# 1) 直接查演示日志（不启动服务、不用配 LLM）
uv run logagent search --source fake --since 2h --level error --limit 3

# 2) 20 行的小例子：看「一张表」如何变成「一堆日志」
uv run python examples/mini_demo.py

# 3) 跑图相关测试（不用数据库、不联网、不调真实模型）
uv run pytest tests/graph/test_chat_graph.py -q
```

第 3 条最有价值：`tests/graph/test_chat_graph.py` 用假的模型和假日志把整张图跑一遍，读它比读源码快。

## 看源码时最常见的 7 个「奇怪写法」

| 写法 | 意思 |
|---|---|
| `from __future__ import annotations` | 让类型注解不立即求值，可忽略 |
| `async def` / `await` | 等网络或模型回复时让出 CPU；当普通函数看即可 |
| `BaseModel` / `@dataclass` | 带字段定义和校验的数据类 |
| `x: str \| None = None` | 类型提示：可以是字符串，也可以为空 |
| `make_plan_node(deps)` 返回函数 | 闭包：把依赖包进函数，方便测试替换 |
| `class LogSource(ABC)` | 抽象基类：定规矩，子类必须实现 |
| `__all__ = [...]` | 这个文件对外导出什么，可忽略 |

## 3 小时阅读计划

1. 第 1 小时：跑上面 3 条命令；读 `models/log.py`、`sources/base.py`、`tests/unit/test_log_tools.py`
2. 第 2 小时：读 `graph/build.py`（只看节点和连线）+ `graph/nodes/analyst.py` + `tools/log_tools.py`
3. 第 3 小时：读 `worker/main.py` 与 `tests/graph/test_chat_graph.py`，对照看一个测试怎么驱动整张图

## 看不懂时怎么办

- 不要从头到尾读；按「问题 → 找对应文件」读。
- 先看测试：测试是「最小说明书」。
- 暂时跳过这些不影响理解：向量检索、8 种语言、K8s 部署、控制台前端、IM 机器人、审计与指标。
