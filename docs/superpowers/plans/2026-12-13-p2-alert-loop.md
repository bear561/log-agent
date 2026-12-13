# P2 告警闭环 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现告警 Webhook 的安全接入、归一化、指纹去重与风暴抑制、事故生命周期、通知投递（重试 + 死信）和可查询审计，达到「重复告警只建一个事故、风暴不放大、审计可查」。

**Architecture:** Webhook 路由只做大小限制、HMAC 校验与 JSON 解析；`AlertIngestService` 在一个事务内完成归一化 → 幂等 → 指纹去重 → 事故写入 → 审计/通知投递落库；通知由 Arq 任务异步发送，失败按退避重试，超限进入 `dead` 死信；所有写路径统一记录 `audit_logs`，通过租户隔离的 `/v1/audit` 查询。

**Tech Stack:** FastAPI、SQLAlchemy 2.0、Alembic、Pydantic v2、Arq、Redis、httpx、pytest（SQLite + fakeredis + respx）。

**Spec:** `plan.md` §5（告警闭环与降噪）、§7（安全与合规）、§11 的 P2 里程碑。冲突时以 `plan.md` 为准。

## Global Constraints

- 每个 `.py` 文件必须带统一头注释：`@File`、`@Time`、`@Author`（Xiong Jie）、`@Desc`；新文件 `@Time` 使用 `2026-12-13`。
- Python 3.11；行宽 100；所有公开函数写类型标注；`ruff check .`、`mypy src` 必须通过。
- 时间一律 UTC：入参用 `ensure_utc`/`parse_time`，存储用 `DateTime(timezone=True)`，禁止裸 `datetime.now()`。
- 所有业务表带 `tenant_id`；所有查询必须同时过滤 `tenant_id`，跨租户一律 404。
- 不新增运行时依赖；HTTP 用现有 `httpx`，队列用现有 `arq`/`redis`。
- Webhook 负载、标签、注解一律视为不可信数据：限制大小、做 PII 脱敏、不得拼接成 SQL/命令/提示词指令。
- 数据库结构变更必须通过 Alembic；禁止生产手工改表。
- 测试只依赖 SQLite 内存库、fakeredis、respx；不依赖 Docker 的测试必须在 CI 中可跑。
- 每个任务结束前跑该任务的定向测试；提交信息使用 Conventional Commits（`feat:`/`test:`/`docs:`）。

## P2 范围说明（非目标）

本计划按 `plan.md` §11 的 **P2 行**验收。以下 §5 能力明确不属于 P2，避免范围蔓延：

- 日志模板聚类（Drain3）、新增模板检测、日报巡检 → P5；
- 事故分析重跑、人工反馈闭环、跨事故合并 → 依赖 P4 的分析产物，P4/P7；
- 多副本共享的分布式令牌桶 → P2 提供进程内令牌桶；跨副本限流由网关或 P5 加固；
- 原始告警附件存 MinIO → P6 存储加固，P2 只存脱敏后的结构化快照。

## Review Focus

以下是 spec 未逐条列出、但最可能伤害真实使用者的输入/故障；每个都在归属任务里有对应测试：

1. 同一 Webhook 并发重复投递（同 idempotency key）必须只创建一个事故并返回 replay，不得 500。→ Task 7。
2. 一个多告警 Webhook 中任一告警非法/过大时必须整包 400，不能写半批数据。→ Task 1、Task 7、Task 8。
3. 去重窗口过期或事故已关闭后，相同指纹必须新建事故；风暴计数按窗口滚动复位，不能永久抑制。→ Task 4、Task 7。
4. 生产环境未配置 HMAC 密钥、签名错误或时间戳超出容差时必须拒绝且不落库。→ Task 5、Task 8。
5. 通知渠道持续失败时必须在有限次重试后进入 `dead` 死信并留下审计证据，不能无限重试或静默丢弃。→ Task 6、Task 10。

---

### Task 1: 告警模型、归一化与指纹

**Files:**
- Modify: `src/logagent/config.py`
- Modify: `src/logagent/models/incident.py`
- Create: `src/logagent/models/alert.py`
- Create: `src/logagent/incidents/__init__.py`
- Create: `src/logagent/incidents/normalize.py`
- Create: `src/logagent/incidents/fingerprint.py`
- Test: `tests/unit/test_alert_normalize.py`
- Test: `tests/unit/test_fingerprint.py`

**Interfaces:**
- Produces（后续任务使用）：

```python
# src/logagent/models/alert.py
class AlertDecision(StrEnum):
    CREATED = "created"; DEDUPED = "deduped"; SUPPRESSED = "suppressed"; REPLAY = "replay"

class IngestOutcome(BaseModel):
    incident_id: str
    fingerprint: str
    decision: AlertDecision
    status: str
    occurrence_count: int
    storm: bool = False

class IngestBatchResult(BaseModel):
    received: int
    results: list[IngestOutcome]
    delivery_ids: list[str] = Field(default_factory=list, exclude=True)

# src/logagent/incidents/normalize.py
class AlertNormalizationError(ValueError): ...
class UnsupportedProvider(AlertNormalizationError): ...

def normalize_alerts(
    provider: str,
    payload: dict[str, Any],
    *,
    now: datetime | None = None,
    max_alerts: int = 100,
) -> list[AlertPayload]: ...

# src/logagent/incidents/fingerprint.py
def compute_fingerprint(tenant_id: str, alert: AlertPayload) -> str: ...
```

- `AlertPayload` 新增字段：`event_key: str | None = None`（provider 原生 fingerprint/事件 ID）。
- `config.Settings` 新增字段（默认值逐字照抄）：

```python
webhook_secret: str | None = None
webhook_signature_tolerance_seconds: int = 300
webhook_max_body_bytes: int = 1_048_576
alert_dedupe_window_minutes: int = 30
alert_storm_threshold: int = 20
alert_max_per_payload: int = 100
alert_rate_limit_per_minute: int = 600
alert_rate_limit_burst: int = 100
notification_channels: list[str] = Field(default_factory=lambda: ["log"])
notify_webhook_url: str | None = None
notify_webhook_secret: str | None = None
notification_timeout_seconds: float = 10.0
notification_max_attempts: int = 5
```

**归一化规则（精确）：**
- provider 只接受 `"alertmanager"`、`"grafana"`、`"generic"`；其他抛 `UnsupportedProvider`。
- payload 必须是 `dict`；告警列表必须是非空 `list` 且长度 ≤ `max_alerts`，否则 `AlertNormalizationError`。
- 每条告警：
  - `name` = `labels["alertname"]` 或 `item["name"]` 或 `"unknown"`。
  - `service` = `labels["service"]` → `labels["app"]` → `labels["job"]` → `None`。
  - `severity` = `labels["severity"]` 或 `"warning"`。
  - `status` = `item["status"]` 或 payload 顶层 `status` 或 `"firing"`；只接受 `firing`/`resolved`，其他归为 `firing`。
  - `starts_at` = `item["startsAt"]` 或 `item["starts_at"]`，解析失败/缺失时用 `now or utcnow()`。
  - `event_key` = `item["fingerprint"]` 或 `item["event_id"]` 或 `labels["fingerprint"]`。
  - `raw` 只保存脱敏后的结构化快照：`{"labels": ..., "annotations": ..., "status": ..., "starts_at": iso}`，不保存原始任意结构。
- 所有 label/annotation 值：标量转字符串，非标量丢弃；label 值截断 2048 字符，annotation 值截断 8192 字符；两者都经 `logagent.llm.redact.redact()` 脱敏。
- 单个 payload 先完成全部归一化，再返回；任何一条非法都整体抛错（不允许半批写入）。

**指纹规则（精确）：**
- 忽略易变标签 `severity`；其余 label 按 key 排序。
- 输入串：`"\x1f".join([tenant_id, service or "", name, *[f"{k}={v}" for k, v in sorted_labels]])`。
- 返回 `hashlib.sha1(payload.encode("utf-8")).hexdigest()`（40 字符）。

- [ ] **Step 1: 写归一化的失败测试**

