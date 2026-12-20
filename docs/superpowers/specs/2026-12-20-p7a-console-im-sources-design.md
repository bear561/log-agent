# P7a 入口与日志源扩展（Web 控制台 / IM 机器人 / Loki 与 ClickHouse）设计文档

> 日期：2026-12-20
> 状态：已确认，随实施主线推进；实施计划见 `docs/superpowers/plans/2026-12-20-p7a-console-im-sources.md`
> 上游基线：`plan.md` §1 入口层（Web 控制台 / IM）、§4 日志源适配（ClickHouse/Loki）、§11 P7 持续迭代；P0~P6 已完成（321 tests 全绿，镜像与备份恢复演练通过）

## 1. 意图与背景

P0~P6 已交付后端核心与生产上线准备。P7 是持续迭代方向，本轮 **P7a** 聚焦三个直接提升可用性的增量：

1. **Web 控制台**：不引入 Node 构建链，由 FastAPI 直接托管离线可用的单页控制台（`/console/`），覆盖事故浏览、报告/证据审阅、人工确认、反馈、手动重跑与对话排查。
2. **IM 机器人入口**：通用（`generic`）与 Slack 兼容入站 Webhook，接收 IM 文本问题 → 复用现有 `run_chat` 异步排查 → 通过可配置出站 Webhook 回复结论。
3. **更多日志源**：新增 **Loki** 与 **ClickHouse** 适配器（统一 `LogSource` 契约、内部 DSL 翻译、只读查询、超时与脱敏错误），可通过环境变量启用并自动加入 `SourceRegistry`。

**后续 P7b 方向（本轮非目标）**：向量化 runbook/case memory 与知识分析员、更多代码语言（Rust/C#/PHP）与堆栈解析、多 Agent 协作优化、ES/OpenSearch 与 SLS 适配器、IM 平台原生卡片/签名细节。

## 2. 目标 / 非目标 / 反目标

**目标**

1. `GET /console/` 提供静态控制台（HTML/CSS/JS 随包发布，无外部 CDN/内联脚本）；`/` 返回 JSON 增加 `console` 路径。
   - 事故列表（状态筛选、刷新）+ 详情（报告摘要/假设/证据/缺失项/复核状态）+ 操作：触发分析、人工确认 `approved/rejected`、反馈 `correct/partial/wrong` 与查看反馈历史。
   - 对话排查：提交问题/服务/时间窗，轮询 `/v1/chat/{run_id}` 直到完成/失败并展示答案、引用、置信度、建议。
   - 连接设置（租户、API Token）存 `sessionStorage`；全部动态内容用 `textContent` 渲染防 XSS；响应式布局。
2. IM：
   - 配置 `im_bot_secret`、`im_reply_webhook_url`、`im_reply_timeout_seconds=10.0`。
   - `POST /v1/im/{provider}`（`generic` / `slack`）：大小限制、HMAC 验签（`im_bot_secret`，生产缺失 503，开发跳过并审计）、统一 `IMMessage` 归一化、LLM 未配置 503；Slack `url_verification` 握手、忽略 bot 自身消息防回环；创建 `AgentRun(kind="im")` 并入队 `run_chat`；审计 `im.message_received`。
   - worker `run_chat` 完成（成功或失败）后若存在 `input.im_reply`，构造回复并经 `send_im_reply` 投递（失败仅 warning，不影响运行状态）。
3. 日志源：
   - `LokiSource(name="loki")`：`POST /loki/api/v1/query_range`，LogQL 由内部 DSL 构造（服务/级别流选择器 + 关键词行过滤，时间窗 ns，direction/limit），响应 streams 解析为 `LogEvent`；客户端二次 `apply_query` 保证过滤/排序/limit 语义；`aggregate` 拉取后按通用逻辑聚合；`fields`/`health` 实现。支持 `X-Scope-OrgID`、Bearer token、超时；错误消息不含 token。
   - `ClickHouseSource(name="clickhouse")`：HTTP 接口 `POST {url}`，表/库名严格正则校验；参数化查询（`param_*` 占位符），服务/级别 IN、关键词 `positionCaseInsensitive`、`FieldFilter` 翻译（含 `attrs.*` → `JSONExtractString`）、排序/limit；`JSONEachRow` 解析为 `LogEvent`；`aggregate` 用 `GROUP BY` 聚合查询；`health` GET `/ping`；只读 SELECT，禁止任意 SQL。
   - 配置：`loki_base_url`、`loki_tenant_id`、`loki_token`、`loki_timeout_seconds`、`loki_max_range_hours`、`clickhouse_url`、`clickhouse_database`、`clickhouse_table`、`clickhouse_user`、`clickhouse_password`、`clickhouse_timeout_seconds`、`clickhouse_max_range_hours`；`build_registry` 按配置注册（默认不启用，现有行为不变）。
