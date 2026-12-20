# P7a 入口与日志源扩展 Implementation Plan

**Goal:** 交付 `/console` 离线 Web 控制台、通用/Slack IM 机器人入口与出站回复、Loki 与 ClickHouse 日志源适配器。

**Spec:** `docs/superpowers/specs/2026-12-20-p7a-console-im-sources-design.md`（冲突以 spec 为准）。

## Global Constraints

- 新 `.py` 文件头 `@File/@Time(2026-12-20)/@Author(Xiong Jie)/@Desc`；静态文件随包。
- 无新增运行时依赖；`ruff check .`、`mypy src`、`pytest` 全绿；不触网（respx/TestClient）。
- 适配器只读、参数化/白名单；密钥不进 URL/错误/日志；跨租户与签名校验沿用既有约定。
- 提交中文、只署本人、无协作者尾注；功能分支开发。

---

### Task 1: Web 控制台

**Files:**
- Create: `src/logagent/web/__init__.py`、`src/logagent/web/static/{index.html,styles.css,app.js}`
- Modify: `src/logagent/api/app.py`
- Test: `tests/unit/test_web_console.py`

**Steps:**
- [x] 静态页面：连接设置（租户/Token）、事故列表/详情/报告/假设/证据、分析/确认/反馈操作、对话排查轮询；CSP meta、无外部资源、`textContent` 渲染。
- [x] app 挂载 `/console`（StaticFiles html=True）与根 JSON `console` 路径。
- [x] 测试：`/console/` 与静态资源状态/内容类型、CSP/无 `innerHTML`/无外链/关键 API 调用存在、根 JSON 字段。
- [x] 验证：定向 pytest + ruff + mypy。

### Task 2: IM 机器人

**Files:**
- Create: `src/logagent/im/__init__.py`、`src/logagent/im/bot.py`、`src/logagent/api/routes/im.py`
- Modify: `src/logagent/config.py`、`src/logagent/api/app.py`、`src/logagent/worker/main.py`
- Test: `tests/unit/test_api_im.py`

**Steps:**
- [x] config 3 字段；`im/bot.py`：`IMMessage`/`IMReply`/`IMMessageError`、`normalize_im_payload`（generic/slack、bot 消息忽略）、`build_im_reply`（脱敏/截断/失败文案）、`send_im_reply`（webhook URL/超时/2xx/失败返回 False）。
- [x] `api/routes/im.py`：大小限制、Slack challenge、HMAC（prod fail-closed/开发跳过审计）、归一化、LLM 检查、创建 `AgentRun(kind="im", input.im_reply)`、审计、入队 `run_chat`、202/503。
- [x] worker `run_chat` finally 对带 `im_reply` 的运行发送回复（异常 warning 不影响结果）。
- [x] 测试：generic/slack 入队与 input/审计；401/503/413/400；challenge；bot 忽略；respx 验证回复 payload/错误；build 回复脱敏。
- [x] 验证：定向 pytest + ruff + mypy。

### Task 3: Loki 与 ClickHouse 日志源

**Files:**
- Create: `src/logagent/sources/loki.py`、`src/logagent/sources/clickhouse.py`
- Modify: `src/logagent/config.py`、`src/logagent/sources/__init__.py`
- Test: `tests/unit/test_loki_source.py`、`tests/unit/test_clickhouse_source.py`

**Steps:**
- [x] Loki：LogQL 构造、query_range 请求（headers/params/ns/time/direction/limit）、streams 解析（labels/JSON line/attrs/id）、`apply_query` 过滤排序限制、聚合、fields/health、错误脱敏、窗口上限。
- [x] ClickHouse：标识符校验、参数化 WHERE/SELECT/ORDER/LIMIT、`JSONEachRow` 解析、过滤器翻译（EQ/NE/CONTAINS/PREFIX/IN/RANGE/attrs.*）、聚合 SQL/解析、headers/health、错误脱敏、窗口上限。
- [x] config 字段 + `build_registry` 条件注册；默认不注册。
- [x] 测试：respx 覆盖请求构造、解析、过滤/聚合、错误、窗口、配置启用/默认关闭。
- [x] 验证：定向 pytest + ruff + mypy。

### Task 4: README 与最终验收

**Files:**
- Modify: `README.md`
- Test: 全量

**Steps:**
- [x] README：配置表新增 IM/Loki/ClickHouse 变量；Web 控制台、IM 机器人、Loki/ClickHouse 使用说明、字段约定；P7 路线图（P7a 完成、P7b 后续方向）。
- [x] 全量 `pytest`、`ruff check .`、`mypy src`；提交并合并回 `main`。