```python
# tests/unit/test_alert_normalize.py
from datetime import UTC, datetime

import pytest

from logagent.incidents.normalize import (
    AlertNormalizationError,
    UnsupportedProvider,
    normalize_alerts,
)

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def test_alertmanager_group_maps_each_alert():
    payload = {
        "version": "4",
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "fingerprint": "am-1",
                "labels": {"alertname": "HighErrorRate", "severity": "critical",
                           "service": "payment-api", "instance": "10.0.0.1:8080"},
                "annotations": {"summary": "错误率升高"},
                "startsAt": "2026-12-13T11:50:00Z",
            },
            {
                "status": "resolved",
                "labels": {"alertname": "Latency", "service": "order-api",
                           "severity": "warning"},
                "annotations": {},
                "startsAt": "2026-12-13T11:00:00Z",
            },
        ],
    }
    alerts = normalize_alerts("alertmanager", payload, now=NOW)
    assert len(alerts) == 2
    assert alerts[0].name == "HighErrorRate"
    assert alerts[0].service == "payment-api"
    assert alerts[0].severity == "critical"
    assert alerts[0].event_key == "am-1"
    assert alerts[0].starts_at == datetime(2026, 12, 13, 11, 50, tzinfo=UTC)
    assert alerts[1].status == "resolved"
    assert alerts[1].event_key is None


def test_grafana_and_generic_single_alert():
    grafana = {
        "status": "firing",
        "alerts": [{"status": "firing", "labels": {"alertname": "DiskFull",
                   "service": "db", "severity": "high"},
                   "annotations": {}, "startsAt": "2026-12-13T11:00:00Z"}],
    }
    generic = {"name": "QueueBacklog", "service": "worker",
               "severity": "warning", "starts_at": "2026-12-13T10:00:00Z",
               "labels": {"queue": "mail"}, "annotations": {"runbook": "https://x"}}
    assert normalize_alerts("grafana", grafana, now=NOW)[0].name == "DiskFull"
    alert = normalize_alerts("generic", generic, now=NOW)[0]
    assert alert.name == "QueueBacklog"
    assert alert.labels["queue"] == "mail"


def test_missing_start_time_uses_injected_now():
    alert = normalize_alerts(
        "generic", {"name": "X", "labels": {}, "annotations": {}}, now=NOW
    )[0]
    assert alert.starts_at == NOW


def test_values_are_redacted_and_truncated():
    alert = normalize_alerts(
        "generic",
        {
            "name": "Leak",
            "labels": {"email": "a@b.com", "long": "x" * 5000},
            "annotations": {"phone": "13800138000", "long": "y" * 9000},
        },
        now=NOW,
    )[0]
    assert "[REDACTED:email]" in alert.labels["email"]
    assert "[REDACTED:phone]" in alert.annotations["phone"]
    assert len(alert.labels["long"]) == 2048
    assert len(alert.annotations["long"]) == 8192
    assert "[REDACTED:phone]" in alert.raw["annotations"]["phone"]


def test_invalid_payloads_raise_before_any_result():
    with pytest.raises(UnsupportedProvider):
        normalize_alerts("pagerduty", {"alerts": [{}]}, now=NOW)
    with pytest.raises(AlertNormalizationError):
        normalize_alerts("alertmanager", {"alerts": []}, now=NOW)
    with pytest.raises(AlertNormalizationError):
        normalize_alerts(
            "alertmanager",
            {"alerts": [{"labels": {"alertname": "x"}}] * 101},
            now=NOW,
            max_alerts=100,
        )
```

- [ ] **Step 2: 运行并确认失败**

Run: `uv run pytest tests/unit/test_alert_normalize.py -v`
Expected: FAIL（`ModuleNotFoundError: logagent.incidents`）

- [ ] **Step 3: 实现模型、配置与归一化**

按上面的接口与规则实现 `models/alert.py`、`incidents/normalize.py`，并修改 `components` 入参。归一化内部先构造全部 `AlertPayload`，再返回；脱敏在截断之后执行。

- [ ] **Step 4: 运行归一化测试**

Run: `uv run pytest tests/unit/test_alert_normalize.py -v`
Expected: PASS

- [ ] **Step 5: 写指纹的失败测试**

```python
# tests/unit/test_fingerprint.py
from datetime import UTC, datetime

from logagent.incidents.fingerprint import compute_fingerprint
from logagent.models.incident import AlertPayload


def _alert(**overrides):
    data = {
        "source": "alertmanager",
        "name": "HighErrorRate",
        "service": "payment-api",
        "severity": "critical",
        "labels": {"alertname": "HighErrorRate", "service": "payment-api",
                   "instance": "a", "severity": "critical"},
        "starts_at": datetime(2026, 12, 13, 11, 0, tzinfo=UTC),
    }
    data.update(overrides)
    return AlertPayload(**data)


def test_fingerprint_is_label_order_independent_and_ignores_severity():
    a = _alert(labels={"alertname": "HighErrorRate", "service": "payment-api",
                       "instance": "a", "severity": "critical"})
    b = _alert(labels={"instance": "a", "severity": "warning",
                       "service": "payment-api", "alertname": "HighErrorRate"})
    assert compute_fingerprint("t1", a) == compute_fingerprint("t1", b)
    assert len(compute_fingerprint("t1", a)) == 40


def test_fingerprint_changes_with_tenant_service_name_or_label():
    base = compute_fingerprint("t1", _alert())
    assert compute_fingerprint("t2", _alert()) != base
    assert compute_fingerprint("t1", _alert(service="order-api")) != base
    assert compute_fingerprint("t1", _alert(name="Latency")) != base
    assert compute_fingerprint(
        "t1", _alert(labels={"alertname": "HighErrorRate", "service": "payment-api",
                             "instance": "b", "severity": "critical"})
    ) != base
```

- [ ] **Step 6: 运行并确认失败**

Run: `uv run pytest tests/unit/test_fingerprint.py -v`
Expected: FAIL（`ImportError` 或 `compute_fingerprint` 不存在）

- [ ] **Step 7: 实现指纹并运行两个测试**

Run: `uv run pytest tests/unit/test_alert_normalize.py tests/unit/test_fingerprint.py -v`
Expected: PASS

- [ ] **Step 8: 跑静态检查与提交**

Run: `uv run ruff check src tests && uv run mypy src`
Expected: 无错误

```bash
git add src/logagent/config.py src/logagent/models/incident.py src/logagent/models/alert.py \
  src/logagent/incidents/__init__.py src/logagent/incidents/normalize.py \
  src/logagent/incidents/fingerprint.py tests/unit/test_alert_normalize.py \
  tests/unit/test_fingerprint.py
git commit -m "feat(alerts): normalize webhook alerts and compute fingerprints"
```

---

### Task 2: 告警/通知持久化模型、审计服务与迁移

**Files:**
- Modify: `src/logagent/storage/models.py`
- Modify: `src/logagent/storage/__init__.py`
- Create: `src/logagent/observability/audit.py`
- Create: `migrations/versions/0002_alert_loop.py`
- Modify: `tests/conftest.py`（新增共享 SQLite fixture）
- Test: `tests/unit/test_alert_storage.py`
- Test: `tests/unit/test_audit.py`

**Interfaces:**
- `storage.models.Incident` 新增列（除注明外均 `nullable=False`）：

```text
occurrence_count: int        default 1, server_default "1"
storm_count: int             default 1, server_default "1"
storm_window_start: datetime default utcnow, server_default now()
last_seen_at: datetime       default utcnow, server_default now()
alert_name: str | None       String(255)
source: str | None           String(64)
labels: dict | None          JSONType
annotations: dict | None     JSONType
raw_alert: dict | None       JSONType
acknowledged_at: datetime | None
closed_at: datetime | None
storm_notified_at: datetime | None
```

- 新表 `alert_events`：`id`、`tenant_id`、`provider`、`idempotency_key`(128)、`fingerprint`(64)、`incident_id`(FK `incidents.id` ON DELETE CASCADE, NOT NULL)、`source_event_key`(128, nullable)、`decision`(32)、`payload`(JSONType)、`received_at`。Unique `(tenant_id, idempotency_key)`；索引 `(tenant_id, received_at)`、`(incident_id)`。
- 新表 `notification_deliveries`（继承 `TimestampMixin`）：`id`、`tenant_id`、`incident_id`(FK CASCADE)、`channel`(64)、`event`(64)、`idempotency_key`(255)、`status`(32, 默认 `pending`)、`attempts`(int, 默认 0)、`next_attempt_at`(默认 utcnow)、`last_error`(Text)、`payload`(JSONType)、`sent_at`(nullable)。Unique `(tenant_id, idempotency_key)`；索引 `(status, next_attempt_at)`、`(incident_id)`。
- `observability.audit.record_audit`：

```python
def record_audit(
    db: Session, *, tenant_id: str, actor: str, action: str,
    resource_type: str | None = None, resource_id: str | None = None,
    detail: dict[str, Any] | None = None, ip: str | None = None,
) -> AuditLog: ...
```

- `tests/conftest.py` 新增（供后续任务复用）：

```python
@pytest.fixture
def sqlite_engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return engine

@pytest.fixture
def session_factory(sqlite_engine):
    return sessionmaker(bind=sqlite_engine, expire_on_commit=False, autoflush=False)

@pytest.fixture
def session_scope_factory(session_factory):
    @contextmanager
    def scope():
        session = session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
    return scope
```

- [ ] **Step 1: 写模型约束/默认值的失败测试**

```python
# tests/unit/test_alert_storage.py
from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import IntegrityError

from logagent.storage.models import AlertEvent, Incident, NotificationDelivery

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def _incident(session, tenant="t1", fingerprint="f" * 40):
    incident = Incident(tenant_id=tenant, fingerprint=fingerprint, title="x",
                        status="open", severity="warning",
                        window_start=NOW, window_end=NOW)
    session.add(incident)
    session.flush()
    return incident


def test_incident_alert_defaults(session_factory):
    with session_factory() as session:
        incident = _incident(session)
        assert incident.occurrence_count == 1
        assert incident.storm_count == 1
        assert incident.last_seen_at is not None
        assert incident.storm_window_start is not None


def test_alert_event_idempotency_is_unique(session_factory):
    with session_factory() as session:
        incident = _incident(session)
        common = dict(tenant_id="t1", provider="generic", idempotency_key="k1",
                      fingerprint="f" * 40, incident_id=incident.id,
                      decision="created", payload={})
        session.add(AlertEvent(**common))
        session.commit()
        session.add(AlertEvent(**common))
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


def test_notification_delivery_idempotency_is_unique(session_factory):
    with session_factory() as session:
        incident = _incident(session)
        common = dict(tenant_id="t1", incident_id=incident.id, channel="log",
                      event="incident_created", idempotency_key="d1",
                      payload={"title": "x"})
        session.add(NotificationDelivery(**common))
        session.commit()
        session.add(NotificationDelivery(**common))
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/unit/test_alert_storage.py -v`
Expected: FAIL（模型/字段不存在）

- [ ] **Step 3: 实现模型、导出与迁移**

