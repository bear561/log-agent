const $ = (selector) => document.querySelector(selector);

const RUNBOOK_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.md$/;

const state = {
  tenant: storageGet("logagent.tenant") || "default",
  token: storageGet("logagent.token") || "",
  incidents: [],
  selectedId: null,
  detail: null,
  detailLoading: false,
  detailError: null,
  chatTimer: null,
  runbooks: [],
  selectedRunbook: null,
  runbookBusy: false,
};

function storageGet(key) {
  try {
    return sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

function storageSet(key, value) {
  try {
    sessionStorage.setItem(key, value);
  } catch {
    /* 隐私模式可能禁用 sessionStorage，忽略即可 */
  }
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = String(value);
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2), value);
    } else if (value === true) node.setAttribute(key, "");
    else node.setAttribute(key, String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

let toastTimer = null;
function toast(message, isError = false) {
  const node = $("#toast");
  node.textContent = message;
  node.className = `toast${isError ? " error" : ""}`;
  node.classList.remove("hidden");
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => node.classList.add("hidden"), 3500);
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}), "X-Tenant-Id": state.tenant };
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  let body = options.body;
  if (body !== undefined && typeof body !== "string") {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  const response = await fetch(path, { ...options, headers, body });
  const text = await response.text();
  let data = {};
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text.slice(0, 300) };
    }
  }
  if (!response.ok) {
    let detail = data.detail || data;
    if (typeof detail !== "string") detail = JSON.stringify(detail);
    throw new Error(`HTTP ${response.status}: ${detail}`);
  }
  return data;
}

function formatTime(value) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString();
}

function formatWindow(start, end) {
  return `${formatTime(start)} ~ ${formatTime(end)}`;
}

function badge(text, kind = "") {
  return el("span", { class: `badge ${kind}`, text: text || "-" });
}

function confidenceKind(value) {
  return String(value || "").toLowerCase();
}