4. 文档：README 当前阶段/路线图、配置表、Web 控制台、IM 机器人、日志源接入说明。

**非目标（本轮不做）**

- 向量化 runbook / case memory / 知识分析员（P7b）。
- 新语言 tree-sitter 符号提取与堆栈解析（P7b）。
- ES/OpenSearch、SLS/CLS 适配器（P7b）。
- Web 前端构建链（React/Vite）与登录/OIDC；Token 仍为静态 Bearer/Header。
- IM 平台加密回调/卡片交互（先做通用文本协议与 Slack 兼容文本）。
- 新数据库迁移（IM 复用 `agent_runs`；Web 无状态）。

**反目标（做成这样算失败）**

- 控制台使用 `innerHTML` 拼接报告/日志内容导致 XSS；或引入外部 CDN 脚本。
- IM 入站不验签、跳过生产 fail-closed、未忽略 bot 自身消息产生自循环。
- 适配器拼接原始查询字符串（Loki 接受任意 LogQL/ClickHouse 接受裸 SQL）；token/password 进入 URL、日志或错误消息。
- 默认启用新源导致现有部署行为/健康检查变化；`build_registry` 未配置时行为改变。
- 新增源不支持时间窗上限/超时/limit 约束。

## 3. 约束

- 新 `.py` 文件头 `@File/@Time(2026-12-20)/@Author(Xiong Jie)/@Desc`；静态文件随包发布。
- 无新增运行时依赖（httpx/已有库）；`ruff check .`、`mypy src`、`pytest` 全绿。
- 适配器只读、参数化/白名单构造查询；错误脱敏；跨租户/限流与既有接口一致。
- 提交中文、只署本人、无协作者尾注；功能分支开发。

## 4. 关键决策

| 决策点 | 选定 | 备选与放弃理由 |
|---|---|---|
| 控制台技术 | 原生 HTML/CSS/ES module JS 静态文件，FastAPI `StaticFiles` 挂载 `/console` | React/Vite：引入 Node 构建与产物管理，超出本阶段；服务端模板：交互弱 |
| 控制台认证 | 复用 `X-Tenant-Id` + 可选 `Authorization: Bearer`，存 `sessionStorage` | 新登录系统：非目标；localStorage：持久化风险更高 |
| 控制台渲染安全 | 全部 `textContent` 构造 DOM，无 `innerHTML`/`eval`；CSP meta | 字符串模板：XSS 风险 |
| IM 入站协议 | `generic` + `slack` 兼容；HMAC 复用 `signing.py`（`X-Logagent-Timestamp/Signature`） | 专用 SDK/加解密回调：范围过大；不验签：安全反目标 |
| IM 回复方式 | 复用 `run_chat` 异步执行；`input.im_reply` 携带目标；完成后 POST `im_reply_webhook_url` | 同步等待结果：超时风险；不回复：机器人不可用 |
| IM 循环防护 | Slack 事件含 `bot_id`/`subtype=="bot_message"` 直接返回 ignored；回复失败只记 warning | 无防护：bot 回复触发新消息死循环 |
| Loki 映射 | LogQL 仅由 DSL 生成（label 正则 + 关键词行过滤），响应解析后 `apply_query` 精确过滤/排序/limit | 接受外部 LogQL：注入风险；完全服务端过滤：结构化字段/过滤器映射复杂且易错 |
| ClickHouse 映射 | HTTP `param_*` 参数化 SQL；标识符（库/表/列路径）正则白名单；固定只读 SELECT 模板 | 字符串拼接：SQL 注入；引入 driver 依赖：超出零新依赖约束 |
| 适配器启用 | 显式配置 URL 才注册；默认无变化 | 默认内置端点：改变现有部署/测试行为 |
| 新语言/runbook | 留到 P7b | 本轮聚焦入口与日志源，控制交付规模 |

## 5. 组件设计

### 5.1 Web 控制台（`src/logagent/web/static/`）