按上面的列/表定义修改 `storage/models.py`、`storage/__init__.py`；手写 `migrations/versions/0002_alert_loop.py`，`revision = "0002_alert_loop"`、`down_revision = "0001_initial"`。`upgrade()` 先加 `incidents` 列（新非空列带 `server_default`），再建两张表与索引；`downgrade()` 逆序删除。不要用 autogenerate 覆盖已有 `0001`。

- [ ] **Step 4: 运行模型测试与离线迁移验证**

Run: `uv run pytest tests/unit/test_alert_storage.py -v`
Expected: PASS

Run: `uv run alembic upgrade head --sql`
Expected: 输出包含 `CREATE TABLE alert_events`、`CREATE TABLE notification_deliveries` 与 `ALTER TABLE incidents ADD COLUMN occurrence_count`

- [ ] **Step 5: 写审计服务测试**

```python
# tests/unit/test_audit.py
from logagent.observability.audit import record_audit


def test_record_audit_writes_tenant_scoped_entry(session_factory):
    with session_factory() as session:
        entry = record_audit(
            session, tenant_id="t1", actor="webhook", action="incident.created",
            resource_type="incident", resource_id="i1",
            detail={"fingerprint": "f"}, ip="127.0.0.1",
        )
        session.commit()
        assert entry.id
        assert entry.tenant_id == "t1"
        assert entry.action == "incident.created"
        assert entry.detail == {"fingerprint": "f"}
```

- [ ] **Step 6: 运行测试并提交**

Run: `uv run pytest tests/unit/test_alert_storage.py tests/unit/test_audit.py -v`
Expected: PASS

```bash
git add src/logagent/storage/models.py src/logagent/storage/__init__.py \
  src/logagent/observability/audit.py migrations/versions/0002_alert_loop.py \
  tests/conftest.py tests/unit/test_alert_storage.py tests/unit/test_audit.py
git commit -m "feat(storage): add alert events, notification deliveries and audit writer"
```

---

### Task 3: 事故生命周期状态机

**Files:**
- Modify: `src/logagent/models/alert.py`（新增 `IncidentStatus`）
- Create: `src/logagent/incidents/lifecycle.py`
- Test: `tests/unit/test_incident_lifecycle.py`

**Interfaces:**
- Produces:

```python
# src/logagent/models/alert.py
class IncidentStatus(StrEnum):
    OPEN = "open"; ANALYZING = "analyzing"; ANALYZED = "analyzed"
    ACKNOWLEDGED = "acknowledged"; CLOSED = "closed"

# src/logagent/incidents/lifecycle.py
ALLOWED_TRANSITIONS: dict[IncidentStatus, frozenset[IncidentStatus]]
class InvalidTransition(ValueError): ...
def can_transition(current: IncidentStatus, target: IncidentStatus) -> bool: ...
def ensure_transition(current: IncidentStatus, target: IncidentStatus) -> None: ...
def transition_incident(
    incident: Incident, target: IncidentStatus, *, now: datetime
) -> IncidentStatus: ...   # 返回旧状态
```

- 允许的转换（精确）：

```text
open         -> analyzing, acknowledged, closed
analyzing    -> analyzed, closed
analyzed     -> acknowledged, analyzing, closed
acknowledged -> analyzing, closed
closed       -> open
```

- `transition_incident` 副作用：`acknowledged` 写 `acknowledged_at`；`closed` 写 `closed_at`；`open`（仅从 closed 重开）清空 `acknowledged_at` 与 `closed_at`；其他状态不动这两个时间字段。
- 非法转换抛 `InvalidTransition("invalid transition: open -> closed")` 形式的信息。

- [ ] **Step 1: 写失败测试**

```python
# tests/unit/test_incident_lifecycle.py
from datetime import UTC, datetime

import pytest

from logagent.incidents.lifecycle import (
    InvalidTransition,
    can_transition,
    ensure_transition,
    transition_incident,
)
from logagent.models.alert import IncidentStatus
from logagent.storage.models import Incident

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def _incident(status="open"):
    return Incident(
        tenant_id="t1", fingerprint="f" * 40, title="x", status=status,
        severity="warning", window_start=NOW, window_end=NOW,
    )


def test_allowed_and_forbidden_transitions():
    assert can_transition(IncidentStatus.OPEN, IncidentStatus.ACKNOWLEDGED)
    assert can_transition(IncidentStatus.CLOSED, IncidentStatus.OPEN)
    assert not can_transition(IncidentStatus.OPEN, IncidentStatus.ANALYZED)
    with pytest.raises(InvalidTransition, match="open -> analyzed"):
        ensure_transition(IncidentStatus.OPEN, IncidentStatus.ANALYZED)


def test_transition_sets_and_clears_timestamps():
    incident = _incident()
    assert transition_incident(incident, IncidentStatus.ACKNOWLEDGED, now=NOW) == "open"
    assert incident.status == "acknowledged"
    assert incident.acknowledged_at == NOW
    transition_incident(incident, IncidentStatus.CLOSED, now=NOW)
    assert incident.closed_at == NOW
    transition_incident(incident, IncidentStatus.OPEN, now=NOW)
    assert incident.status == "open"
    assert incident.acknowledged_at is None and incident.closed_at is None
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/unit/test_incident_lifecycle.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现状态机**

实现 `IncidentStatus`、`ALLOWED_TRANSITIONS`、三个函数；`transition_incident` 先校验再改字段。

- [ ] **Step 4: 运行测试并提交**

Run: `uv run pytest tests/unit/test_incident_lifecycle.py -v`
Expected: PASS

```bash
git add src/logagent/models/alert.py src/logagent/incidents/lifecycle.py \
  tests/unit/test_incident_lifecycle.py
git commit -m "feat(incidents): add incident lifecycle state machine"
```

---

### Task 4: 去重与风暴抑制决策

**Files:**
- Create: `src/logagent/incidents/dedupe.py`
- Test: `tests/unit/test_dedupe.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class IncidentSnapshot:
    id: str
    status: str
    severity: str
    occurrence_count: int
    storm_count: int
    storm_window_start: datetime
    last_seen_at: datetime
    window_start: datetime
    window_end: datetime

@dataclass(frozen=True)
class DedupeDecision:
    action: Literal["create", "dedupe", "suppress"]
    occurrence_count: int
    storm_count: int
    storm_window_start: datetime
    window_start: datetime
    window_end: datetime
    severity: str
    storm_started: bool = False

SEVERITY_RANK: dict[str, int]  # critical=4, high=3, warning=2, info=1, 其他=0

def higher_severity(a: str, b: str) -> str: ...

def decide(
    existing: IncidentSnapshot | None,
    alert: AlertPayload,
    *,
    now: datetime,
    dedupe_window: timedelta,
    storm_threshold: int,
) -> DedupeDecision: ...
```

**算法（精确）：**
- 新建条件：`existing is None`、`existing.status == "closed"`、或 `now - existing.last_seen_at > dedupe_window`。
  - 新建：`occurrence_count=1`、`storm_count=1`、`storm_window_start=now`、`window_start=alert.starts_at`、`window_end=now`、`severity=alert.severity`、`action="create"`。
- 合并：
  - `occurrence_count = existing.occurrence_count + 1`。
  - 若 `now - existing.storm_window_start > dedupe_window`：`storm_count=1`、`storm_window_start=now`；否则 `storm_count=existing.storm_count+1`、保持原 `storm_window_start`。
  - `storm_count > storm_threshold` → `action="suppress"`，否则 `"dedupe"`。
  - `storm_started = action == "suppress" and storm_count == storm_threshold + 1`。
  - `window_start = min(existing.window_start, alert.starts_at)`；`window_end = max(existing.window_end, now)`；`severity = higher_severity(...)`。

- [ ] **Step 1: 写失败测试**

```python
# tests/unit/test_dedupe.py
from datetime import UTC, datetime, timedelta

from logagent.incidents.dedupe import IncidentSnapshot, decide
from logagent.models.incident import AlertPayload

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
WINDOW = timedelta(minutes=30)


def _alert(starts_at=NOW, severity="warning"):
    return AlertPayload(source="generic", name="X", service="svc",
                        severity=severity, starts_at=starts_at)


def _snapshot(**kw):
    base = dict(id="i1", status="open", severity="warning", occurrence_count=1,
                storm_count=1, storm_window_start=NOW - timedelta(minutes=5),
                last_seen_at=NOW - timedelta(minutes=5),
                window_start=NOW - timedelta(minutes=5), window_end=NOW)
    base.update(kw)
    return IncidentSnapshot(**base)


def test_create_when_missing_closed_or_stale():
    for existing in (None, _snapshot(status="closed"),
                     _snapshot(last_seen_at=NOW - WINDOW - timedelta(seconds=1))):
        decision = decide(existing, _alert(), now=NOW,
                          dedupe_window=WINDOW, storm_threshold=20)
        assert decision.action == "create"
        assert decision.occurrence_count == 1


def test_dedupe_increments_and_escalates_severity():
    decision = decide(_snapshot(), _alert(severity="critical"), now=NOW,
                      dedupe_window=WINDOW, storm_threshold=20)
    assert decision.action == "dedupe"
    assert decision.occurrence_count == 2
    assert decision.severity == "critical"


def test_storm_threshold_suppresses_after_limit_and_starts_once():
    existing = _snapshot(storm_count=20, storm_window_start=NOW - timedelta(minutes=5))
    decision = decide(existing, _alert(), now=NOW,
                      dedupe_window=WINDOW, storm_threshold=20)
    assert decision.action == "suppress"
    assert decision.storm_count == 21
    assert decision.storm_started is True

    existing = _snapshot(storm_count=21, storm_window_start=NOW - timedelta(minutes=5))
    again = decide(existing, _alert(), now=NOW,
                   dedupe_window=WINDOW, storm_threshold=20)
    assert again.action == "suppress"
    assert again.storm_started is False