function textBlock(value, fallback = "-") {
  if (value === null || value === undefined || value === "") return fallback;
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

function chips(items) {
  const list = (items || []).filter(Boolean);
  if (!list.length) return el("span", { class: "muted", text: "无" });
  return el(
    "div",
    { class: "chips" },
    list.map((item) => el("span", { class: "chip", text: item })),
  );
}

function switchView(view) {
  for (const button of document.querySelectorAll(".tab")) {
    button.classList.toggle("active", button.dataset.view === view);
  }
  $("#view-incidents").classList.toggle("hidden", view !== "incidents");
  $("#view-chat").classList.toggle("hidden", view !== "chat");
  $("#view-runbooks").classList.toggle("hidden", view !== "runbooks");
  if (view === "runbooks") loadRunbooks();
}

async function loadIncidents() {
  const status = $("#status-filter").value;
  const count = $("#incident-count");
  count.textContent = "加载中…";
  try {
    const query = status ? `?status=${encodeURIComponent(status)}&limit=100` : "?limit=100";
    const data = await api(`/v1/incidents${query}`);
    state.incidents = data.incidents || [];
    count.textContent = `共 ${state.incidents.length} 个事故（tenant=${state.tenant}）`;
    renderIncidentList();
    if (state.selectedId) {
      const exists = state.incidents.some((item) => item.id === state.selectedId);
      if (exists) await selectIncident(state.selectedId, { keepList: true });
    }
  } catch (error) {
    count.textContent = "加载失败";
    renderIncidentListError(error);
    toast(`加载事故列表失败：${error.message}`, true);
  }
}

function renderIncidentListError(error) {
  const container = $("#incident-list");
  container.replaceChildren(
    el("p", { class: "muted", text: `无法加载事故：${error.message}` }),
  );
}

function renderIncidentList() {
  const container = $("#incident-list");
  container.replaceChildren();
  if (!state.incidents.length) {
    container.append(el("p", { class: "muted", text: "暂无事故。" }));
    return;
  }
  for (const item of state.incidents) {
    const button = el(
      "button",
      {
        type: "button",
        class: `incident-item${item.id === state.selectedId ? " active" : ""}`,
        onClick: () => selectIncident(item.id),
      },
      el("span", { class: "incident-title", text: item.title || "(无标题)" }),
      el(
        "span",
        { class: "incident-meta" },
        badge(item.status, item.status),
        badge(item.severity, item.severity),
        el("span", { text: item.service || "-" }),
        el("span", { text: `×${item.occurrence_count ?? 0}` }),
        el("span", { text: formatTime(item.last_seen_at) }),
      ),
    );
    container.append(button);
  }
}

async function selectIncident(id, options = {}) {
  state.selectedId = id;
  state.detailLoading = true;
  state.detailError = null;
  if (!options.keepList) renderIncidentList();
  renderDetail();
  try {
    state.detail = await api(`/v1/incidents/${encodeURIComponent(id)}`);
    state.detailError = null;
  } catch (error) {
    state.detail = null;
    state.detailError = error.message;
    toast(`加载事故详情失败：${error.message}`, true);
  } finally {
    state.detailLoading = false;
    renderDetail();
    if (state.detail && state.detail.report) await loadFeedback(id);
  }
}

async function loadFeedback(incidentId) {
  try {
    const data = await api(`/v1/incidents/${encodeURIComponent(incidentId)}/feedback`);
    if (state.detail && state.detail.id === incidentId) {
      state.detail.feedback = data.feedback || [];
      renderFeedbackList();
    }
  } catch {
    /* 反馈列表失败不阻断详情展示 */
  }
}

function renderFeedbackList() {
  const container = $("#feedback-list");
  if (!container) return;
  container.replaceChildren();
  const entries = (state.detail && state.detail.feedback) || [];
  if (!entries.length) {
    container.append(el("p", { class: "muted", text: "暂无反馈记录。" }));
    return;
  }
  for (const entry of entries) {
    container.append(
      el(
        "div",
        { class: "feedback-item" },
        badge(entry.rating, entry.rating),
        ` ${entry.actor || "-"} · ${formatTime(entry.created_at)}`,
        entry.comment ? el("div", { text: entry.comment }) : null,
      ),
    );
  }
}

function renderDetail() {
  const container = $("#incident-detail");
  container.replaceChildren();
  if (state.detailLoading) {
    container.append(el("p", { class: "detail-empty", text: "加载中…" }));
    return;
  }
  if (state.detailError) {
    container.append(el("p", { class: "detail-empty", text: `加载失败：${state.detailError}` }));
    return;
  }
  const detail = state.detail;
  if (!detail) {
    container.append(
      el("p", { class: "detail-empty", text: "选择左侧事故查看报告、假设与证据。" }),
    );
    return;
  }

  const report = detail.report || null;
  const head = el(
    "div",
    { class: "detail-head" },
    el(
      "div",
      { class: "detail-title" },
      el("h2", { text: detail.title || "(无标题)" }),
      el(
        "div",
        { class: "incident-meta" },
        badge(detail.status, detail.status),
        badge(detail.severity, detail.severity),
        el("span", { text: detail.service || "-" }),
        el("span", { text: `id: ${detail.id}` }),
      ),
    ),
    el(
      "div",
      { class: "actions-row" },
      el("button", {
        type: "button",
        class: "btn",
        text: "刷新详情",
        onClick: () => selectIncident(detail.id),
      }),
      detail.status !== "closed" && detail.status !== "analyzing"
        ? el("button", {
            type: "button",
            class: "btn btn-primary",
            text: detail.report ? "重新分析" : "触发分析",
            onClick: () => triggerAnalyze(detail.id),
          })
        : null,
    ),
  );
  container.append(head);

  container.append(
    el(
      "dl",
      { class: "kv" },
      el("dt", { text: "服务" }),
      el("dd", { text: detail.service || "-" }),
      el("dt", { text: "时间窗" }),
      el("dd", { text: formatWindow(detail.window_start, detail.window_end) }),
      el("dt", { text: "出现次数" }),
      el("dd", { text: String(detail.occurrence_count ?? "-") }),
      el("dt", { text: "来源" }),
      el("dd", { text: detail.source || "-" }),
      el("dt", { text: "最近出现" }),
      el("dd", { text: formatTime(detail.last_seen_at) }),
      el("dt", { text: "标签" }),
      el("dd", {}, chips(Object.entries(detail.labels || {}).map(([k, v]) => `${k}=${v}`))),
    ),
  );

  const reportSection = el("section", { class: "section" });
  if (!report) {
    reportSection.append(el("h3", { text: "根因报告" }));
    reportSection.append(
      el(
        "p",
        {
          class: "muted",
          text:
            detail.status === "analyzing"
              ? "分析进行中或等待人工确认，稍后刷新查看。"
              : "暂无报告。可点击“触发分析”生成根因报告。",
        },
      ),
    );
  } else {
    reportSection.append(
      el(
        "div",
        { class: "section" },
        el(
          "div",
          { class: "section-head", style: null },
          el("h3", { text: "根因报告" }),
        ),
        el(
          "div",
          { class: "chips" },
          badge(`置信度 ${report.confidence || "-"}`, confidenceKind(report.confidence)),
          report.needs_human ? badge("需人工关注", "partial") : badge("无需人工", "correct"),
          report.review_decision
            ? badge(
                `人工复核 ${report.review_decision}`,
                report.review_decision === "approved" ? "correct" : "wrong",
              )
            : null,
          report.prompt_version ? el("span", { class: "chip", text: report.prompt_version }) : null,
          report.model ? el("span", { class: "chip", text: report.model }) : null,
        ),
        el("p", { class: "answer-text", text: textBlock(report.summary) }),
        report.impact
          ? el("p", { class: "muted", text: `影响：${report.impact}` })
          : null,
        report.review_comment
          ? el("p", { class: "muted", text: `复核意见：${report.review_comment}` })
          : null,
        el("h4", { text: "缺失证据" }),
        chips(report.missing_evidence),
        el("h4", { text: "建议动作" }),
        report.suggested_actions && report.suggested_actions.length
          ? el(
              "ul",
              { class: "plain" },
              report.suggested_actions.map((item) => el("li", { text: item })),
            )
          : el("p", { class: "muted", text: "无" }),
      ),
    );

    reportSection.append(el("section", { class: "section" }, el("h3", { text: "假设" })));
    const hypotheses = report.hypotheses || [];
    if (!hypotheses.length) {
      reportSection.append(el("p", { class: "muted", text: "无假设（可能降级生成）。" }));
    }
    for (const item of hypotheses) {
      reportSection.append(
        el(
          "div",
          { class: "hypothesis" },
          el(
            "div",
            { class: "hypothesis-head" },
            el("span", { class: "chip", text: item.id || "-" }),
            el("h3", { text: item.title || "-" }),
            badge(item.confidence || "-", confidenceKind(item.confidence)),
            badge(item.category || "-"),
          ),
          el("p", { class: "mechanism", text: textBlock(item.mechanism) }),
          el("div", { class: "muted", text: "引用证据" }),
          chips(item.evidence_ids),
          item.verification && item.verification.length
            ? el(
                "ul",
                { class: "plain" },
                item.verification.map((note) => el("li", { text: note })),
              )
            : null,
        ),
      );
    }

    reportSection.append(el("section", { class: "section" }, el("h3", { text: "证据目录" })));
    const evidence = report.evidence || detail.evidence || [];
    for (const item of evidence) {
      reportSection.append(
        el(
          "div",
          { class: "evidence-card" },
          el(
            "div",
            { class: "evidence-meta" },
            el("span", { class: "chip", text: item.id || "-" }),
            badge(item.kind || "-"),
            el("span", { text: item.source || "-" }),
          ),
          el("div", { class: "evidence-locator", text: item.locator || "-" }),
          item.excerpt ? el("pre", { class: "excerpt", text: item.excerpt }) : null,
        ),
      );
    }

    if (detail.status === "analyzing" && report.needs_human) {
      const comment = el("input", {
        type: "text",
        maxlength: "2000",
        placeholder: "复核意见（可选）",
        "aria-label": "复核意见",
      });
      reportSection.append(
        el(
          "section",
          { class: "section review-box" },
          el("h3", { text: "人工复核" }),
          el(
            "div",
            { class: "actions-row" },
            comment,
            el("button", {
              type: "button",
              class: "btn btn-primary",
              text: "通过并完成",
              onClick: () => submitReview(detail.id, "approved", comment.value),
            }),
            el("button", {
              type: "button",
              class: "btn btn-danger",
              text: "驳回",
              onClick: () => submitReview(detail.id, "rejected", comment.value),
            }),
          ),
        ),
      );
    }

    const rating = el(
      "select",
      { "aria-label": "报告评分" },
      el("option", { value: "correct", text: "correct（准确）" }),
      el("option", { value: "partial", text: "partial（部分正确）" }),
      el("option", { value: "wrong", text: "wrong（错误）" }),
    );
    const feedbackComment = el("input", {
      type: "text",
      maxlength: "2000",
      placeholder: "反馈原因（可选）",
      "aria-label": "反馈原因",
    });
    reportSection.append(
      el(
        "section",
        { class: "section" },
        el("h3", { text: "报告反馈" }),
        el(
          "div",
          { class: "actions-row" },
          rating,
          feedbackComment,
          el("button", {
            type: "button",
            class: "btn",
            text: "提交反馈",
            onClick: () => submitFeedback(detail.id, rating.value, feedbackComment.value),
          }),
        ),
        el("div", { id: "feedback-list", class: "feedback-list" }),
      ),
    );
  }
  container.append(reportSection);
  if (report) renderFeedbackList();
}

async function triggerAnalyze(incidentId) {
  try {
    const result = await api(`/v1/incidents/${encodeURIComponent(incidentId)}/analyze`, {
      method: "POST",
    });
    toast(result.queued ? "已触发分析，稍后刷新查看结果" : "分析状态已更新但入队失败，请检查队列");
    await loadIncidents();
  } catch (error) {
    toast(`触发分析失败：${error.message}`, true);
  }
}

async function submitReview(incidentId, decision, comment) {
  try {
    const body = { decision };
    if (comment && comment.trim()) body.comment = comment.trim();
    const result = await api(`/v1/incidents/${encodeURIComponent(incidentId)}/review`, {
      method: "POST",
      body,
    });
    toast(result.queued ? "复核已提交，等待恢复分析" : "复核提交成功但入队失败，请检查队列");
    await loadIncidents();
  } catch (error) {
    toast(`提交复核失败：${error.message}`, true);
  }
}

async function submitFeedback(incidentId, rating, comment) {
  try {
    const body = { rating };
    if (comment && comment.trim()) body.comment = comment.trim();
    await api(`/v1/incidents/${encodeURIComponent(incidentId)}/feedback`, {
      method: "POST",
      body,
    });
    toast("反馈已记录");
    await loadFeedback(incidentId);
  } catch (error) {
    toast(`提交反馈失败：${error.message}`, true);
  }
}

function sleep(ms) {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

async function submitChat(event) {
  event.preventDefault();
  const question = $("#chat-question").value.trim();
  if (!question) {
    toast("请输入排查问题", true);
    return;
  }
  const submit = $("#chat-submit");
  const status = $("#chat-status");
  const resultPanel = $("#chat-result");
  submit.disabled = true;
  resultPanel.classList.add("hidden");
  resultPanel.replaceChildren();
  const body = { question };
  const service = $("#chat-service").value.trim();
  const since = $("#chat-since").value.trim();
  if (service) body.service = service;
  if (since) body.since = since;

  try {
    status.textContent = "提交排查任务…";
    const created = await api("/v1/chat", { method: "POST", body });
    const runId = created.run_id;
    let run = null;
    for (let attempt = 0; attempt < 80; attempt += 1) {
      await sleep(1500);
      run = await api(`/v1/chat/${encodeURIComponent(runId)}`);
      status.textContent = `排查中… run_id=${runId} 状态=${run.status}`;
      if (run.status === "succeeded" || run.status === "failed") break;
    }
    renderChatResult(run, runId);
    status.textContent =
      run && run.status === "succeeded"
        ? `排查完成：run_id=${runId}`
        : `排查结束：run_id=${runId} 状态=${run ? run.status : "unknown"}`;
  } catch (error) {
    status.textContent = `排查失败：${error.message}`;
    toast(`对话排查失败：${error.message}`, true);
  } finally {
    submit.disabled = false;
  }
}

function renderChatResult(run, runId) {
  const panel = $("#chat-result");
  panel.replaceChildren();
  panel.classList.remove("hidden");
  if (!run) {
    panel.append(el("p", { class: "muted", text: "未获取到运行结果。" }));
    return;
  }
  const header = el(
    "div",
    { class: "detail-head" },
    el(
      "div",
      { class: "detail-title" },
      el("h2", { text: "排查结果" }),
      el(
        "div",
        { class: "incident-meta" },
        badge(run.status, run.status === "succeeded" ? "analyzed" : "wrong"),
        el("span", { text: `run_id=${runId}` }),
        run.model ? el("span", { text: run.model }) : null,
        run.prompt_version ? el("span", { text: run.prompt_version }) : null,
      ),
    ),
  );
  panel.append(header);
  if (run.error) {
    panel.append(el("pre", { class: "excerpt", text: `错误：${run.error}` }));
  }
  const answer = run.answer;
  if (!answer) {
    panel.append(el("p", { class: "muted", text: "尚无结论输出。" }));
    return;
  }
  const answerObject = typeof answer === "string" ? { answer } : answer;
  panel.append(
    el(
      "div",
      { class: "chips" },
      badge(`置信度 ${answerObject.confidence || "-"}`, confidenceKind(answerObject.confidence)),
      run.tokens_in !== undefined
        ? el("span", { class: "chip", text: `tokens_in=${run.tokens_in}` })
        : null,
      run.tokens_out !== undefined
        ? el("span", { class: "chip", text: `tokens_out=${run.tokens_out}` })
        : null,
    ),
  );
  panel.append(el("p", { class: "answer-text", text: textBlock(answerObject.answer) }));
  panel.append(el("h3", { text: "引用证据" }));
  panel.append(chips(answerObject.evidence_ids));
  panel.append(el("h3", { text: "后续建议" }));
  if (answerObject.follow_ups && answerObject.follow_ups.length) {
    panel.append(
      el(
        "ul",
        { class: "plain" },
        answerObject.follow_ups.map((item) => el("li", { text: item })),
      ),
    );
  } else {
    panel.append(el("p", { class: "muted", text: "无" }));
  }
  panel.append(el("h3", { text: "缺失证据" }));
  panel.append(chips(answerObject.missing_evidence));
}

function updateRunbookBytes() {
  const content = $("#runbook-content").value;
  const bytes = new TextEncoder().encode(content).length;
  $("#runbook-bytes").textContent = `UTF-8 字节数：${bytes}`;
}

function setRunbookBusy(busy) {
  state.runbookBusy = busy;
  $("#runbook-save").disabled = busy;
  $("#runbook-delete").disabled = busy || !state.selectedRunbook;
  $("#runbook-new").disabled = busy;
  $("#runbook-refresh").disabled = busy;
}

function fillRunbookEditor({ name = "", content = "", selected = false, status }) {
  state.selectedRunbook = selected ? name : null;
  const nameInput = $("#runbook-name");
  nameInput.value = name;
  nameInput.disabled = selected;
  $("#runbook-content").value = content;
  if (status !== undefined) $("#runbook-status").textContent = status;
  updateRunbookBytes();
  setRunbookBusy(state.runbookBusy);
  renderRunbookList();
}

async function loadRunbooks() {
  const count = $("#runbook-count");
  count.textContent = "加载中…";
  try {
    const data = await api("/v1/knowledge/runbooks");
    state.runbooks = data.runbooks || [];
    count.textContent = `共 ${state.runbooks.length} 个 runbook（tenant=${state.tenant}）`;
    if (
      state.selectedRunbook &&
      !state.runbooks.some((item) => item.name === state.selectedRunbook)
    ) {
      state.selectedRunbook = null;
      $("#runbook-name").disabled = false;
      $("#runbook-status").textContent = "当前文档不存在，可重新选择或新建。";
      setRunbookBusy(state.runbookBusy);
    }
    renderRunbookList();
  } catch (error) {
    state.runbooks = [];
    count.textContent = "加载失败";
    renderRunbookList();
    $("#runbook-list").append(
      el("p", { class: "muted", text: `无法加载 Runbook：${error.message}` }),
    );
    toast(`加载 Runbook 列表失败：${error.message}`, true);
  }
}

function renderRunbookList() {
  const container = $("#runbook-list");
  if (!container) return;
  container.replaceChildren();
  if (!state.runbooks.length) {
    container.append(el("p", { class: "muted", text: "暂无 runbook。" }));
    return;
  }
  for (const item of state.runbooks) {
    container.append(
      el(
        "button",
        {
          type: "button",
          class: `runbook-item${item.name === state.selectedRunbook ? " active" : ""}`,
          onClick: () => selectRunbook(item.name),
        },
        el("span", { class: "runbook-name", text: item.name }),
        el(
          "span",
          { class: "incident-meta" },
          el("span", { text: `${item.size_bytes ?? 0} B` }),
          el("span", { text: formatTime(item.modified_at) }),
        ),
      ),
    );
  }
}

async function selectRunbook(name) {
  if (state.runbookBusy) return;
  state.selectedRunbook = name;
  renderRunbookList();
  $("#runbook-status").textContent = `加载 ${name}…`;
  try {
    const doc = await api(`/v1/knowledge/runbooks/${encodeURIComponent(name)}`);
    if (state.selectedRunbook !== name) return;
    fillRunbookEditor({
      name: doc.name,
      content: doc.content || "",
      selected: true,
      status: `已加载 ${doc.name}（${formatTime(doc.modified_at)}）`,
    });
  } catch (error) {
    fillRunbookEditor({
      name,
      content: "",
      selected: false,
      status: `加载失败：${error.message}`,
    });
    toast(`加载 Runbook 失败：${error.message}`, true);
  }
}

function startNewRunbook() {
  if (state.runbookBusy) return;
  fillRunbookEditor({
    name: "",
    content: "",
    selected: false,
    status: "新建 Runbook：填写文件名与 Markdown 内容后保存。",
  });
  $("#runbook-name").focus();
}

async function saveRunbook(event) {
  event.preventDefault();
  if (state.runbookBusy) return;
  const selected = state.selectedRunbook;
  const name = selected || $("#runbook-name").value.trim();
  const content = $("#runbook-content").value;
  if (!name) {
    toast("请填写 runbook 文件名", true);
    return;
  }
  if (!selected && !RUNBOOK_NAME_RE.test(name)) {
    toast("文件名非法：需以 .md 结尾，仅字母、数字、点、下划线、短横线，且不能以点开头", true);
    return;
  }
  if (!content.trim()) {
    toast("Runbook 内容不能为空", true);
    return;
  }
  setRunbookBusy(true);
  try {
    const doc = await api(`/v1/knowledge/runbooks/${encodeURIComponent(name)}`, {
      method: "PUT",
      body: { content },
    });
    toast(doc.created ? "Runbook 已创建" : "Runbook 已更新");
    fillRunbookEditor({
      name: doc.name,
      content,
      selected: true,
      status: `已保存 ${doc.name}（${formatTime(doc.modified_at)}）`,
    });
    await loadRunbooks();
  } catch (error) {
    $("#runbook-status").textContent = `保存失败：${error.message}`;
    toast(`保存 Runbook 失败：${error.message}`, true);
  } finally {
    setRunbookBusy(false);
  }
}

async function deleteRunbook() {
  const name = state.selectedRunbook;
  if (!name || state.runbookBusy) return;
  if (!window.confirm(`确定删除 runbook ${name}？`)) return;
  setRunbookBusy(true);
  try {
    await api(`/v1/knowledge/runbooks/${encodeURIComponent(name)}`, {
      method: "DELETE",
    });
    toast("Runbook 已删除");
    fillRunbookEditor({
      name: "",
      content: "",
      selected: false,
      status: "已删除，可选择其他文档或新建。",
    });
    await loadRunbooks();
  } catch (error) {
    $("#runbook-status").textContent = `删除失败：${error.message}`;
    toast(`删除 Runbook 失败：${error.message}`, true);
  } finally {
    setRunbookBusy(false);
  }
}

function initEventHandlers() {
  $("#connection-form").addEventListener("submit", (event) => {
    event.preventDefault();
    state.tenant = $("#tenant-input").value.trim() || "default";
    state.token = $("#token-input").value.trim();
    storageSet("logagent.tenant", state.tenant);
    storageSet("logagent.token", state.token);
    state.selectedId = null;
    state.detail = null;
    state.runbookBusy = false;
    fillRunbookEditor({
      name: "",
      content: "",
      selected: false,
      status: "选择左侧文档或新建。",
    });
    toast(`连接已更新（tenant=${state.tenant}）`);
    loadIncidents();
    if (!$("#view-runbooks").classList.contains("hidden")) loadRunbooks();
  });

  for (const button of document.querySelectorAll(".tab")) {
    button.addEventListener("click", () => switchView(button.dataset.view));
  }
  $("#status-filter").addEventListener("change", () => loadIncidents());
  $("#refresh-incidents").addEventListener("click", () => loadIncidents());
  $("#chat-form").addEventListener("submit", submitChat);
  $("#runbook-new").addEventListener("click", startNewRunbook);
  $("#runbook-refresh").addEventListener("click", () => loadRunbooks());
  $("#runbook-form").addEventListener("submit", saveRunbook);
  $("#runbook-delete").addEventListener("click", deleteRunbook);
  $("#runbook-content").addEventListener("input", updateRunbookBytes);
}

function init() {
  $("#tenant-input").value = state.tenant;
  $("#token-input").value = state.token;
  initEventHandlers();
  loadIncidents();
}

init();
