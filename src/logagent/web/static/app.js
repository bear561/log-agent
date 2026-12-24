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
  chatServices: [],
  chatServiceSelected: new Set(),
  runbooks: [],
  selectedRunbook: null,
  runbookBusy: false,
  adminPane: "sources",
  adminSources: [],
  adminRegistered: [],
  selectedSourceId: null,
  sourceBusy: false,
  adminServices: [],
  selectedService: null,
  serviceBusy: false,
  adminRepos: [],
  repoPolls: 0,
  repoTimer: null,
};

function storageGet(key) {
  try {
    return sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

function setDirty(flagId, dirty) {
  const node = $(`#${flagId}`);
  if (node) node.classList.toggle("hidden", !dirty);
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
      node.addEventListener(key.slice(2).toLowerCase(), value);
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
  $("#view-admin").classList.toggle("hidden", view !== "admin");
  if (view === "chat") loadChatServices();
  if (view === "runbooks") loadRunbooks();
  if (view === "admin") switchAdminPane(state.adminPane || "sources");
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
    } else if (state.incidents.length && !state.detail) {
      await selectIncident(state.incidents[0].id, { keepList: true });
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
    container.append(
      el("p", { class: "muted", text: "暂无事故。收到告警 Webhook 后会出现在这里。" }),
    );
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
        ` ${entry.actor || "-"} / ${formatTime(entry.created_at)}`,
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

function servicePickerMeta(service) {
  const sources = (service.log_sources || []).join(", ") || "全部日志源";
  const repos = (service.repos || [])
    .map((repo) => {
      const name = repo.project || repo.url || "仓库";
      return repo.path_prefix ? `${name} (${repo.path_prefix})` : name;
    })
    .join(", ");
  return `日志源: ${sources} · 仓库: ${repos || "未关联仓库"}`;
}

function updateChatServicesHint() {
  const hint = $("#chat-services-hint");
  if (!hint) return;
  if (!state.chatServices.length) {
    hint.textContent =
      "服务目录为空，可在「系统配置 → 服务与仓库」中创建；不选服务时由系统自动判断。";
    return;
  }
  const selected = state.chatServiceSelected.size;
  hint.textContent = selected
    ? `已选 ${selected} 个服务：${selectedChatServices().join(", ")}；不选时由系统按问题自动判断。`
    : "可多选；不选服务时由系统按问题自动判断。";
}

function renderChatServices() {
  const container = $("#chat-services");
  if (!container) return;
  container.replaceChildren();
  for (const service of state.chatServices) {
    const checkbox = el("input", { type: "checkbox", value: service.service });
    checkbox.checked = state.chatServiceSelected.has(service.service);
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) state.chatServiceSelected.add(service.service);
      else state.chatServiceSelected.delete(service.service);
      updateChatServicesHint();
    });
    container.append(
      el(
        "label",
        { class: "check-chip service-chip" },
        checkbox,
        el(
          "span",
          { class: "service-chip-body" },
          el("span", { class: "service-chip-name", text: service.service }),
          el("span", { class: "service-chip-meta", text: servicePickerMeta(service) }),
        ),
      ),
    );
  }
  updateChatServicesHint();
}

async function loadChatServices() {
  const container = $("#chat-services");
  const hint = $("#chat-services-hint");
  if (!container) return;
  if (hint) hint.textContent = "加载服务目录中…";
  try {
    const data = await api("/v1/catalog/services");
    state.chatServices = data.services || [];
    const available = new Set(state.chatServices.map((item) => item.service));
    state.chatServiceSelected = new Set(
      [...state.chatServiceSelected].filter((name) => available.has(name)),
    );
    if (!state.chatServices.length) {
      container.replaceChildren();
      updateChatServicesHint();
      return;
    }
    renderChatServices();
  } catch (error) {
    state.chatServices = [];
    container.replaceChildren();
    if (hint) hint.textContent = `加载服务目录失败：${error.message}`;
  }
}