def test_storm_counter_resets_after_its_window():
    existing = _snapshot(storm_count=99, storm_window_start=NOW - WINDOW - timedelta(seconds=1))
    decision = decide(existing, _alert(), now=NOW,
                      dedupe_window=WINDOW, storm_threshold=20)
    assert decision.action == "dedupe"
    assert decision.storm_count == 1
    assert decision.storm_window_start == NOW
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/unit/test_dedupe.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现决策函数**

按精确算法实现；`SEVERITY_RANK` 用 `.get(value, 0)`。

- [ ] **Step 4: 运行测试并提交**

Run: `uv run pytest tests/unit/test_dedupe.py -v`
Expected: PASS

```bash
git add src/logagent/incidents/dedupe.py tests/unit/test_dedupe.py
git commit -m "feat(incidents): implement dedupe window and storm suppression"
```

---

### Task 5: HMAC 签名、通知渠道与注册表

**Files:**
- Create: `src/logagent/security/__init__.py`
- Create: `src/logagent/security/signing.py`
- Create: `src/logagent/notifications/__init__.py`
- Create: `src/logagent/notifications/base.py`
- Create: `src/logagent/notifications/webhook.py`
- Create: `src/logagent/notifications/log.py`
- Create: `src/logagent/notifications/registry.py`
- Test: `tests/unit/test_signing.py`
- Test: `tests/unit/test_notification_channels.py`

**Interfaces:**
- Produces：

```python
# security/signing.py
class SignatureError(ValueError): ...
def compute_signature(secret: str, timestamp: str, body: bytes) -> str: ...
def verify_signature(
    secret: str, timestamp: str, body: bytes, signature: str, *,
    now: datetime, tolerance_seconds: int = 300,
) -> None: ...

# notifications/base.py
class NotificationMessage(BaseModel):
    event: str; tenant_id: str; incident_id: str; title: str; text: str
    severity: str; url: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)

class NotificationError(RuntimeError): ...
class NotificationChannel(ABC):
    name: str
    async def send(self, message: NotificationMessage) -> None: ...
    async def aclose(self) -> None: ...

# notifications/webhook.py
class WebhookChannel(NotificationChannel):
    name = "webhook"
    def __init__(self, url: str, *, secret: str | None = None,
                 timeout: float = 10.0,
                 client: httpx.AsyncClient | None = None) -> None: ...

# notifications/registry.py
class NotificationRegistry:
    def __init__(self, channels: list[NotificationChannel] | None = None) -> None: ...
    def get(self, name: str) -> NotificationChannel: ...
    def channels(self) -> list[NotificationChannel]: ...
    async def aclose(self) -> None: ...

def build_notification_registry(settings: Settings) -> NotificationRegistry: ...
```

- 签名算法（精确）：`"sha256=" + hmac.new(secret.encode(), f"{timestamp}.".encode("utf-8") + body, hashlib.sha256).hexdigest()`。
- `verify_signature`：timestamp 必须是 Unix 秒整数；`abs(now.timestamp() - int(timestamp)) > tolerance_seconds` 抛 `SignatureError("timestamp outside tolerance")`；签名用 `hmac.compare_digest`，不匹配抛 `SignatureError("invalid signature")`。
- `WebhookChannel.send`：`json.dumps(message.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":")).encode("utf-8")`；`Content-Type: application/json`；配置 secret 时附加 `X-Logagent-Timestamp` 与 `X-Logagent-Signature`；非 2xx 抛 `NotificationError(f"webhook returned {status}")`；网络异常转换为 `NotificationError`。
- `LogChannel`（`notifications/log.py`）：`name="log"`，用 `structlog.get_logger()` 输出 `notification` 事件。
- `build_notification_registry`：读取 `settings.notification_channels`（空列表等价 `["log"]`）；`"log"` 总是可用；`"webhook"` 需要 `settings.notify_webhook_url`，否则抛 `ValueError("webhook channel requires LOGAGENT_NOTIFY_WEBHOOK_URL")`；未知渠道抛 `ValueError`。

- [ ] **Step 1: 写签名的失败测试**

```python
# tests/unit/test_signing.py
from datetime import UTC, datetime

import pytest

from logagent.security.signing import SignatureError, compute_signature, verify_signature

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
BODY = b'{"alerts":[]}'
TS = str(int(NOW.timestamp()))


def test_signature_roundtrip_and_rejection():
    signature = compute_signature("secret", TS, BODY)
    verify_signature("secret", TS, BODY, signature, now=NOW)
    with pytest.raises(SignatureError, match="invalid signature"):
        verify_signature("wrong", TS, BODY, signature, now=NOW)
    with pytest.raises(SignatureError, match="invalid signature"):
        verify_signature("secret", TS, BODY + b"x", signature, now=NOW)


def test_timestamp_tolerance_and_malformed_values():
    signature = compute_signature("secret", TS, BODY)
    with pytest.raises(SignatureError, match="outside tolerance"):
        verify_signature("secret", TS, BODY, signature,
                         now=NOW, tolerance_seconds=1)
    with pytest.raises(SignatureError):
        verify_signature("secret", "not-a-number", BODY, signature, now=NOW)
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/unit/test_signing.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现签名并运行测试**

Run: `uv run pytest tests/unit/test_signing.py -v`
Expected: PASS

- [ ] **Step 4: 写通知渠道失败测试**

```python
# tests/unit/test_notification_channels.py
import httpx
import pytest
import respx

from logagent.config import Settings
from logagent.notifications.base import NotificationError, NotificationMessage
from logagent.notifications.registry import build_notification_registry
from logagent.notifications.webhook import WebhookChannel
from logagent.security.signing import verify_signature
from datetime import UTC, datetime

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def _message():
    return NotificationMessage(event="incident_created", tenant_id="t1",
                               incident_id="i1", title="HighErrorRate",
                               text="critical on payment-api", severity="critical")


@respx.mock
async def test_webhook_channel_sends_json_and_signature():
    route = respx.post("https://hooks.example/notify").mock(
        return_value=httpx.Response(200)
    )
    channel = WebhookChannel("https://hooks.example/notify", secret="s3cret")
    await channel.send(_message())
    request = route.calls.last.request
    body = request.content
    assert request.headers["content-type"] == "application/json"
    assert b'"incident_id":"i1"' in body
    verify_signature("s3cret", request.headers["x-logagent-timestamp"], body,
                     request.headers["x-logagent-signature"],
                     now=datetime.now(UTC), tolerance_seconds=300)
    await channel.aclose()


@respx.mock
async def test_webhook_channel_raises_on_non_2xx():
    respx.post("https://hooks.example/notify").mock(return_value=httpx.Response(500))
    channel = WebhookChannel("https://hooks.example/notify")
    with pytest.raises(NotificationError, match="500"):
        await channel.send(_message())
    await channel.aclose()


def test_registry_builds_log_and_requires_webhook_url():
    registry = build_notification_registry(
        Settings(_env_file=None, notification_channels=["log"])
    )
    assert registry.get("log").name == "log"
    with pytest.raises(ValueError, match="NOTIFY_WEBHOOK_URL"):
        build_notification_registry(
            Settings(_env_file=None, notification_channels=["webhook"])
        )
    configured = build_notification_registry(
        Settings(_env_file=None, notification_channels=["webhook"],
                 notify_webhook_url="https://hooks.example/notify")
    )
    assert configured.get("webhook").name == "webhook"
```

- [ ] **Step 5: 运行确认失败**

Run: `uv run pytest tests/unit/test_notification_channels.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 6: 实现渠道与注册表并提交**

Run: `uv run pytest tests/unit/test_signing.py tests/unit/test_notification_channels.py -v`
Expected: PASS

```bash
git add src/logagent/security src/logagent/notifications \
  tests/unit/test_signing.py tests/unit/test_notification_channels.py
git commit -m "feat(notifications): add HMAC signing and webhook channel"
```

---

### Task 6: 通知投递服务、重试与死信

**Files:**
- Create: `src/logagent/notifications/service.py`
- Create: `src/logagent/worker/notifications.py`
- Modify: `src/logagent/worker/main.py`
- Modify: `src/logagent/observability/metrics.py`
- Test: `tests/unit/test_notification_delivery.py`

**Interfaces:**
- Produces：

```python
# notifications/service.py
class NotificationService:
    def __init__(self, channels: list[str], *, now: Callable[[], datetime] = utcnow): ...
    def create_for_incident(
        self, db: Session, incident: Incident, *, event: str,
        text: str | None = None,
    ) -> list[str]: ...   # 返回 delivery id，已存在则返回既有 id

def list_due_delivery_ids(db: Session, *, now: datetime, limit: int = 100) -> list[str]: ...

async def deliver_delivery(
    delivery_id: str, *, registry: NotificationRegistry, max_attempts: int,
    session_factory: Callable = session_scope, now: Callable[[], datetime] = utcnow,
) -> str: ...   # -> "sent" | "pending" | "dead" | "missing"

# worker/notifications.py
async def deliver_notification(ctx: dict[str, Any], delivery_id: str) -> None: ...
async def retry_pending_notifications(ctx: dict[str, Any]) -> None: ...
```