- `index.html`：CSP meta（`default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:`）、连接设置（租户/Token）、主导航（事故/对话）、事故列表与详情容器、对话面板；无内联脚本/样式。
- `styles.css`：CSS 变量主题（亮/暗 `prefers-color-scheme`）、响应式布局、状态徽章、卡片、表格、表单与按钮、移动端单列。
- `app.js`：
  - `api(path, options)` 统一 fetch：`X-Tenant-Id`、可选 `Authorization: Bearer`、JSON 解析、错误提取 `detail`。
  - 事故：`GET /v1/incidents?status=`、`GET /v1/incidents/{id}`、`POST .../analyze`、`POST .../review`、`POST .../feedback`、`GET .../feedback`；渲染报告（summary/impact/actions/confidence/missing/review）、假设列表（标题/类别/置信度/机制/证据 ID/verification）、证据目录（id/kind/source/locator/excerpt）、反馈表单与历史。
  - 对话：`POST /v1/chat` → 轮询 `GET /v1/chat/{run_id}`（1.5s，最多 80 次）渲染 answer 对象（answer/evidence_ids/confidence/follow_ups/missing_evidence）与状态/错误。
  - 所有服务端文本 `textContent` 渲染；按钮状态与错误提示。
- `api/app.py`：`Path(__file__).resolve().parent.parent / "web" / "static"`；`app.mount("/console", StaticFiles(directory=..., html=True), name="console")`；`/` 返回 `console: "/console/"`。注意挂载在路由后仍可匹配；测试确认 `/console/`、`/console/app.js`、`/console/styles.css`。

### 5.2 IM 机器人

- `config.py`：`im_bot_secret: str | None = None`、`im_reply_webhook_url: str | None = None`、`im_reply_timeout_seconds: float = 10.0`。
- `im/bot.py`：
  - `IMMessage(BaseModel)`: `provider`, `text`, `conversation_id`, `user`, `service`, `since`.
  - `IMReply(BaseModel)`: `provider`, `conversation_id`, `run_id`, `text`, `evidence_ids`, `confidence`, `status`.
  - `normalize_im_payload(provider, payload)`：`generic` 取 `text/message`、`conversation_id/channel`、`user/from`、可选 `service/since`，空文本/会话报 `IMMessageError`；`slack` 支持直接消息对象或 `event` 包装（`text/channel/user`，过滤空/`bot_id`/`bot_message`/`subtype=="bot_message"` 返回 `None`），`<@U...>` mention 截断剥离？保留文本但去掉前导 `<@...>`；未知 provider 报错。
  - `build_reply_text(output, error)`：成功取 `output.answer`、`evidence_ids`、`confidence` 拼装中文文本（`redact` + 截断 3500 字）；失败返回"排查失败，请稍后重试或联系管理员"（不透出内部错误细节）。
  - `send_im_reply(settings, reply, *, client=None)`：`im_reply_webhook_url` 为空直接返回 False；`slack` 发 `{"channel": conversation_id, "text": reply.text}`，`generic` 发 `reply.model_dump(mode="json")`；2xx 返回 True；HTTP 错误/非 2xx 记 warning 返回 False（不抛异常）。
- `api/routes/im.py`：`POST /v1/im/{provider}`：
  - 请求体大小限制 `webhook_max_body_bytes`（Content-Length 预检 + 实际长度 413）；JSON 对象校验 400。
  - `provider=="slack"` 且 `payload.type=="url_verification"`：验签通过后返回 `200 {"challenge": ...}`。
  - HMAC：`im_bot_secret` 非空时要求 `X-Logagent-Timestamp` + `X-Logagent-Signature`，`verify_signature` 失败 401；未配置时生产返回 503，开发跳过并 `record_audit(action="im.signature_skipped")`。
  - `normalize_im_payload` 返回 `None`（bot 自身/空事件）→ `200 {"ignored": True}`；错误 → 400。
  - LLM 未配置 → 503（同 chat）；创建 `AgentRun`（`kind="im"`, `input={question, service, since, until: None, im_reply:{provider, conversation_id, user}}`）；`record_audit(action="im.message_received", detail={provider, conversation_id, user, run_id})`；入队 `run_chat`（`job_id=f"chat:{run.id}"`）；队列失败标记 failed + 503。
  - 返回 202 `{"run_id", "status", "reply": "queued"}`。
- `worker/main.py` `run_chat` finally：在持久化结果后若 `im_reply` 存在，调用 `build_im_reply` + `send_im_reply`，异常仅 warning。
- `api/app.py` include im router。

### 5.3 Loki 适配器（`src/logagent/sources/loki.py`）