function selectedChatServices() {
  return state.chatServices
    .map((item) => item.service)
    .filter((name) => state.chatServiceSelected.has(name));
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
  const services = selectedChatServices();
  const since = $("#chat-since").value.trim();
  if (services.length) body.services = services;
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
  const citedIds = answerObject.evidence_ids || [];
  const evidenceList = Array.isArray(run.evidence) ? run.evidence : [];
  const evidenceById = new Map(evidenceList.map((item) => [item.id, item]));
  if (!citedIds.length) {
    panel.append(el("p", { class: "muted", text: "无" }));
  } else if (evidenceList.length) {
    for (const id of citedIds) {
      const item = evidenceById.get(id);
      if (!item) {
        panel.append(chips([id]));
        continue;
      }
      panel.append(
        el(
          "div",
          { class: "evidence-card" },
          el(
            "div",
            { class: "evidence-meta" },
            el("span", { class: "chip", text: item.id || id }),
            badge(item.kind || "-"),
            el("span", { text: item.source || "-" }),
          ),
          el("div", { class: "evidence-locator", text: item.locator || "-" }),
          item.excerpt ? el("pre", { class: "excerpt", text: item.excerpt }) : null,
        ),
      );
    }
  } else {
    panel.append(chips(citedIds));
    panel.append(el("p", { class: "muted", text: "该运行未保存证据详情（旧记录）。" }));
  }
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
  setDirty("runbook-dirty", false);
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
    if (!state.selectedRunbook && state.runbooks.length && !state.runbookBusy) {
      await selectRunbook(state.runbooks[0].name);
    }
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
    container.append(
      el("p", { class: "muted", text: "还没有 Runbook。点「新建 Runbook」写第一份排障手册。" }),
    );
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

const SOURCE_FIELD_IDS = [
  "source-file-path",
  "source-file-default_service",
  "source-file-encoding",
  "source-loki-base_url",
  "source-loki-tenant_id",
  "source-loki-token",
  "source-loki-timeout_seconds",
  "source-loki-max_range_hours",
  "source-clickhouse-url",
  "source-clickhouse-database",
  "source-clickhouse-table",
  "source-clickhouse-user",
  "source-clickhouse-password",
  "source-clickhouse-timeout_seconds",
  "source-clickhouse-max_range_hours",
  "source-es-url",
  "source-es-index",
  "source-es-user",
  "source-es-password",
  "source-es-api_key",
  "source-es-timeout_seconds",
  "source-es-max_range_hours",
  "source-es-timestamp_field",
  "source-es-service_field",
  "source-es-level_field",
  "source-es-message_field",
];

const SECRET_PLACEHOLDERS = {
  "source-loki-token": "已保存，留空保持不变",
  "source-clickhouse-password": "已保存，留空保持不变",
  "source-es-password": "已保存，留空保持不变",
  "source-es-api_key": "已保存，留空保持不变",
};

function inputField(field, value, placeholder = "", maxLength = 255) {
  const input = el("input", {
    type: "text",
    placeholder,
    maxlength: String(maxLength),
  });
  input.dataset.field = field;
  input.value = value === null || value === undefined ? "" : String(value);
  return input;
}

function selectField(field, value, options) {
  const select = el("select");
  select.dataset.field = field;
  for (const [optionValue, label] of options) {
    select.append(el("option", { value: optionValue, text: label }));
  }
  select.value = value || options[0][0];
  return select;
}

function labeledControl(label, control) {
  return el("label", { class: "field" }, el("span", { text: label }), control);
}

function rowValue(row, field) {
  const node = row.querySelector(`[data-field="${field}"]`);
  return node ? node.value.trim() : "";
}

function updateSourceKindVisibility() {
  const kind = $("#source-kind").value;
  for (const node of document.querySelectorAll(".source-kind-fields")) {
    node.classList.toggle("hidden", node.dataset.kind !== kind);
  }
}

function collectSourceConfig(kind) {
  const config = {};
  if (kind === "file") {
    const path = $("#source-file-path").value.trim();
    if (!path) throw new Error("请填写日志文件路径");
    config.path = path;
    const service = $("#source-file-default_service").value.trim();
    const encoding = $("#source-file-encoding").value.trim();
    if (service) config.default_service = service;
    if (encoding) config.encoding = encoding;
    return config;
  }
  if (kind === "loki") {
    config.base_url = $("#source-loki-base_url").value.trim();
    const tenant = $("#source-loki-tenant_id").value.trim();
    const token = $("#source-loki-token").value.trim();
    if (tenant) config.tenant_id = tenant;
    if (token) config.token = token;
    putOptionalNumber(config, "timeout_seconds", "#source-loki-timeout_seconds");
    putOptionalNumber(config, "max_range_hours", "#source-loki-max_range_hours");
    return config;
  }
  if (kind === "clickhouse") {
    config.url = $("#source-clickhouse-url").value.trim();
    for (const field of ["database", "table", "user"]) {
      const value = $(`#source-clickhouse-${field}`).value.trim();
      if (value) config[field] = value;
    }
    const password = $("#source-clickhouse-password").value.trim();
    if (password) config.password = password;
    putOptionalNumber(
      config,
      "timeout_seconds",
      "#source-clickhouse-timeout_seconds",
    );
    putOptionalNumber(
      config,
      "max_range_hours",
      "#source-clickhouse-max_range_hours",
    );
    return config;
  }
  config.url = $("#source-es-url").value.trim();
  for (const field of ["index", "user", "timestamp_field", "service_field", "level_field", "message_field"]) {
    const value = $(`#source-es-${field}`).value.trim();
    if (value) config[field] = value;
  }
  for (const secret of ["password", "api_key"]) {
    const value = $(`#source-es-${secret}`).value.trim();
    if (value) config[secret] = value;
  }
  putOptionalNumber(config, "timeout_seconds", "#source-es-timeout_seconds");
  putOptionalNumber(config, "max_range_hours", "#source-es-max_range_hours");
  return config;
}

function putOptionalNumber(config, key, selector) {
  const raw = $(selector).value.trim();
  if (!raw) return;
  const value = Number(raw);
  if (!Number.isFinite(value)) throw new Error(`${key} 必须是数字`);
  config[key] = value;
}

function setSourceBusy(busy) {
  state.sourceBusy = busy;
  $("#source-save").disabled = busy;
  $("#source-new").disabled = busy;
  $("#source-refresh").disabled = busy;
  $("#source-test").disabled = busy;
  $("#source-delete").disabled = busy || !state.selectedSourceId;
}

function renderAdminSourceList() {
  const container = $("#source-list");
  if (!container) return;
  container.replaceChildren();
  if (!state.adminSources.length) {
    container.append(
      el("p", { class: "muted", text: "还没有配置日志源。点「新建日志源」接入本机日志文件或日志平台。" }),
    );
    return;
  }
  for (const item of state.adminSources) {
    const target =
      item.config.path || item.config.base_url || item.config.url || "";
    const defaultService = item.config.default_service
      ? `服务 ${item.config.default_service}`
      : "";
    container.append(
      el(
        "button",
        {
          type: "button",
          class: `runbook-item${item.id === state.selectedSourceId ? " active" : ""}`,
          onClick: () => selectAdminSource(item.id),
        },
        el("span", { class: "runbook-name", text: item.name }),
        el(
          "span",
          { class: "incident-meta" },
          badge(item.kind, item.kind),
          badge(item.enabled ? "启用" : "停用", item.enabled ? "analyzed" : "closed"),
          defaultService ? el("span", { text: defaultService }) : null,
          el("span", { text: target }),
        ),
      ),
    );
  }
}

function fillSourceForm(source, status) {
  state.selectedSourceId = source ? source.id : null;
  for (const id of SOURCE_FIELD_IDS) {
    $(`#${id}`).value = "";
  }
  for (const [id, text] of Object.entries(SECRET_PLACEHOLDERS)) {
    $(`#${id}`).placeholder = text.replace("已保存，", "可选，");
  }
  if (!source) {
    $("#source-name").value = "";
    $("#source-kind").value = "file";
    $("#source-enabled").checked = true;
  } else {
    $("#source-name").value = source.name;
    $("#source-kind").value = source.kind;
    $("#source-enabled").checked = Boolean(source.enabled);
    const cfg = source.config || {};
    const set = (id, value) => {
      if (value !== null && value !== undefined) $(`#${id}`).value = String(value);
    };
    if (source.kind === "file") {
      set("source-file-path", cfg.path);
      set("source-file-default_service", cfg.default_service);
      set("source-file-encoding", cfg.encoding);
    } else if (source.kind === "loki") {
      set("source-loki-base_url", cfg.base_url);
      set("source-loki-tenant_id", cfg.tenant_id);
      set("source-loki-timeout_seconds", cfg.timeout_seconds);
      set("source-loki-max_range_hours", cfg.max_range_hours);
      if (cfg.token_configured) {
        $("#source-loki-token").placeholder = SECRET_PLACEHOLDERS["source-loki-token"];
      }
    } else if (source.kind === "clickhouse") {
      set("source-clickhouse-url", cfg.url);
      set("source-clickhouse-database", cfg.database);
      set("source-clickhouse-table", cfg.table);
      set("source-clickhouse-user", cfg.user);
      set("source-clickhouse-timeout_seconds", cfg.timeout_seconds);
      set("source-clickhouse-max_range_hours", cfg.max_range_hours);
      if (cfg.password_configured) {
        $("#source-clickhouse-password").placeholder =
          SECRET_PLACEHOLDERS["source-clickhouse-password"];
      }
    } else {
      set("source-es-url", cfg.url);
      set("source-es-index", cfg.index);
      set("source-es-user", cfg.user);
      set("source-es-timeout_seconds", cfg.timeout_seconds);
      set("source-es-max_range_hours", cfg.max_range_hours);
      set("source-es-timestamp_field", cfg.timestamp_field);
      set("source-es-service_field", cfg.service_field);
      set("source-es-level_field", cfg.level_field);
      set("source-es-message_field", cfg.message_field);
      if (cfg.password_configured) {
        $("#source-es-password").placeholder = SECRET_PLACEHOLDERS["source-es-password"];
      }
      if (cfg.api_key_configured) {
        $("#source-es-api_key").placeholder = SECRET_PLACEHOLDERS["source-es-api_key"];
      }
    }
  }
  updateSourceKindVisibility();
  setSourceBusy(false);
  setDirty("source-dirty", false);
  $("#source-status").textContent =
    status || (source ? `已加载 ${source.name}。` : "新建日志源：填写配置后点「保存」。");
  renderAdminSourceList();
}

function resetSourceForm(message) {
  fillSourceForm(null, message || "选择左侧日志源或新建。");
}

async function loadAdminSources() {
  const summary = $("#source-registered");
  if (summary) summary.textContent = "加载中…";
  try {
    const data = await api("/v1/admin/sources");
    state.adminSources = data.sources || [];
    state.adminRegistered = data.registered || [];
    if (summary) {
      summary.textContent = state.adminRegistered.length
        ? `生效中：${state.adminRegistered.map((item) => `${item.name}(${item.origin})`).join("、")}`
        : "生效中：无";
    }
    if (
      state.selectedSourceId &&
      !state.adminSources.some((item) => item.id === state.selectedSourceId)
    ) {
      state.selectedSourceId = null;
      setSourceBusy(state.sourceBusy);
    }
    renderAdminSourceList();
    if (
      state.adminPane === "sources" &&
      !state.selectedSourceId &&
      !state.sourceBusy &&
      state.adminSources.length
    ) {
      selectAdminSource(state.adminSources[0].id);
    }
  } catch (error) {
    if (summary) summary.textContent = "加载失败";
    toast(`加载日志源失败：${error.message}`, true);
  }
}

function selectAdminSource(id) {
  if (state.sourceBusy) return;
  const source = state.adminSources.find((item) => item.id === id);
  if (source) fillSourceForm(source, `已加载 ${source.name}。`);
}

function startNewSource() {
  if (state.sourceBusy) return;
  resetSourceForm("新建日志源：填写配置后保存；保存后立即用于新分析。");
  $("#source-name").focus();
}

function sourceRequestPayload() {
  const kind = $("#source-kind").value;
  return {
    name: $("#source-name").value.trim(),
    kind,
    enabled: $("#source-enabled").checked,
    config: collectSourceConfig(kind),
  };
}

async function saveAdminSource(event) {
  event.preventDefault();
  if (state.sourceBusy) return;
  let payload;
  try {
    payload = sourceRequestPayload();
  } catch (error) {
    toast(error.message, true);
    return;
  }
  if (!payload.name) {
    toast("请填写日志源名称", true);
    return;
  }
  const updating = Boolean(state.selectedSourceId);
  setSourceBusy(true);
  try {
    const saved = updating
      ? await api(`/v1/admin/sources/${encodeURIComponent(state.selectedSourceId)}`, {
          method: "PUT",
          body: payload,
        })
      : await api("/v1/admin/sources", { method: "POST", body: payload });
    toast(updating ? "日志源已更新" : "日志源已创建");
    await loadAdminSources();
    const fresh = state.adminSources.find((item) => item.id === saved.id);
    fillSourceForm(fresh || saved, `已保存 ${saved.name}；新分析/查询立即生效。`);
    setSourceBusy(false);
  } catch (error) {
    $("#source-status").textContent = `保存失败：${error.message}`;
    toast(`保存日志源失败：${error.message}`, true);
  } finally {
    setSourceBusy(false);
  }
}

async function testAdminSource() {
  if (state.sourceBusy) return;
  let payload;
  try {
    payload = sourceRequestPayload();
  } catch (error) {
    toast(error.message, true);
    return;
  }
  setSourceBusy(true);
  $("#source-status").textContent = "测试连接中…";
  try {
    const result = await api("/v1/admin/sources/test", {
      method: "POST",
      body: {
        id: state.selectedSourceId,
        name: payload.name || "test",
        kind: payload.kind,
        config: payload.config,
      },
    });
    const text = result.healthy ? "连接正常" : "不可用";
    const unsaved = !$("#source-dirty").classList.contains("hidden");
    $("#source-status").textContent =
      `测试结果：${text}（${result.message}）` +
      (unsaved ? "；当前修改尚未保存，点「保存」后生效。" : "");
    toast(
      result.healthy
        ? unsaved
          ? "连接正常；记得保存配置"
          : "日志源连接正常"
        : "日志源不可用",
      !result.healthy,
    );
  } catch (error) {
    $("#source-status").textContent = `测试失败：${error.message}`;
    toast(`测试日志源失败：${error.message}`, true);
  } finally {
    setSourceBusy(false);
  }
}

async function deleteAdminSource() {
  const id = state.selectedSourceId;
  if (!id || state.sourceBusy) return;
  const name = $("#source-name").value.trim() || id;
  if (!window.confirm(`确定删除日志源 ${name}？`)) return;
  setSourceBusy(true);
  try {
    await api(`/v1/admin/sources/${encodeURIComponent(id)}`, {
      method: "DELETE",
    });
    toast("日志源已删除");
    state.selectedSourceId = null;
    await loadAdminSources();
    resetSourceForm("已删除，可选择其他日志源或新建。");
  } catch (error) {
    $("#source-status").textContent = `删除失败：${error.message}`;
    toast(`删除日志源失败：${error.message}`, true);
  } finally {
    setSourceBusy(false);
  }
}

function renderServiceLogSources(selectedNames) {
  const container = $("#service-log-sources");
  if (!container) return;
  const chosen = new Set(selectedNames || []);
  const names = [
    ...new Set([
      ...state.adminRegistered.map((item) => item.name),
      ...chosen,
    ]),
  ].sort();
  container.replaceChildren();
  if (!names.length) {
    container.append(
      el("span", { class: "muted", text: "暂无可用日志源，请先在「日志源」页签创建。" }),
    );
    return;
  }
  for (const name of names) {
    const checkbox = el("input", { type: "checkbox", value: name });
    checkbox.checked = chosen.has(name);
    container.append(
      el(
        "label",
        { class: "check-chip" },
        checkbox,
        el("span", { text: name }),
      ),
    );
  }
}

function selectedServiceLogSources() {
  const names = [];
  for (const node of document.querySelectorAll("#service-log-sources input[type='checkbox']")) {
    if (node.checked) names.push(node.value);
  }
  return names;
}

function addRepoRow(data = {}) {
  const row = el("div", { class: "subform-row repo-row" });
  row.append(
    labeledControl(
      "Provider",
      selectField("provider", data.provider || "generic", [
        ["generic", "generic"],
        ["github", "github"],
        ["gitlab", "gitlab"],
      ]),
    ),
    labeledControl(
      "项目/仓库名",
      inputField("project", data.project, "pay/payment-api", 255),
    ),
    labeledControl(
      "URL（generic 必填）",
      inputField("url", data.url, "本地仓库路径或远程 URL", 1024),
    ),
    labeledControl(
      "语言（可选）",
      inputField("language", data.language, "python", 32),
    ),
    labeledControl(
      "路径前缀（可选）",
      inputField("path_prefix", data.path_prefix, "", 512),
    ),
    labeledControl(
      "凭据环境变量（可选）",
      inputField("credential_env", data.credential_env, "GIT_TOKEN", 128),
    ),
    el("button", {
      type: "button",
      class: "btn btn-danger",
      text: "移除",
      onClick: () => row.remove(),
    }),
  );
  $("#service-repos").append(row);
}

function addDeployRow(data = {}) {
  const row = el("div", { class: "subform-row deploy-row" });
  row.append(
    labeledControl("环境（如 prod）", inputField("env", data.env, "prod", 32)),
    labeledControl(
      "Commit（7~40 位）",
      inputField("commit", data.commit, "abcdef1234", 40),
    ),
    labeledControl(
      "部署时间 ISO（可选）",
      inputField("deployed_at", data.deployed_at, "2026-12-23T10:00:00Z", 64),
    ),
    labeledControl("部署人（可选）", inputField("by", data.by, "ci", 128)),
    el("button", {
      type: "button",
      class: "btn btn-danger",
      text: "移除",
      onClick: () => row.remove(),
    }),
  );
  $("#service-deploys").append(row);
}

function collectServiceRepos() {
  const repos = [];
  for (const row of document.querySelectorAll("#service-repos .repo-row")) {
    const fields = [...row.querySelectorAll("[data-field]")];
    if (!fields.some((node) => node.value.trim())) continue;
    const project = rowValue(row, "project");
    if (!project) throw new Error("请填写仓库项目名（project）");
    const repo = {
      provider: rowValue(row, "provider") || "generic",
      project,
    };
    const url = rowValue(row, "url");
    const language = rowValue(row, "language");
    const pathPrefix = rowValue(row, "path_prefix");
    const credentialEnv = rowValue(row, "credential_env");
    if (url) repo.url = url;
    if (language) repo.language = language;
    if (pathPrefix) repo.path_prefix = pathPrefix;
    if (credentialEnv) repo.credential_env = credentialEnv;
    repos.push(repo);
  }
  return repos;
}

function collectServiceDeploys() {
  const deploys = {};
  for (const row of document.querySelectorAll("#service-deploys .deploy-row")) {
    const env = rowValue(row, "env");
    const commit = rowValue(row, "commit");
    if (!env && !commit) continue;
    if (!env || !commit) throw new Error("部署环境与 commit 必须同时填写");
    if (!/^[0-9a-fA-F]{7,40}$/.test(commit)) {
      throw new Error(`部署 ${env} 的 commit 必须是 7~40 位十六进制`);
    }
    if (deploys[env]) throw new Error(`部署环境重复：${env}`);
    const entry = { commit };
    const deployedAt = rowValue(row, "deployed_at");
    const by = rowValue(row, "by");
    if (deployedAt) entry.deployed_at = deployedAt;
    if (by) entry.by = by;
    deploys[env] = entry;
  }
  return deploys;
}

function collectServicePayload() {
  return {
    service: $("#service-name").value.trim(),
    team: $("#service-team").value.trim() || null,
    repos: collectServiceRepos(),
    log_sources: selectedServiceLogSources(),
    deploys: collectServiceDeploys(),
    runbook: $("#service-runbook").value.trim() || null,
    owners: $("#service-owners")
      .value.split(",")
      .map((item) => item.trim())
      .filter(Boolean),
  };
}

function renderAdminServiceList() {
  const container = $("#service-list");
  if (!container) return;
  container.replaceChildren();
  if (!state.adminServices.length) {
    container.append(
      el("p", { class: "muted", text: "还没有服务。点「新建服务」把日志源、仓库和部署 commit 关联起来。" }),
    );
    return;
  }
  for (const item of state.adminServices) {
    const repoCount = (item.repos || []).length;
    const logSources = (item.log_sources || []).join(", ") || "全部源";
    container.append(
      el(
        "button",
        {
          type: "button",
          class: `runbook-item${item.service === state.selectedService ? " active" : ""}`,
          onClick: () => selectAdminService(item.service),
        },
        el("span", { class: "runbook-name", text: item.service }),
        el(
          "span",
          { class: "incident-meta" },
          el("span", { text: item.team || "-" }),
          el("span", { text: `${repoCount} 仓库` }),
          el("span", { text: logSources }),
        ),
      ),
    );
  }
}

function fillServiceForm(service, status) {
  state.selectedService = service ? service.service : null;
  $("#service-name").value = service ? service.service : "";
  $("#service-name").disabled = Boolean(service);
  $("#service-team").value = (service && service.team) || "";
  $("#service-owners").value = (service && service.owners ? service.owners : []).join(", ");
  $("#service-runbook").value = (service && service.runbook) || "";
  $("#service-repos").replaceChildren();
  for (const repo of (service && service.repos) || []) addRepoRow(repo);
  $("#service-deploys").replaceChildren();
  for (const [env, deploy] of Object.entries((service && service.deploys) || {})) {
    addDeployRow({ env, ...deploy });
  }
  renderServiceLogSources((service && service.log_sources) || []);
  setServiceBusy(false);
  setDirty("service-dirty", false);
  $("#service-status").textContent =
    status || (service ? `已加载 ${service.service}。` : "从左侧选择服务，或新建一个。");
  renderAdminServiceList();
}

function resetServiceForm(message) {
  fillServiceForm(null, message || "选择左侧服务或新建。");
}

function setServiceBusy(busy) {
  state.serviceBusy = busy;
  $("#service-save").disabled = busy;
  $("#service-new").disabled = busy;
  $("#service-refresh").disabled = busy;
  $("#service-delete").disabled = busy || !state.selectedService;
  $("#service-repo-add").disabled = busy;
  $("#service-deploy-add").disabled = busy;
}

async function loadAdminServices() {
  const count = $("#service-count");
  if (count) count.textContent = "加载中…";
  try {
    await loadAdminSources();
    const data = await api("/v1/admin/services");
    state.adminServices = data.services || [];
    if (count) count.textContent = `共 ${state.adminServices.length} 个服务`;
    renderAdminServiceList();
    renderServiceLogSources(selectedServiceLogSources());
    if (
      state.selectedService &&
      !state.adminServices.some((item) => item.service === state.selectedService)
    ) {
      resetServiceForm("当前服务不存在，可重新选择或新建。");
    } else if (
      !state.selectedService &&
      !state.serviceBusy &&
      state.adminServices.length
    ) {
      fillServiceForm(state.adminServices[0], `已加载 ${state.adminServices[0].service}。`);
    }
  } catch (error) {
    if (count) count.textContent = "加载失败";
    toast(`加载服务目录失败：${error.message}`, true);
  }
}

function selectAdminService(name) {
  if (state.serviceBusy) return;
  const service = state.adminServices.find((item) => item.service === name);
  if (service) fillServiceForm(service, `已加载 ${service.service}。`);
}

function startNewService() {
  if (state.serviceBusy) return;
  resetServiceForm("新建服务：填写服务名、仓库映射与部署 commit 后保存。");
  $("#service-name").focus();
}

async function saveAdminService(event) {
  event.preventDefault();
  if (state.serviceBusy) return;
  let payload;
  try {
    payload = collectServicePayload();
  } catch (error) {
    toast(error.message, true);
    return;
  }
  if (!payload.service) {
    toast("请填写服务名", true);
    return;
  }
  if (!/^[a-z0-9][a-z0-9._-]{0,127}$/.test(payload.service)) {
    toast("服务名非法：需以小写字母或数字开头，仅含小写字母、数字、点、下划线、短横线", true);
    return;
  }
  setServiceBusy(true);
  try {
    const result = await api(`/v1/admin/services/${encodeURIComponent(payload.service)}`, {
      method: "PUT",
      body: payload,
    });
    toast(result.created ? "服务已创建并同步" : "服务已更新并同步");
    state.selectedService = result.service.service;
    await loadAdminServices();
    const fresh = state.adminServices.find(
      (item) => item.service === result.service.service,
    );
    fillServiceForm(
      fresh || result.service,
      `已保存 ${result.service.service} 并同步服务目录。`,
    );
    await loadAdminRepos();
  } catch (error) {
    $("#service-status").textContent = `保存失败：${error.message}`;
    toast(`保存服务失败：${error.message}`, true);
  } finally {
    setServiceBusy(false);
  }
  loadChatServices();
}

async function deleteAdminService() {
  const name = state.selectedService;
  if (!name || state.serviceBusy) return;
  if (!window.confirm(`确定删除服务 ${name}？删除后该服务会被停用。`)) return;
  setServiceBusy(true);
  try {
    await api(`/v1/admin/services/${encodeURIComponent(name)}`, {
      method: "DELETE",
    });
    toast("服务已删除并停用");
    resetServiceForm("已删除，可选择其他服务或新建。");
    await loadAdminServices();
    await loadAdminRepos();
  } catch (error) {
    $("#service-status").textContent = `删除失败：${error.message}`;
    toast(`删除服务失败：${error.message}`, true);
  } finally {
    setServiceBusy(false);
  }
  loadChatServices();
}

function renderAdminRepoList() {
  const container = $("#repo-list");
  if (!container) return;
  container.replaceChildren();
  if (!state.adminRepos.length) {
    container.append(
      el("p", {
        class: "detail-empty",
        text: "暂无仓库。请先在「服务与仓库」页签创建服务并配置仓库映射。",
      }),
    );
    return;
  }
  for (const repo of state.adminRepos) {
    const card = el("section", { class: "panel repo-card" });
    const meta = [
      badge(repo.provider, repo.provider),
      el("span", { text: repo.url || "-" }),
    ];
    if (repo.path_prefix) meta.push(el("span", { text: `prefix=${repo.path_prefix}` }));
    if (repo.default_language) meta.push(el("span", { text: `lang=${repo.default_language}` }));
    if (repo.credential_env) meta.push(el("span", { text: `token_env=${repo.credential_env}` }));
    const commitInput = el("input", {
      type: "text",
      placeholder: "commit sha（7~40 位十六进制）",
      maxlength: "40",
      "aria-label": `索引提交 ${repo.name}`,
    });
    const indexButton = el("button", {
      type: "button",
      class: "btn btn-primary",
      text: "开始索引",
      onClick: () => triggerRepoIndex(repo.id, commitInput.value),
    });
    card.append(
      el(
        "div",
        { class: "detail-head" },
        el(
          "div",
          { class: "detail-title" },
          el("h2", { text: repo.name }),
          el("div", { class: "incident-meta" }, ...meta),
        ),
        el("div", { class: "actions-row" }, commitInput, indexButton),
      ),
    );
    const commits = repo.commits || [];
    if (!commits.length) {
      card.append(el("p", { class: "muted", text: "暂无索引记录。" }));
    } else {
      const list = el("div", { class: "commit-list" });
      for (const commit of commits) {
        const kind =
          commit.status === "ready"
            ? "analyzed"
            : commit.status === "failed"
              ? "wrong"
              : commit.status;
        const row = el(
          "div",
          { class: "commit-row" },
          badge(commit.status, kind),
          el("span", { class: "chip", text: commit.commit }),
          el("span", {
            class: "muted",
            text: `symbols=${commit.symbol_count} chunks=${commit.chunk_count} embedded=${commit.embedded_count}`,
          }),
          commit.indexed_at
            ? el("span", { class: "muted", text: formatTime(commit.indexed_at) })
            : null,
          commit.error
            ? el("pre", { class: "excerpt", text: commit.error })
            : null,
        );
        list.append(row);
      }
      card.append(list);
    }
    container.append(card);
  }
}

function scheduleRepoPoll() {
  window.clearTimeout(state.repoTimer);
  if (state.repoPolls <= 0) return;
  state.repoTimer = window.setTimeout(async () => {
    state.repoPolls -= 1;
    if (
      $("#view-admin").classList.contains("hidden") ||
      state.adminPane !== "repos"
    ) {
      return;
    }
    await loadAdminRepos();
  }, 2500);
}

async function loadAdminRepos() {
  const count = $("#repo-count");
  if (count) count.textContent = "加载中…";
  try {
    const data = await api("/v1/admin/repos");
    state.adminRepos = data.repos || [];
    if (count) count.textContent = `共 ${state.adminRepos.length} 个仓库`;
    renderAdminRepoList();
    const active = state.adminRepos.some((repo) =>
      (repo.commits || []).some(
        (commit) => commit.status === "pending" || commit.status === "indexing",
      ),
    );
    if (active && state.repoPolls > 0) {
      scheduleRepoPoll();
    } else if (!active) {
      state.repoPolls = 0;
    }
  } catch (error) {
    if (count) count.textContent = "加载失败";
    $("#repo-list").replaceChildren(
      el("p", { class: "muted", text: `无法加载仓库：${error.message}` }),
    );
    toast(`加载仓库列表失败：${error.message}`, true);
  }
}

async function triggerRepoIndex(repoId, rawCommit) {
  const commit = String(rawCommit || "").trim();
  if (!/^[0-9a-fA-F]{7,40}$/.test(commit)) {
    toast("请输入 7~40 位十六进制 commit", true);
    return;
  }
  try {
    const result = await api(`/v1/repos/${encodeURIComponent(repoId)}/index`, {
      method: "POST",
      body: { commit },
    });
    toast(
      result.queued
        ? "索引任务已入队，稍后自动刷新状态"
        : "索引记录已创建但入队失败，请检查 Worker/Redis",
      !result.queued,
    );
    state.repoPolls = 20;
    await loadAdminRepos();
  } catch (error) {
    toast(`触发索引失败：${error.message}`, true);
  }
}

function switchAdminPane(pane) {
  state.adminPane = pane;
  for (const button of document.querySelectorAll(".subtab")) {
    button.classList.toggle("active", button.dataset.admin === pane);
  }
  for (const name of ["sources", "services", "repos"]) {
    $(`#admin-pane-${name}`).classList.toggle("hidden", name !== pane);
  }
  window.clearTimeout(state.repoTimer);
  if (pane === "sources") loadAdminSources();
  else if (pane === "services") loadAdminServices();
  else loadAdminRepos();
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
    state.sourceBusy = false;
    state.serviceBusy = false;
    state.selectedSourceId = null;
    state.selectedService = null;
    state.adminSources = [];
    state.adminRegistered = [];
    state.adminServices = [];
    state.adminRepos = [];
    state.chatServices = [];
    state.chatServiceSelected = new Set();
    state.repoPolls = 0;
    window.clearTimeout(state.repoTimer);
    fillRunbookEditor({
      name: "",
      content: "",
      selected: false,
      status: "选择左侧文档或新建。",
    });
    resetSourceForm("选择左侧日志源或新建。");
    resetServiceForm("选择左侧服务或新建。");
    $("#source-registered").textContent = "";
    $("#service-count").textContent = "";
    $("#repo-count").textContent = "";
    renderAdminRepoList();
    toast(`连接已更新（tenant=${state.tenant}）`);
    loadIncidents();
    loadChatServices();
    if (!$("#view-runbooks").classList.contains("hidden")) loadRunbooks();
    if (!$("#view-admin").classList.contains("hidden")) {
      switchAdminPane(state.adminPane || "sources");
    }
  });

  for (const button of document.querySelectorAll(".tab")) {
    button.addEventListener("click", () => switchView(button.dataset.view));
  }
  for (const button of document.querySelectorAll(".subtab")) {
    button.addEventListener("click", () => switchAdminPane(button.dataset.admin));
  }
  $("#status-filter").addEventListener("change", () => loadIncidents());
  $("#refresh-incidents").addEventListener("click", () => loadIncidents());
  $("#chat-form").addEventListener("submit", submitChat);
  $("#runbook-new").addEventListener("click", startNewRunbook);
  $("#runbook-refresh").addEventListener("click", () => loadRunbooks());
  $("#runbook-form").addEventListener("submit", saveRunbook);
  $("#runbook-delete").addEventListener("click", deleteRunbook);
  $("#runbook-content").addEventListener("input", updateRunbookBytes);
  $("#runbook-form").addEventListener("input", () => setDirty("runbook-dirty", true));
  $("#source-form").addEventListener("input", () => setDirty("source-dirty", true));
  $("#source-form").addEventListener("change", () => setDirty("source-dirty", true));
  $("#service-form").addEventListener("input", () => setDirty("service-dirty", true));
  $("#service-form").addEventListener("change", () => setDirty("service-dirty", true));
  $("#source-new").addEventListener("click", startNewSource);
  $("#source-refresh").addEventListener("click", () => loadAdminSources());
  $("#source-form").addEventListener("submit", saveAdminSource);
  $("#source-test").addEventListener("click", testAdminSource);
  $("#source-delete").addEventListener("click", deleteAdminSource);
  $("#source-kind").addEventListener("change", updateSourceKindVisibility);
  $("#service-new").addEventListener("click", startNewService);
  $("#service-refresh").addEventListener("click", () => loadAdminServices());
  $("#service-form").addEventListener("submit", saveAdminService);
  $("#service-delete").addEventListener("click", deleteAdminService);
  $("#service-repo-add").addEventListener("click", () => addRepoRow());
  $("#service-deploy-add").addEventListener("click", () => addDeployRow());
  $("#repo-refresh").addEventListener("click", () => loadAdminRepos());
}

function init() {
  $("#tenant-input").value = state.tenant;
  $("#token-input").value = state.token;
  initEventHandlers();
  updateSourceKindVisibility();
  setSourceBusy(false);
  setServiceBusy(false);
  renderServiceLogSources([]);
  renderAdminRepoList();
  loadChatServices();
  loadIncidents();
}

init();