- delivery `idempotency_key = f"{incident.id}:{event}:{channel}"`；插入前先查，撞唯一约束时回滚 savepoint 并返回既有 id；新行 `status="pending"`、`attempts=0`、`next_attempt_at=now`。
- 消息构造：`title=incident.title`、`text=text or f"[{incident.severity}] {incident.title}（服务 {incident.service or '-'}）"`、`payload={"fingerprint": incident.fingerprint, "occurrence_count": incident.occurrence_count}`。
- `deliver_delivery`：先加载并把 `attempts += 1` 提交；成功 → `status="sent"`、`sent_at=now`、`last_error=None`；失败 → `last_error` 截断 2000 字符，`attempts >= max_attempts` 则 `status="dead"`，否则 `status="pending"`、`next_attempt_at = now + min(2**attempts, 300) 秒`。渠道不存在也按失败处理。
- `deliver_notification` 不向上抛业务失败（避免 Arq 立即重复重试），由 cron 重新入队；找不到 `delivery` 直接返回。
- `retry_pending_notifications`：`list_due_delivery_ids` 取到期 `pending`（含耗尽前的 `failed` 不存在，统一用 `pending`）最多 100 条，用 `ctx["redis"].enqueue_job("deliver_notification", id, _job_id=f"notify:{id}")` 入队。
- `WorkerSettings.functions` 加入 `deliver_notification`；`cron_jobs = [cron(retry_pending_notifications, second=0)]`。
- 指标新增：

```python
NOTIFICATION_DELIVERIES = Counter(
    "logagent_notification_deliveries_total",
    "Notification delivery attempts by channel and final status",
    ["channel", "status"],
)
```

- [ ] **Step 1: 写失败测试**

```python
# tests/unit/test_notification_delivery.py
from datetime import UTC, datetime, timedelta

from logagent.notifications.base import NotificationChannel, NotificationMessage
from logagent.notifications.registry import NotificationRegistry
from logagent.notifications.service import (
    NotificationService,
    deliver_delivery,
    list_due_delivery_ids,
)
from logagent.storage.models import Incident, NotificationDelivery

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


class FlakyChannel(NotificationChannel):
    name = "fake"

    def __init__(self, failures=0):
        self.failures = failures
        self.sent: list[NotificationMessage] = []

    async def send(self, message):
        if self.failures:
            self.failures -= 1
            raise RuntimeError("boom")
        self.sent.append(message)

    async def aclose(self):
        return None


def _incident(session):
    incident = Incident(tenant_id="t1", fingerprint="f" * 40, title="HighErrorRate",
                        service="payment-api", status="open", severity="critical",
                        window_start=NOW, window_end=NOW)
    session.add(incident)
    session.commit()
    return incident


def test_create_for_incident_is_idempotent(session_factory):
    with session_factory() as session:
        incident = _incident(session)
        service = NotificationService(["fake"], now=lambda: NOW)
        first = service.create_for_incident(session, incident, event="incident_created")
        second = service.create_for_incident(session, incident, event="incident_created")
        session.commit()
        assert first == second
        assert session.query(NotificationDelivery).count() == 1


async def test_deliver_success_and_retry_to_dead(session_factory, session_scope_factory):
    with session_factory() as session:
        incident = _incident(session)
        ids = NotificationService(["fake"], now=lambda: NOW).create_for_incident(
            session, incident, event="incident_created"
        )
        session.commit()

    registry = NotificationRegistry([FlakyChannel(failures=1)])
    status = await deliver_delivery(ids[0], registry=registry, max_attempts=2,
                                    session_factory=session_scope_factory,
                                    now=lambda: NOW)
    assert status == "pending"
    with session_factory() as session:
        row = session.get(NotificationDelivery, ids[0])
        assert row.attempts == 1
        assert row.next_attempt_at == NOW + timedelta(seconds=2)
        assert row.last_error == "boom"

    status = await deliver_delivery(ids[0], registry=registry, max_attempts=2,
                                    session_factory=session_scope_factory,
                                    now=lambda: NOW)
    assert status == "dead"
    with session_factory() as session:
        assert session.get(NotificationDelivery, ids[0]).status == "dead"


async def test_deliver_success_marks_sent(session_factory, session_scope_factory):
    with session_factory() as session:
        incident = _incident(session)
        ids = NotificationService(["fake"], now=lambda: NOW).create_for_incident(
            session, incident, event="incident_created"
        )
        session.commit()
    channel = FlakyChannel()
    status = await deliver_delivery(ids[0], registry=NotificationRegistry([channel]),
                                    max_attempts=2,
                                    session_factory=session_scope_factory,
                                    now=lambda: NOW)
    assert status == "sent"
    assert channel.sent[0].incident_id == incident.id
    with session_factory() as session:
        row = session.get(NotificationDelivery, ids[0])
        assert row.status == "sent" and row.sent_at == NOW


def test_list_due_deliveries_respects_time_and_limit(session_factory):
    with session_factory() as session:
        incident = _incident(session)
        service = NotificationService(["fake"], now=lambda: NOW)
        ids = service.create_for_incident(session, incident, event="incident_created")
        session.commit()
        assert list_due_delivery_ids(session, now=NOW + timedelta(seconds=1)) == ids
        assert list_due_delivery_ids(session, now=NOW - timedelta(seconds=1)) == []
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/unit/test_notification_delivery.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现投递服务、worker 与指标**

实现 `NotificationRegistry` 若 Task 5 未提供构造列表的兼容形态，可让它接受 `list[NotificationChannel]`；实现上述服务与 Arq 入口。

- [ ] **Step 4: 运行定向测试与既有 worker 测试**

Run: `uv run pytest tests/unit/test_notification_delivery.py tests/unit/test_worker_events.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/logagent/notifications/service.py src/logagent/worker/notifications.py \
  src/logagent/worker/main.py src/logagent/observability/metrics.py \
  tests/unit/test_notification_delivery.py
git commit -m "feat(notifications): add delivery retries and dead letter queue"
```

---

### Task 7: 告警入库服务（幂等 + 去重 + 审计 + 通知落库）

**Files:**
- Create: `src/logagent/incidents/ingest.py`
- Create: `src/logagent/incidents/ratelimit.py`
- Modify: `src/logagent/models/alert.py`（如需补充导出）
- Test: `tests/unit/test_alert_ingest.py`
- Test: `tests/unit/test_ratelimit.py`

**Interfaces:**
- Produces：

```python
# incidents/ratelimit.py
class TokenBucket:
    def __init__(self, capacity: int, refill_per_second: float,
                 clock: Callable[[], float] = time.monotonic) -> None: ...
    def allow(self, *, now: float | None = None) -> bool: ...

class TenantRateLimiter:
    def __init__(self, capacity: int, refill_per_second: float,
                 clock: Callable[[], float] = time.monotonic) -> None: ...
    def allow(self, tenant_id: str) -> bool: ...

class AlertIngestService:
    def __init__(
        self,
        settings: Settings,
        notifications: NotificationService | None = None,
        *,
        clock: Callable[[], datetime] = utcnow,
    ) -> None: ...

    def ingest(
        self,
        db: Session,
        *,
        tenant_id: str,
        provider: str,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
        actor: str = "webhook",
        ip: str | None = None,
    ) -> IngestBatchResult: ...
```

- 幂等键：有请求头时 `f"{idempotency_key}:{index}"`；无请求头时 `sha1(f"{provider}:" + canonical_alert_json)`，canonical 为 `json.dumps(alert.model_dump(mode="json", exclude={"raw"}), sort_keys=True, separators=(",", ":"), ensure_ascii=False)`。
- 入库顺序（每条告警）：
  1. 先 `normalize_alerts(...)` 整包校验，失败不写库。
  2. 查 `alert_events` 同 `(tenant_id, idempotency_key)`；存在 → `AgreementDecision.REPLAY`，不修改事故，记审计 `alert.replay`。
  3. 计算指纹；查该 tenant+fingerprint 的最近事故（`last_seen_at desc`）。
  4. 调 `decide(...)`；`create` 新建 Incident，`dedupe`/`suppress` 更新 Incident 的计数、窗口、严重度、`last_seen_at`。
  5. 写 `AlertEvent`（decision、payload、fingerprint、incident_id、source_event_key）。
  6. 写审计：始终 `alert.received`；新建 `incident.created`；合并 `alert.deduped`；抑制 `alert.suppressed`。
  7. 通知落库：新建事故 `event="incident_created"`；`storm_started` 时 `event="storm_detected"` 并写 `incident.storm_notified_at=now`。被去重/抑制的普通告警不创建通知。
  8. 每条告警用 `db.begin_nested()` 包裹写入；撞 `(tenant_id, idempotency_key)` 唯一约束时回滚该 savepoint、重新查询既有事件并返回 `REPLAY`。
- 不自动关闭 `resolved` 告警对应的事故；只把 `status` 记入审计 detail，生命周期由人工或后续阶段推进。
- 令牌桶：`capacity = settings.alert_rate_limit_burst`，`refill_per_second = settings.alert_rate_limit_per_minute / 60`。`TenantRateLimiter` 为每个 `tenant_id` 维护一个 `TokenBucket`；被限流时丢弃该请求（路由返回 429），不写库。P2 为进程内实现，多副本部署时每个副本独立计数。

- [ ] **Step 1: 写失败测试**

```python
# tests/unit/test_alert_ingest.py
from datetime import UTC, datetime, timedelta

from logagent.config import Settings
from logagent.incidents.ingest import AlertIngestService
from logagent.models.alert import AlertDecision
from logagent.notifications.service import NotificationService
from logagent.storage.models import AlertEvent, AuditLog, Incident, NotificationDelivery

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def _settings(**kw):
    base = dict(environment="test", notification_channels=["fake"],
                alert_storm_threshold=20, alert_dedupe_window_minutes=30)
    base.update(kw)
    return Settings(_env_file=None, **base)