```python
class LokiSource(LogSource):
    def __init__(self, base_url: str, *, name="loki", tenant_id=None, token=None,
                 timeout=10.0, max_range_hours=168, service_label="service",
                 level_label="level", host_label="host",
                 client: httpx.AsyncClient | None = None) -> None: ...
```
- 校验 base_url `http(s)://`；headers：`X-Scope-OrgID`（tenant_id）、`Authorization: Bearer <token>`（token）。
- `_build_logql(query) -> str`：`f'{{{service_label}=~"{regex}"'` + 若有 levels 追加 `, {level_label}=~"a|b"`；未提供服务用 `service_label=~".+"`；levels 使用规范化后的级别并转义 regex 特殊字符。闭合 `}` 后每个 keyword 追加 ` |~ "(?i)<regex_escaped>"`。过滤/排序由响应后 `apply_query` 完成（服务端 `limit = min(max(query.limit * 5, 200), 5000)`，`direction = "backward" if order=="desc" else "forward"`）。
- `search(query)`：POST `{base}/loki/api/v1/query_range`，`data={"query":..., "start": str(ns), "end": str(ns), "limit": str(server_limit), "direction": ...}`；非 2xx 抛 `RuntimeError("loki query failed: HTTP <code>")`；`httpx.HTTPError`/`ValueError` → `RuntimeError("loki request failed: <ExcType>")`（不含 token/URL 用户信息）。解析 `data.result` streams：每条 stream labels + values `[ [ns, line], ... ]`；`ts = datetime.fromtimestamp(int(ns)/1e9, tz=UTC)`；`service/level/host` 取 labels（未配置 label 可空）；`trace_id` 取 labels `trace_id`；其余 labels 入 `attrs`；若 line 是 JSON 对象，提取常见字段（message/msg/log、level、service、trace_id、host）与 attrs 合并，labels 优先；`id = f"{name}:{ns}:{sha1(line)[:8]}"`；`raw=line`。对全部条目 `apply_query(events, query)` 返回。
- `aggregate(query, group_by)`：以 `limit=5000` 拉取匹配条目后 `aggregate_events(events, query, group_by)`（注意 query.limit 可能较小，聚合内部忽略 limit 使用全部匹配；`aggregate_events` 仅过滤不截断，需用 filter 后的完整列表；`search` 用 limit 5000 时 query.limit 会被 `apply_query` 截断——聚合改为 `_fetch_events(query)` 不做 apply_query limit，只用 `filter_events` 过滤再 `aggregate_events`）。
- `fields(service=None)`：返回 `ts/service/level/message/trace_id/host/attrs` 基础 `FieldInfo`；`health()`：GET `{base}/ready` 2xx → True，异常/非2xx False。
- capabilities：`search=True, aggregate=True, tail=False, field_schema=True, max_range_hours=self._max_range_hours`；若 `query.end-query.start > max_range_hours` 抛 `ValueError`（与 chip 约束一致，log_tools 已先收缩；直接调用也保护）。

### 5.4 ClickHouse 适配器（`src/logagent/sources/clickhouse.py`）

```python
class ClickHouseSource(LogSource):
    def __init__(self, base_url: str, *, name="clickhouse", database="default",
                 table="logs", user=None, password=None, timeout=10.0,
                 max_range_hours=168, client: httpx.AsyncClient | None = None) -> None: ...
```
- 标识符校验：数据库 `^[A-Za-z_][A-Za-z0-9_]*$`，表 `^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$`，字段路径 `^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$`（用于 attrs 路径/过滤字段）；非法抛 `ValueError`。列固定：`id, ts, service, level, message, trace_id, host, attrs`（attrs 为 JSON 字符串列）。
- 基础列映射 `{"service":"service","level":"level","message":"message","trace_id":"trace_id","host":"host","ts":"ts","id":"id"}`；`attrs.x.y` → `JSONExtractString(attrs, 'x.y')`（路径校验后单引号转义？路径仅字母数字下划线点，安全）；未知字段 → `JSONExtractString(attrs, '<field>')`。
- `_build_where(query) -> (sql, params)`：参数名 `p_start/p_end` ISO 字符串用 `toDateTime64({p_start:String}, 3, 'UTC')`；`ts >= ... AND ts <= ...`；services `service IN ({s0:String},...)` 参数 `param_s0` 等；levels 用规范化列表 IN；keywords `positionCaseInsensitive(concat(message, ' ', attrs), {k0:String}) > 0`；filters：
  - EQ `lower(expr) = lower({p:String})`；NE `lower(expr) != lower(...)`；CONTAINS `positionCaseInsensitive(expr, {p:String}) > 0`；PREFIX `startsWith(lower(expr), lower({p:String}))`；IN 多参数 OR/IN；RANGE `expr >= {lo:String} AND expr <= {hi:String}`（参数为 `str(value)`；非 list/tuple/len2 抛 ValueError）。
  - 值参数统一 `str`；`None` EQ → `expr IS NULL`? 简化: `expr = ''`? Contract likely not tests None; handle EQ value None -> `expr IS NULL`? JSONExtractString returns '' not null; use `expr = ''`? For SQL column null maybe. Skip; use param `""`.