def _payload(name="HighErrorRate", service="payment-api", severity="critical",
             starts="2026-12-13T11:50:00Z"):
    return {"alerts": [{"status": "firing",
                        "labels": {"alertname": name, "service": service,
                                   "severity": severity},
                        "annotations": {"summary": "x"},
                        "startsAt": starts}]}


def _service(settings=None, now=NOW):
    settings = settings or _settings()
    return AlertIngestService(settings, NotificationService(
        settings.notification_channels, now=lambda: now), clock=lambda: now)


def test_first_alert_creates_incident_event_audit_and_delivery(session_factory):
    with session_factory() as session:
        result = _service().ingest(session, tenant_id="t1", provider="alertmanager",
                                   payload=_payload(), idempotency_key="req-1")
        session.commit()
        assert result.received == 1
        assert result.results[0].decision is AlertDecision.CREATED
        incident = session.query(Incident).one()
        assert incident.occurrence_count == 1
        assert incident.fingerprint == result.results[0].fingerprint
        assert session.query(AlertEvent).count() == 1
        assert session.query(NotificationDelivery).count() == 1
        actions = {row.action for row in session.query(AuditLog)}
        assert {"alert.received", "incident.created"} <= actions


def test_duplicate_alert_dedupes_without_new_notification(session_factory):
    with session_factory() as session:
        service = _service()
        service.ingest(session, tenant_id="t1", provider="alertmanager",
                       payload=_payload(), idempotency_key="req-1")
        result = service.ingest(session, tenant_id="t1", provider="alertmanager",
                                payload=_payload(), idempotency_key="req-2")
        session.commit()
        assert result.results[0].decision is AlertDecision.DEDUPED
        incident = session.query(Incident).one()
        assert incident.occurrence_count == 2
        assert session.query(NotificationDelivery).count() == 1


def test_same_idempotency_key_is_replay(session_factory):
    with session_factory() as session:
        service = _service()
        service.ingest(session, tenant_id="t1", provider="alertmanager",
                       payload=_payload(), idempotency_key="req-1")
        result = service.ingest(session, tenant_id="t1", provider="alertmanager",
                                payload=_payload(), idempotency_key="req-1")
        session.commit()
        assert result.results[0].decision is AlertDecision.REPLAY
        assert session.query(Incident).one().occurrence_count == 1


def test_stale_alert_creates_new_incident(session_factory):
    with session_factory() as session:
        later = NOW + timedelta(minutes=31)
        _service(now=NOW).ingest(session, tenant_id="t1", provider="alertmanager",
                                 payload=_payload(), idempotency_key="a")
        result = _service(now=later).ingest(session, tenant_id="t1",
                                           provider="alertmanager",
                                           payload=_payload(), idempotency_key="b")
        session.commit()
        assert result.results[0].decision is AlertDecision.CREATED
        assert session.query(Incident).count() == 2


def test_storm_suppresses_and_sends_one_summary(session_factory):
    settings = _settings(alert_storm_threshold=3)
    with session_factory() as session:
        service = _service(settings)
        decisions = []
        for i in range(5):
            result = service.ingest(session, tenant_id="t1", provider="alertmanager",
                                    payload=_payload(), idempotency_key=f"r{i}")
            decisions.append(result.results[0].decision)
        session.commit()
        assert decisions == [AlertDecision.CREATED, AlertDecision.DEDUPED,
                             AlertDecision.DEDUPED, AlertDecision.SUPPRESSED,
                             AlertDecision.SUPPRESSED]
        assert session.query(Incident).one().occurrence_count == 5
        events = {row.event for row in session.query(NotificationDelivery)}
        assert events == {"incident_created", "storm_detected"}


def test_tenant_isolation(session_factory):
    with session_factory() as session:
        service = _service()
        service.ingest(session, tenant_id="t1", provider="alertmanager",
                       payload=_payload(), idempotency_key="a")
        service.ingest(session, tenant_id="t2", provider="alertmanager",
                       payload=_payload(), idempotency_key="a")
        session.commit()
        assert session.query(Incident).count() == 2


def test_multi_alert_payload_can_include_resolved_without_closing(session_factory):
    payload = {"alerts": [
        {"status": "firing", "labels": {"alertname": "A", "service": "s"},
         "annotations": {}, "startsAt": "2026-12-13T11:50:00Z"},
        {"status": "resolved", "labels": {"alertname": "A", "service": "s"},
         "annotations": {}, "startsAt": "2026-12-13T11:50:00Z"},
    ]}
    with session_factory() as session:
        service = _service()
        first = service.ingest(session, tenant_id="t1", provider="alertmanager",
                               payload=payload, idempotency_key="r")
        session.commit()
        assert first.received == 2
        assert session.query(Incident).one().status == "open"
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/unit/test_alert_ingest.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现入库服务**

按上面的顺序实现。注意所有查询都带 `tenant_id`；`AlertEvent`/`NotificationDelivery` 的 `payload` 使用脱敏后的 `alert.model_dump(mode="json")`。`ingest` 只 `flush`，不 `commit`（由路由/调用方控制事务）。

- [ ] **Step 4: 运行测试**

Run: `uv run pytest tests/unit/test_alert_ingest.py -v`
Expected: PASS

- [ ] **Step 5: 写令牌桶的失败测试**

```python
# tests/unit/test_ratelimit.py
from logagent.incidents.ratelimit import TenantRateLimiter, TokenBucket


class Clock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value


def test_token_bucket_burst_then_refill():
    clock = Clock()
    bucket = TokenBucket(capacity=2, refill_per_second=1.0, clock=clock)
    assert bucket.allow() is True
    assert bucket.allow() is True
    assert bucket.allow() is False
    clock.value = 1.0
    assert bucket.allow() is True


def test_tenant_limiter_isolates_tenants():
    clock = Clock()
    limiter = TenantRateLimiter(capacity=1, refill_per_second=0.1, clock=clock)
    assert limiter.allow("t1") is True
    assert limiter.allow("t1") is False
    assert limiter.allow("t2") is True
```

- [ ] **Step 6: 实现令牌桶并运行测试**

Run: `uv run pytest tests/unit/test_ratelimit.py -v`
Expected: PASS

- [ ] **Step 7: 跑相关回归并提交**

Run: `uv run pytest tests/unit/test_alert_ingest.py tests/unit/test_ratelimit.py tests/unit/test_notification_delivery.py tests/unit/test_dedupe.py -v`
Expected: PASS

```bash
git add src/logagent/incidents/ingest.py src/logagent/incidents/ratelimit.py \
  src/logagent/models/alert.py tests/unit/test_alert_ingest.py \
  tests/unit/test_ratelimit.py
git commit -m "feat(incidents): ingest alerts with idempotency, dedupe and rate limiting"
```

---

### Task 8: 共享 Arq 队列、Webhook 路由与 HMAC 校验

**Files:**
- Create: `src/logagent/api/queue.py`
- Modify: `src/logagent/api/routes/chat.py`
- Create: `src/logagent/api/routes/alerts.py`
- Modify: `src/logagent/api/app.py`
- Test: `tests/unit/test_api_alerts.py`
- Test: `tests/unit/test_api_chat.py`（回归）

**Interfaces:**
- Produces：

```python
# api/queue.py
async def get_arq_pool() -> ArqRedis: ...
async def enqueue_job(function: str, *args: Any, job_id: str | None = None) -> None: ...
async def close_arq_pool() -> None: ...

# api/routes/alerts.py（模块级，测试可 monkeypatch）
def allow_alert(tenant: str) -> bool: ...
```

- `POST /v1/alerts/{provider}`，成功 `202`，响应体：

```json
{"received": 1, "results": [{"incident_id": "...", "fingerprint": "...",
  "decision": "created", "status": "open", "occurrence_count": 1, "storm": false}]}
```

- 路由不依赖 `require_api_token`（Webhook 用 HMAC）；租户仍由 `tenant_id` 依赖解析。
- 处理顺序：
  1. `body = await request.body()`；`len(body) > settings.webhook_max_body_bytes` → `413`。
  1.5 租户令牌桶：模块级 `allow_alert(tenant: str) -> bool`（懒加载 `TenantRateLimiter`，容量/速率取自 settings）；返回 `False` → `429`，带 `Retry-After: 60`，不写库。
  2. `settings.webhook_secret` 存在：必须有 `X-Logagent-Timestamp`、`X-Logagent-Signature`，调 `verify_signature(...)`；缺失/失败 → `401`。
  3. secret 不存在且 `settings.is_prod` → `503 {"detail": "webhook secret not configured"}`。
  4. secret 不存在且非 prod → 放行，并在入库事务中记审计 `webhook.signature_skipped`。
  5. `json.loads(body)` 失败 → `400`；`AlertNormalizationError` → `400`。
  6. 构造 `AlertIngestService(settings, NotificationService(settings.notification_channels))`，`ingest(...)` 后 `db.commit()`；异常 `db.rollback()` 并重新抛出（FastAPI 500）。
  7. commit 成功后，对 `result.delivery_ids` 逐个 `await enqueue_job("deliver_notification", id, job_id=f"notify:{id}")`；入队失败只记 warning，不改变 202（cron 会补投）。
  8. 指标 `ALERT_INGESTION.labels(provider, decision.value).inc()`。
- provider 不在 `alertmanager`/`grafana`/`generic` → `404`（`UnsupportedProvider` 转 400，但路由层先校验可给 404；统一用 `400` 亦可，测试以 `400` 为准）。
- `chat.py` 改为调用 `api.queue.enqueue_job`；保留 `enqueue_run(run_id)` 函数签名供现有测试 monkeypatch。

- [ ] **Step 1: 写 Webhook API 失败测试**

```python
# tests/unit/test_api_alerts.py
import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.api.routes import alerts as alerts_module
from logagent.config import get_settings
from logagent.security.signing import compute_signature
from logagent.storage.db import get_db
from logagent.storage.models import AuditLog, Incident


@pytest.fixture
def alert_client(session_factory, monkeypatch):
    app = create_app()
    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()
    app.dependency_overrides[get_db] = override_get_db
    enqueued: list[tuple] = []

    async def fake_enqueue(function, *args, job_id=None):
        enqueued.append((function, args, job_id))

    monkeypatch.setattr(alerts_module, "enqueue_job", fake_enqueue)
    monkeypatch.setattr(alerts_module, "allow_alert", lambda tenant: True)
    with TestClient(app) as client:
        client.session_factory = session_factory
        client.enqueued = enqueued
        yield client


def _body(name="HighErrorRate"):
    return json.dumps({"alerts": [{"status": "firing",
        "labels": {"alertname": name, "service": "payment-api", "severity": "critical"},
        "annotations": {}, "startsAt": "2026-12-13T11:50:00Z"}]}).encode()


def _signed(body, secret="hook-secret", timestamp=None):
    ts = timestamp or str(int(datetime.now(UTC).timestamp()))
    return {"X-Logagent-Timestamp": ts,
            "X-Logagent-Signature": compute_signature(secret, ts, body)}


def test_alert_webhook_creates_incident(alert_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "webhook_secret", "hook-secret")
    body = _body()
    response = alert_client.post("/v1/alerts/alertmanager", content=body,
                                 headers=_signed(body))
    assert response.status_code == 202
    payload = response.json()
    assert payload["results"][0]["decision"] == "created"
    assert alert_client.enqueued[0][0] == "deliver_notification"


def test_duplicate_delivery_is_replay(alert_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "webhook_secret", "hook-secret")
    body = _body()
    headers = {**_signed(body), "X-Logagent-Idempotency-Key": "evt-1"}
    first = alert_client.post("/v1/alerts/alertmanager", content=body, headers=headers)
    second = alert_client.post("/v1/alerts/alertmanager", content=body, headers=headers)
    assert first.status_code == second.status_code == 202
    assert second.json()["results"][0]["decision"] == "replay"


def test_bad_signature_and_stale_timestamp_are_rejected(alert_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "webhook_secret", "hook-secret")
    body = _body()
    bad = alert_client.post("/v1/alerts/alertmanager", content=body,
                            headers={"X-Logagent-Timestamp": "1",
                                     "X-Logagent-Signature": "sha256=bad"})
    assert bad.status_code == 401
    stale_ts = str(int(datetime.now(UTC).timestamp()) - 10_000)
    stale = alert_client.post("/v1/alerts/alertmanager", content=body,
                              headers=_signed(body, timestamp=stale_ts))
    assert stale.status_code == 401
    with alert_client.session_factory() as session:
        assert session.query(Incident).count() == 0


def test_prod_without_secret_fails_closed(alert_client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "webhook_secret", None)
    monkeypatch.setattr(settings, "environment", "prod")
    response = alert_client.post("/v1/alerts/generic", content=b"{}")
    assert response.status_code == 503


def test_oversized_body_and_invalid_provider(alert_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "webhook_secret", "hook-secret")
    settings = get_settings()
    monkeypatch.setattr(settings, "webhook_max_body_bytes", 10)
    response = alert_client.post("/v1/alerts/generic", content=_body(),
                                 headers=_signed(_body()))
    assert response.status_code == 413
    monkeypatch.setattr(settings, "webhook_max_body_bytes", 1_048_576)
    body = _body()
    response = alert_client.post("/v1/alerts/pagerduty", content=body,
                                 headers=_signed(body))
    assert response.status_code == 400


def test_rate_limited_tenant_gets_429_without_writes(alert_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "webhook_secret", "hook-secret")
    monkeypatch.setattr(alerts_module, "allow_alert", lambda tenant: False)
    response = alert_client.post("/v1/alerts/generic", content=_body(),
                                 headers=_signed(_body()))
    assert response.status_code == 429
    assert response.headers["retry-after"] == "60"
    with alert_client.session_factory() as session:
        assert session.query(Incident).count() == 0


def test_signature_skipped_in_dev_is_audited(alert_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "webhook_secret", None)
    monkeypatch.setattr(get_settings(), "environment", "dev")
    response = alert_client.post("/v1/alerts/generic", content=_body())
    assert response.status_code == 202
    with alert_client.session_factory() as session:
        actions = {row.action for row in session.query(AuditLog)}
        assert "webhook.signature_skipped" in actions
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/unit/test_api_alerts.py -v`
Expected: FAIL（路由不存在 / 404）

- [ ] **Step 3: 实现共享队列、路由并挂载**

按顺序实现；注意 `alerts_module.enqueue_job` 必须作为模块级名字导入，测试才能 monkeypatch。`AlertIngestService` 的 `settings.alert_max_per_payload` 传为 `max_alerts`。

- [ ] **Step 4: 运行定向与 chat 回归**

Run: `uv run pytest tests/unit/test_api_alerts.py tests/unit/test_api_chat.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/logagent/api/queue.py src/logagent/api/routes/chat.py \
  src/logagent/api/routes/alerts.py src/logagent/api/app.py \
  tests/unit/test_api_alerts.py
git commit -m "feat(api): add signed alert webhook endpoint"
```

---

### Task 9: 事故查询/生命周期 API 与审计查询 API

**Files:**
- Create: `src/logagent/api/routes/incidents.py`
- Create: `src/logagent/api/routes/audit.py`
- Modify: `src/logagent/api/app.py`
- Test: `tests/unit/test_api_incidents.py`
- Test: `tests/unit/test_api_audit.py`

**Interfaces:**
- `GET /v1/incidents` 查询参数：`status`、`service`、`since`、`limit`（默认 100，≤500），按 `last_seen_at desc`。
- `GET /v1/incidents/{incident_id}` 返回事故字段 + `report` + `evidence` 列表（`id/kind/source/locator/excerpt/score`）。
- `POST /v1/incidents/{incident_id}/ack`、`/close`、`/reopen`：使用 `transition_incident`；非法转换 `409`；每次写审计 `incident.status_changed`（detail 含 `from`/`to`），并创建 `status_changed` 通知落库。
- 操作者从 `X-Actor` 头读取，缺省 `"api"`。
- 所有接口依赖 `require_api_token` 与 `tenant_id`；跨租户 404。
- `GET /v1/audit` 查询参数：`action`、`resource_type`、`resource_id`、`since`、`until`、`limit`（默认 100，≤500），按 `created_at desc`，返回 `id/actor/action/resource_type/resource_id/detail/ip/created_at`。

- [ ] **Step 1: 写事故 API 失败测试**

```python
# tests/unit/test_api_incidents.py
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.api.routes import incidents as incidents_module
from logagent.storage.db import get_db
from logagent.storage.models import AuditLog, Incident

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


@pytest.fixture
def incident_client(session_factory, monkeypatch):
    app = create_app()
    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()
    app.dependency_overrides[get_db] = override_get_db

    async def fake_enqueue(*args, **kwargs):
        return None

    monkeypatch.setattr(incidents_module, "enqueue_job", fake_enqueue)
    with TestClient(app) as client:
        client.session_factory = session_factory
        yield client


def _incident(session, tenant="t1", status="open", title="HighErrorRate"):
    incident = Incident(tenant_id=tenant, fingerprint="f" * 40, title=title,
                        service="payment-api", status=status, severity="critical",
                        window_start=NOW, window_end=NOW, last_seen_at=NOW)
    session.add(incident)
    session.commit()
    return incident


def test_list_and_get_are_tenant_scoped(incident_client):
    with incident_client.session_factory() as session:
        incident = _incident(session, tenant="t1")
        _incident(session, tenant="t2")
        incident_id = incident.id
    ok = incident_client.get("/v1/incidents", headers={"X-Tenant-Id": "t1"})
    assert ok.status_code == 200
    assert [row["id"] for row in ok.json()["incidents"]] == [incident_id]
    detail = incident_client.get(f"/v1/incidents/{incident_id}",
                                 headers={"X-Tenant-Id": "t1"})
    assert detail.status_code == 200
    assert detail.json()["service"] == "payment-api"
    other = incident_client.get(f"/v1/incidents/{incident_id}",
                                headers={"X-Tenant-Id": "t2"})
    assert other.status_code == 404


def test_ack_close_reopen_and_audit(incident_client):
    with incident_client.session_factory() as session:
        incident_id = _incident(session).id
    ack = incident_client.post(f"/v1/incidents/{incident_id}/ack",
                               headers={"X-Tenant-Id": "t1", "X-Actor": "alice"})
    assert ack.status_code == 200
    assert ack.json()["status"] == "acknowledged"
    close = incident_client.post(f"/v1/incidents/{incident_id}/close",
                                 headers={"X-Tenant-Id": "t1"})
    assert close.json()["status"] == "closed"
    reopen = incident_client.post(f"/v1/incidents/{incident_id}/reopen",
                                  headers={"X-Tenant-Id": "t1"})
    assert reopen.json()["status"] == "open"
    invalid = incident_client.post(f"/v1/incidents/{incident_id}/reopen",
                                   headers={"X-Tenant-Id": "t1"})
    assert invalid.status_code == 409
    with incident_client.session_factory() as session:
        actions = [row.action for row in session.query(AuditLog)]
        assert actions.count("incident.status_changed") == 3
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/unit/test_api_incidents.py -v`
Expected: FAIL（路由不存在 / 404）

- [ ] **Step 3: 实现事故路由并挂载**