- `search(query)`: `SELECT id, ts, service, level, message, trace_id, host, attrs FROM {db}.{table} WHERE ... ORDER BY ts {ASC|DESC} LIMIT {p_limit:UInt32}`; POST `{base_url}/`? Use `url = f"{base}/"` with params `{"database": database, "default_format":"JSONEachRow", **{f"param_{k}": v}}`; body SQL UTF-8; headers `X-ClickHouse-User`/`X-ClickHouse-Key` 非空时设置；非2xx 抛 `RuntimeError("clickhouse query failed: HTTP <code>")`；`httpx.HTTPError` -> type only. 解析逐行 JSON；`ts` 用 `parse_time`/`datetime.fromisoformat` ensure_utc；`attrs` json.loads 若 dict 否则 `{}`；`level=normalize_level`；`message` str；`raw` 存原始行 JSON? store message or raw row string? set `raw=line` (JSON line); id str or None.
- `aggregate(query, group_by)`: validate group fields <=3 else ValueError? Similar log_tools max 3; build `SELECT expr AS g0, count() AS c FROM ... WHERE ... GROUP BY g0 [,...] ORDER BY c DESC LIMIT 100`; parse JSONEachRow `{"g0":"payment-api","c":2}`; Bucket key maps original group_by names; count int.
- `fields`: basic FieldInfo list; `health`: GET `{base}/ping` returns status 200 and text strip == "Ok."; catch.
- capabilities search/aggregate/field_schema True max_range_hours; window enforcement as Loki.
- `close`? LogSource no close; AsyncClient owns; fine.

### 5.5 配置与注册（`config.py` / `sources/__init__.py`）

Config 字段（默认全部 `None`/关闭）：
```python
loki_base_url: str | None = None
loki_tenant_id: str | None = None
loki_token: str | None = None
loki_timeout_seconds: float = 10.0
loki_max_range_hours: int = 168
clickhouse_url: str | None = None
clickhouse_database: str = "default"
clickhouse_table: str = "logs"
clickhouse_user: str | None = None
clickhouse_password: str | None = None
clickhouse_timeout_seconds: float = 10.0
clickhouse_max_range_hours: int = 168
```
`build_registry`：按顺序 Fake（如启用）、File（如配置）、Loki（如配置）、ClickHouse（如配置）；未配置不创建。

## 6. 验收标准

1. `pytest` 全绿（新增 console、IM、Loki、ClickHouse、配置测试）；`ruff check .`、`mypy src` 通过；既有 321 测试不回归。
2. 控制台：`/console/` 200 且含 CSP；静态资源 200；无 `innerHTML`/外部 URL；JS/CSS/HTML 关键功能存在；`/` 返回 console 路径。
3. IM：`generic`/`slack` 消息归一化、验签/401、prod 无密钥 503、LLM 未配置 503、413/400、bot 忽略 200、Slack challenge、入队与 `AgentRun.input.im_reply`、审计；回复文本脱敏/截断，`send_im_reply` 对 generic/slack 的 payload、2xx/失败行为（respx）；worker 回复路径可测。
4. Loki：LogQL 仅由 DSL 生成、headers、参数/limit/direction、streams 解析、过滤/排序/limit、聚合、字段/健康、错误脱敏、窗口上限。
5. ClickHouse：标识符校验、参数化 SQL、headers、JSONEachRow 解析、过滤翻译（EQ/NE/CONTAINS/PREFIX/IN/RANGE/attrs）、聚合、排序/limit、健康、错误脱敏、窗口上限。
6. 配置默认不启用新源；显式配置后 `build_registry` 注册对应源；README 配置表、控制台/IM/日志源章节与路线图更新。

## 7. 留给实施者的决定

- 控制台视觉细节与文案（保持离线、无外部资源、CSP 严格）。
- 控制台轮询间隔/次数、IM 文本格式与截断长度。
- Loki/ClickHouse 字段别名默认值（文档明确 `service`/`level`/`host` 列/标签约定）。
- 测试 mock 响应构造与断言粒度。