实现列表/详情/三个状态动作；详情查 `IncidentEvidence`；写库后 `db.commit()`，再入队通知。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/unit/test_api_incidents.py -v`
Expected: PASS

- [ ] **Step 5: 写审计 API 失败测试**

```python
# tests/unit/test_api_audit.py
from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.observability.audit import record_audit
from logagent.storage.db import get_db


def test_audit_query_filters_and_tenant_isolation(session_factory):
    app = create_app()
    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()
    app.dependency_overrides[get_db] = override_get_db

    with session_factory() as session:
        record_audit(session, tenant_id="t1", actor="webhook", action="alert.received",
                     resource_type="alert", resource_id="a1", detail={"x": 1})
        record_audit(session, tenant_id="t1", actor="alice", action="incident.created",
                     resource_type="incident", resource_id="i1")
        record_audit(session, tenant_id="t2", actor="bob", action="alert.received")
        session.commit()

    with TestClient(app) as client:
        response = client.get("/v1/audit", headers={"X-Tenant-Id": "t1"})
        assert response.status_code == 200
        rows = response.json()["entries"]
        assert {row["action"] for row in rows} == {"alert.received", "incident.created"}
        filtered = client.get("/v1/audit?action=alert.received",
                              headers={"X-Tenant-Id": "t1"})
        assert [row["resource_id"] for row in filtered.json()["entries"]] == ["a1"]
        other = client.get("/v1/audit", headers={"X-Tenant-Id": "t2"})
        assert [row["actor"] for row in other.json()["entries"]] == ["bob"]
```

- [ ] **Step 6: 实现审计路由、运行测试并提交**

Run: `uv run pytest tests/unit/test_api_incidents.py tests/unit/test_api_audit.py -v`
Expected: PASS

```bash
git add src/logagent/api/routes/incidents.py src/logagent/api/routes/audit.py \
  src/logagent/api/app.py tests/unit/test_api_incidents.py tests/unit/test_api_audit.py
git commit -m "feat(api): add incident lifecycle and audit query endpoints"
```

---

### Task 10: 指标、文档、冒烟脚本与端到端验收

**Files:**
- Modify: `src/logagent/observability/metrics.py`
- Modify: `src/logagent/observability/__init__.py`
- Modify: `src/logagent/api/routes/alerts.py`（指标）
- Modify: `.env.example`
- Modify: `README.md`
- Create: `scripts/smoke_p2.py`
- Test: `tests/unit/test_alert_loop_e2e.py`

**Interfaces:**
- 指标：

```python
ALERT_INGESTION = Counter(
    "logagent_alerts_total",
    "Inbound alerts by provider and ingest decision",
    ["provider", "decision"],
)
NOTIFICATION_DELIVERIES = Counter(
    "logagent_notification_deliveries_total",
    "Notification delivery attempts by channel and status",
    ["channel", "status"],
)
```

Task 6 可能已定义 `NOTIFICATION_DELIVERIES`：存在则复用，不要重复定义同名指标；Task 10 只补 `ALERT_INGESTION` 与包导出。

- 文档必须包含：P2 配置项、Webhook 签名示例、去重/风暴语义、通知重试与死信、审计查询示例、P2 里程碑状态改为 ✅。
- `scripts/smoke_p2.py`（真实 Postgres + Redis，不属于测试套件）：
  1. 使用 `session_scope()` 清理 `tenant_id="smoke-p2"` 的 incidents/alert_events/audit/notification_deliveries。
  2. 连续 ingest 同一告警 3 次（不同 idempotency key）→ 断言 1 个事故、`occurrence_count==3`、`deduped` 2 次。
  3. 以 `alert_storm_threshold=2` 的 Settings 继续 ingest 2 次 → 断言 `suppressed`，通知事件为 `incident_created`+`storm_detected`。
  4. 用假渠道 `deliver_delivery` 投递全部 pending → 断言 `sent`。
  5. 打印审计动作集合，断言包含 `alert.received`/`incident.created`/`alert.deduped`/`alert.suppressed`，输出 `P2 smoke OK`。
- 端到端测试（SQLite + TestClient，不依赖 Docker）：

```python
# tests/unit/test_alert_loop_e2e.py
import json
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from logagent.api.app import create_app
from logagent.api.routes import alerts as alerts_module
from logagent.config import get_settings
from logagent.security.signing import compute_signature
from logagent.storage.db import get_db
from logagent.storage.models import AuditLog, Incident


def _body(name="HighErrorRate"):
    return json.dumps({"alerts": [{"status": "firing",
        "labels": {"alertname": name, "service": "payment-api", "severity": "critical"},
        "annotations": {}, "startsAt": "2026-12-13T11:50:00Z"}]}).encode()


def _headers(body, idem=None):
    ts = str(int(datetime.now(UTC).timestamp()))
    headers = {"X-Logagent-Timestamp": ts,
               "X-Logagent-Signature": compute_signature("hook-secret", ts, body)}
    if idem:
        headers["X-Logagent-Idempotency-Key"] = idem
    return headers


def test_five_duplicate_alerts_one_incident_and_audit(session_factory, monkeypatch):
    app = create_app()
    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()
    app.dependency_overrides[get_db] = override_get_db

    async def fake_enqueue(*args, **kwargs):
        return None

    monkeypatch.setattr(alerts_module, "enqueue_job", fake_enqueue)
    monkeypatch.setattr(get_settings(), "webhook_secret", "hook-secret")
    monkeypatch.setattr(get_settings(), "alert_storm_threshold", 20)

    body = _body()
    with TestClient(app) as client:
        for i in range(5):
            response = client.post("/v1/alerts/alertmanager", content=body,
                                   headers=_headers(body, f"evt-{i}"))
            assert response.status_code == 202
        with session_factory() as session:
            incident = session.query(Incident).one()
            assert incident.occurrence_count == 5
            actions = [row.action for row in session.query(AuditLog)]
            assert actions.count("incident.created") == 1
            assert actions.count("alert.deduped") == 4

        audit = client.get("/v1/audit?action=incident.created")
        assert audit.status_code == 200
        assert len(audit.json()["entries"]) == 1
```

- [ ] **Step 1: 写端到端失败测试**

先写上面的 `tests/unit/test_alert_loop_e2e.py`，运行：
Run: `uv run pytest tests/unit/test_alert_loop_e2e.py -v`
Expected: FAIL（指标/路由未完全接线或审计缺失）

- [ ] **Step 2: 接线指标并运行端到端测试**

Run: `uv run pytest tests/unit/test_alert_loop_e2e.py -v`
Expected: PASS

- [ ] **Step 3: 更新文档与冒烟脚本**

修改 `.env.example` 增加：

```dotenv
# P2 告警 Webhook（生产必须配置；开发留空会跳过签名并记录审计）
LOGAGENT_WEBHOOK_SECRET=
LOGAGENT_WEBHOOK_SIGNATURE_TOLERANCE_SECONDS=300
LOGAGENT_WEBHOOK_MAX_BODY_BYTES=1048576
LOGAGENT_ALERT_DEDUPE_WINDOW_MINUTES=30
LOGAGENT_ALERT_STORM_THRESHOLD=20
LOGAGENT_ALERT_MAX_PER_PAYLOAD=100
LOGAGENT_ALERT_RATE_LIMIT_PER_MINUTE=600
LOGAGENT_ALERT_RATE_LIMIT_BURST=100

# P2 通知渠道：逗号分隔或 JSON 列表；webhook 需要 URL
LOGAGENT_NOTIFICATION_CHANNELS=["log"]
LOGAGENT_NOTIFY_WEBHOOK_URL=
LOGAGENT_NOTIFY_WEBHOOK_SECRET=
LOGAGENT_NOTIFICATION_TIMEOUT_SECONDS=10
LOGAGENT_NOTIFICATION_MAX_ATTEMPTS=5
```

README 增加 P2 端点表、签名计算公式（`sha256 HMAC(secret, "{timestamp}." + body)`）、curl 示例（含 `X-Logagent-Timestamp`/`X-Logagent-Signature`/`X-Logagent-Idempotency-Key`）、事故状态流转、审计查询。

- [ ] **Step 4: 跑全量质量门禁**

Run: `uv run pytest`
Expected: 全部 PASS（含既有 P0/P1 测试）

Run: `uv run ruff check .`
Expected: 无错误

Run: `uv run mypy src`
Expected: 无错误

- [ ] **Step 5: 提交**

```bash
git add src/logagent/observability src/logagent/api/routes/alerts.py \
  .env.example README.md scripts/smoke_p2.py tests/unit/test_alert_loop_e2e.py
git commit -m "feat(alerts): complete P2 alert loop with metrics, docs and smoke test"
```

---

## 验收清单（对应 plan.md P2 验收标准）

- [ ] 同一告警在 30 分钟窗口内重复投递只产生一个 Incident（Task 7/8/10 测试）。
- [ ] 同一 idempotency key 重放返回 `replay`，不增加计数、不重复通知（Task 7/8）。
- [ ] 超过 `alert_storm_threshold` 后进入 `suppressed`，仅发送一次风暴摘要通知（Task 4/7/10）。
- [ ] `open → acknowledged → closed → open` 生命周期可用，非法转换返回 409（Task 3/9）。
- [ ] 通知失败按 `2**attempts` 退避重试，达到上限进入 `dead`（Task 6）。
- [ ] `/v1/audit` 可按动作/资源/时间过滤，且严格租户隔离（Task 2/9/10）。
- [ ] 生产环境无 HMAC 密钥时拒绝 Webhook；错误签名/过期时间戳不落库（Task 5/8）。
- [ ] `uv run pytest`、`uv run ruff check .`、`uv run mypy src` 全绿；`alembic upgrade head` 可执行。