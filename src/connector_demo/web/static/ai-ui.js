"use strict";

const ai = { sources: new Map(), status: null, statusLoading: false, statusError: "", sidebarOpen: window.innerWidth > 1050, narrow: window.innerWidth <= 1050, search: "" };
const aiMark = () => '<svg class="agent-mark" aria-hidden="true"><use href="#icon-agent"></use></svg>';

function aiSourceState(identifier = ui.source?.id) {
  if (!ai.sources.has(identifier)) ai.sources.set(identifier, { messages: [], text: "", loaded: !identifier, loading: false, pending: false, error: "", historyError: "", scrollTop: 0, scrollEnd: true });
  return ai.sources.get(identifier);
}

function aiVisible(identifier) {
  return ui.route === "agent" && ui.source?.id === identifier;
}

function aiRunActive(run) {
  return Boolean(run && ["running", "waiting_user", "waiting_parameters"].includes(run.status));
}

function aiRunWorking(state) {
  return Boolean(state.pending || state.run?.status === "running" || state.run?.status === "waiting_parameters");
}

function aiDetail(key, label, body, defaultOpen = false, className = "") {
  const remembered = aiSourceState().detailState?.[key];
  return `<details class="${className}" data-ai-detail="${escapeHTML(key)}" ${(remembered ?? defaultOpen) ? "open" : ""}><summary>${label}</summary>${body}</details>`;
}

function aiToolEvidence(event, key) {
  const raw = event.result;
  if (raw == null) return "";
  const result = typeof raw === "object" ? { ...raw } : raw;
  const script = result?.script;
  if (result && typeof result === "object") {
    delete result.script;
    if (result.tables) result.tables = result.tables.map(({ records, json_records, ...metadata }) => metadata);
  }
  const value = typeof result === "string" ? result : JSON.stringify(result, null, 2);
  return aiDetail(`${key}:result`, "查看工具结果", `<pre tabindex="0">${escapeHTML(value.slice(0, 40000))}</pre>${script ? aiDetail(`${key}:script`, "查看试调脚本", `<pre tabindex="0">${escapeHTML(script)}</pre>`) : ""}`, false, "ai-agent-evidence");
}

function aiRunTimeline(events, state, segment = state.run.id) {
  const groups = [], byAction = new Map();
  events.filter(event => !["planning", "succeeded", "failed", "cancelled"].includes(event.stage)).forEach(event => {
    if (event.action_id && byAction.has(event.action_id)) byAction.get(event.action_id).push(event);
    else {
      const group = [event]; groups.push(group);
      if (event.action_id) byAction.set(event.action_id, group);
    }
  });
  return groups.map((group, index) => {
    const first = group[0], event = group[group.length - 1];
    const isStart = ["probing", "debugging"].includes(event.stage);
    const working = isStart && state.run.status === "running";
    const paused = isStart && !working;
    const tool = ["probing", "probe_result"].includes(event.stage) ? "接口试调" : ["debugging", "debug_result"].includes(event.stage) ? "连接器调试" : "执行记录";
    const label = paused ? `${tool}尚未完成` : working ? `${tool}中…` : event.summary || event.message || tool;
    const tone = event.result?.status === "failed" ? "error" : event.result?.status === "succeeded" ? "success" : "planning";
    const duration = event.duration_seconds ?? event.result?.duration_seconds;
    const purpose = first !== event && first.message && first.message !== label ? `<p class="ai-tool-purpose">${escapeHTML(first.message)}</p>` : "";
    return `<li class="ai-agent-timeline-item ${tone} ${working ? "working" : ""}"><span class="ai-agent-timeline-dot"></span><div class="ai-agent-timeline-body"><strong>${escapeHTML(label)}</strong>${duration != null ? `<span class="ai-agent-timeline-meta"> · ${Number(duration).toFixed(1)} 秒</span>` : ""}${purpose}${aiToolEvidence(event, `${segment}:${event.id || event.action_id || index}`)}</div></li>`;
  }).join("");
}

function aiPreview(table) {
  const columns = Object.entries(table.columns || table.schema || {});
  const records = (table.records || []).slice(0, 5);
  const cell = value => value == null ? '<span class="ai-null">NULL</span>' : escapeHTML(typeof value === "object" ? JSON.stringify(value) : String(value));
  return `<div class="ai-preview-scroll"><table class="ai-preview-table"><thead><tr>${columns.map(([name, type]) => `<th>${escapeHTML(name)}<small>${escapeHTML(typeof type === "string" ? type : JSON.stringify(type))}</small></th>`).join("")}</tr></thead><tbody>${records.map(row => `<tr>${columns.map(([name]) => `<td title="${escapeHTML(typeof row[name] === "object" ? JSON.stringify(row[name]) : String(row[name] ?? ""))}">${cell(row[name])}</td>`).join("")}</tr>`).join("")}</tbody></table></div><p class="ai-preview-note">${records.length ? `展示前 ${records.length} 条样本` : "本次没有样本记录，已保留字段声明"} · 调试未写入目标数据库</p>`;
}

function aiRunCard(state) {
  const run = state.run;
  if (!run) return state.runError ? `<div class="ai-agent-error" role="alert">任务状态获取失败：${escapeHTML(state.runError)} ${button("重新获取任务", "ai-agent-retry", "text")}</div>` : "";
  const active = aiRunActive(run), readonly = state.readonly;
  if (run.status === "succeeded" && !run.code && !state.runError && run.outcome !== "saved_draft") {
    return aiMessageText(run.message);
  }
  const labels = { running: "正在处理", waiting_user: "等待你的回复", waiting_parameters: "等待填写连接参数", succeeded: run.code || run.outcome === "saved_draft" ? "已调试并保存草稿" : "回答完成", failed: "本次任务未完成", cancelled: "任务已停止" };
  const showQuestion = !state.flowRendered && run.status === "waiting_user";
  const showParameters = !state.flowRendered && run.status === "waiting_parameters";
  const showDebug = run.debug && (run.code || !active);
  const sampled = run.debug?.sampled || run.debug?.validation_mode === "sample";
  const debugLabel = run.debug?.status !== "succeeded" ? "调试失败" : sampled ? "抽样通过" : "调试通过";
  if (sampled && run.status === "succeeded") labels.succeeded = "已抽样验证并保存草稿";
  const events = run.events || [];
  const evidence = !state.flowRendered && events.length ? aiDetail(`${run.id}:timeline`, `执行记录 · ${events.length} 项`, `<ol>${aiRunTimeline(events, state)}</ol>`, Boolean(state.showEvents), "ai-agent-events") : "";
  if (readonly && run.status === "succeeded") {
    const stats = run.debug ? " · " + debugLabel + " · " + (run.debug.tables || []).length + " 张表" : "";
    const history = (run.debug?.tables || []).map(table => aiDetail(
      run.id + ":table:" + (table.table || table.name),
      escapeHTML(table.table || table.name) + " · " + Number(table.records_read || 0) + " 条", aiPreview(table))).join("");
    const code = run.code ? aiDetail(run.id + ":code", "查看当时的连接器代码",
      '<pre tabindex="0">' + escapeHTML(run.code) + '</pre>') : "";
    return aiMessageText(run.message) + aiDetail(
      run.id + ":archive", "历史草稿" + stats,
      (sampled ? '<p class="ai-sample-note">只验证了部分记录，未读完全部数据。</p>' : "") + history + code,
      false, "ai-agent-run is-history");
  }
  return `<section class="ai-agent-run ${readonly ? "is-history" : ""}" aria-label="连接器开发任务"><div class="ai-agent-run-heading">${run.status === "running" ? '<span class="spinner"></span>' : icon(run.status === "succeeded" ? "check" : "info")}<strong>${escapeHTML(labels[run.status] || run.status)}</strong><span class="spacer"></span>${active && !readonly ? button("停止", "ai-agent-cancel", "text", state.pending ? "disabled" : "") : ""}</div>${run.message && !["waiting_user", "waiting_parameters"].includes(run.status) ? aiMessageText(run.message) : ""}${evidence}${showQuestion ? `<div class="ai-agent-question">${aiMessageText(run.question || "请在下方补充信息。")}</div>` : ""}${showParameters ? `<div class="ai-agent-question"><p>请在表单中填写连接参数，随后继续真实试调。</p>${button("填写连接参数", "ai-agent-parameters", "ai-primary")}</div>` : ""}${run.error ? `<p class="ai-agent-error" role="alert">${escapeHTML(run.error)}</p>` : ""}${!readonly && ["failed", "cancelled"].includes(run.status) ? `<div class="ai-task-recovery">${button("修改连接参数", "ai-edit-parameters")}${button("重试任务", "ai-task-resume", "ai-primary", state.pending ? "disabled" : "")}</div>` : ""}${showDebug ? `<div class="ai-agent-debug"><strong>${debugLabel}</strong><span>${Number(run.debug.records_read || 0)} 条记录 · ${(run.debug.tables || []).length} 张表</span>${sampled ? '<p class="ai-sample-note">只验证了部分记录，未读完全部数据。</p>' : ""}${(run.debug.tables || []).map(table => aiDetail(`${run.id}:table:${table.table || table.name}`, `${escapeHTML(table.table || table.name)} · ${Number(table.records_read || 0)} 条`, aiPreview(table))).join("")}</div>` : ""}${run.code ? aiDetail(`${run.id}:code`, "查看本次连接器代码", `<pre tabindex="0">${escapeHTML(run.code)}</pre>`, false, "ai-agent-code") : ""}${run.status === "succeeded" && run.code ? `<div class="ai-agent-finish"><span>${readonly ? "本次生成的历史版本" : "草稿已保存；核对表与样本后，可在连接器页面发布。"}</span>${!readonly ? button("打开连接器", "ai-editor", "ai-primary", "", "code") : ""}</div>` : ""}${state.runError ? `<div class="ai-agent-error" role="alert">${escapeHTML(state.runError)} ${button("重新获取任务", "ai-agent-retry", "text")}</div>` : ""}</section>`;
}

function aiTurn(body, activity = "", className = "", label = "数灵") {
  return `<article class="ai-message ai-message-assistant ai-turn ${className}" aria-label="${escapeHTML(label)}"><div class="ai-answer-mark">${aiMark()}</div><div class="ai-message-content"><div class="ai-turn-heading"><span class="ai-speaker">数灵</span>${activity}</div>${body}</div></article>`;
}

function aiClarification(message, question, current) {
  const reason = (message || "").trim();
  const prompt = (question || "").trim() || reason || "请补充信息";
  // Keep an embedded question just once, even if the model repeated it in its explanation.
  const explanation = prompt.includes(reason) ? "" : reason.endsWith(prompt) ? reason.slice(0, -prompt.length).trim() : reason;
  const embedded = explanation.includes(prompt);
  const overview = !embedded && explanation ? `<div class="ai-turn-context">${aiMessageText(explanation)}</div>` : "";
  return `${overview}<div class="ai-turn-question${current ? " is-current" : ""}">${aiMessageText(embedded ? reason : prompt)}</div>`;
}

function aiProgress(tools, state, saved, sequence) {
  const receipt = saved ? `<span class="ai-parameter-saved">${icon("check")}连接参数已保存</span>` : "";
  if (!tools.length) return receipt;
  const counts = new Map(), seen = new Set();
  for (const event of tools) {
    if (event.action_id && seen.has(event.action_id)) continue;
    if (event.action_id) seen.add(event.action_id);
    const label = event.stage?.startsWith("prob") ? "试调" : event.stage?.startsWith("debug") ? "调试" : event.stage === "retry" ? "重试" : "执行记录";
    counts.set(label, (counts.get(label) || 0) + 1);
  }
  const summary = [...counts].map(([key, count]) => `${key} ${count} 次`).join(" · ");
  const key = `${state.run.id}:segment:${tools[0].action_id || tools[0].id || sequence}`;
  const label = `<span class="ai-visually-hidden">执行记录：</span>${summary}`;
  return receipt + aiDetail(key, label, `<ol>${aiRunTimeline(tools, state, key)}</ol>`, false, "ai-agent-events ai-progress-block");
}

function aiRunFlow(state) {
  const run = state.run;
  if (!run) return aiRunCard(state);
  const events = run.events || [], parts = [];
  const stop = state.readonly ? "" : button("停止", "ai-agent-cancel", "text", state.pending ? "disabled" : "");
  const waiting = !state.readonly && run.status === "waiting_parameters";
  const lastForm = events.map(event => event.stage).lastIndexOf("parameters");
  const lastQuestion = events.map(event => event.stage).lastIndexOf("question");
  let tools = [], saved = false, sequence = 0, afterQuestion = false;
  const activity = () => {
    const html = aiProgress(tools, state, saved, sequence++);
    tools = [];
    saved = false;
    return html;
  };
  const reply = (body, style = "", label = "数灵") => parts.push(aiTurn(body, activity(), style, label));
  const receipt = () => {
    parts.push(`<div class="ai-user-receipt">${icon("check")}连接参数已保存</div>`);
    saved = false;
  };
  const ask = (reason, question, current) => {
    const active = current && !state.readonly && !state.pending;
    const actions = active ? `<div class="ai-reply-hint">${stop}</div>` : "";
    reply(aiClarification(reason, question, active) + actions, "ai-clarification");
    afterQuestion = true;
  };
  events.forEach((event, index) => {
    switch (event.stage) {
      case "planning": case "succeeded": case "failed": case "cancelled": case "parameters":
        break;
      case "parameters_saved":
        if (waiting && index > lastForm) break;
        // A form submission can be the user's only reply to the previous question.
        if (afterQuestion && !tools.length) receipt();
        else saved = true;
        afterQuestion = false;
        break;
      case "user_answer":
        if (tools.length) reply("", "ai-tools-only");
        if (saved) receipt();
        parts.push(aiMessage({ role: "user", content: event.message }, -1));
        afterQuestion = false;
        break;
      case "question": {
        const current = run.status === "waiting_user" && index === lastQuestion;
        ask(current && run.stage === "context_recovered" ? run.message : event.message,
            current ? run.question || event.question : event.question, current);
        break;
      }
      default:
        // A candidate waiting for its first parameter form has not run yet.
        if (event.stage !== "debugging" || events[index + 1]?.stage !== "parameters") tools.push(event);
    }
  });
  if (run.status === "waiting_user") {
    if (lastQuestion === -1) ask(run.message, run.question, true);
    else if (tools.length || saved) reply("", "ai-tools-only");
  } else if (waiting) {
    const event = events[lastForm] || {};
    const names = Object.entries(run.parameters || {}).map(([key, field]) => field.label || key);
    const labels = names.length ? names : (event.parameter_names || []);
    const filled = events.slice(lastForm + 1).some(item => item.stage === "parameters_saved");
    reply(`<div class="ai-parameter-request"><strong>${filled ? "连接参数已保存" : "需要连接参数"}</strong>${!filled && event.message ? aiMessageText(event.message) : ""}${labels.length ? `<span>${escapeHTML(labels.join("、"))}</span>` : ""}<div class="ai-parameter-actions">${button(filled ? "确认参数并继续" : "填写连接参数", "ai-agent-parameters", "ai-primary")}${stop}</div></div>`);
  } else if (run.status === "running") {
    reply(`<div class="ai-progress-current" role="status"><span class="spinner"></span><span>${escapeHTML(run.message || "正在分析接口信息…")}</span>${stop}</div>`);
  } else {
    reply(aiRunCard({ ...state, flowRendered: true }), "ai-result", run.status === "succeeded" && !run.code ? "回答完成" : "数灵");
  }
  if (aiRunActive(run) && state.runError) parts.push(aiRunCard({ ...state, run: null }));
  return `<div class="ai-run-flow">${parts.join("")}</div>`;
}

function aiConversation(state) {
  const run = state.run;
  const history = state.messages.map((message, index) => {
    if (message.agent_run) {
      if (run && (message.run_id || message.agent_run.id) === run.id) return "";
      return aiRunFlow({ ...state, run: { ...message.agent_run, code: message.code }, readonly: true, runError: "" });
    }
    return aiMessage(message, index);
  }).join("");
  return `${history}${aiRunRequest(state)}${aiRunFlow(state)}`;
}

async function aiAcceptRun(identifier, run) {
  const state = aiSourceState(identifier);
  const previous = state.run;
  const epoch = state.runEpoch || 0;
  const stillCurrent = () => (state.runEpoch || 0) === epoch && state.run?.id === run?.id;
  state.run = run || null;
  state.runLoaded = true;
  state.runError = "";
  if (!run) return;
  const changed = !previous || previous.status !== run.status || previous.events?.length !== run.events?.length || previous.message !== run.message || previous.id !== run.id;
  state.runChanged = changed;
  if (changed && state.followTail !== false) state.scrollEnd = true;
  if (!aiRunActive(run) && state.finishedRun !== run.id) {
    state.finishedRun = run.id;
    try {
      const result = await api(`/api/sources/${encodeURIComponent(identifier)}/ai`);
      if (!stillCurrent()) return;
      state.messages = result.thread?.messages || state.messages;
      const catalog = await api("/api/catalog");
      if (!stillCurrent()) return;
      ui.catalog = catalog;
      if (ui.source?.id === identifier && !ui.dirty && !ui.modal) await loadView();
    } catch (error) {
      if (!stillCurrent()) return;
      state.runError = `任务已结束，但刷新结果失败：${error.message}`;
      state.finishedRun = null;
    }
  }
  if (run.status === "running") aiScheduleRunPoll(identifier);
}

function aiScheduleRunPoll(identifier) {
  const state = aiSourceState(identifier);
  if (state.runTimer) clearTimeout(state.runTimer);
  state.runTimer = setTimeout(() => { state.runTimer = null; aiLoadRun(identifier, true); }, 1000);
}

async function aiLoadRun(identifier, retry = false) {
  const state = aiSourceState(identifier);
  if (!ai.status?.agent_enabled || state.runLoading || (state.runLoaded && !retry)) return;
  state.runLoading = true;
  state.runError = "";
  const epoch = state.runEpoch || 0;
  try {
    const result = await api(`/api/sources/${encodeURIComponent(identifier)}/ai/agent`);
    if ((state.runEpoch || 0) === epoch) await aiAcceptRun(identifier, result.run);
  }
  catch (error) { if ((state.runEpoch || 0) === epoch) state.runError = error.message; }
  finally { state.runLoading = false; if (state.runChanged || state.runError) aiRefresh(identifier); }
}

async function aiEditParameters() {
  const identifier = ui.source?.id;
  if (!identifier) return;
  if (ui.dirty) throw new Error("请先保存当前草稿，再修改连接参数。");
  const metadata = await api(`/api/sources/${encodeURIComponent(identifier)}/parameters`);
  if (ui.source?.id !== identifier || ui.dirty) return;
  aiAgentParametersDialog(metadata);
}

function aiAgentParametersDialog(metadata = null) {
  const identifier = ui.source?.id;
  const run = aiSourceState(identifier).run;
  if (!metadata && run?.status !== "waiting_parameters") throw new Error("当前任务无需填写参数，请重新获取任务状态。");
  const entries = Object.entries(metadata?.parameters || run.parameters || {});
  const configuration = metadata?.configuration || ui.source.configuration || {};
  const fields = entries.map(([name, definition], index) => {
    const label = definition.label || name;
    const kind = definition.type || "string";
    const value = Object.hasOwn(configuration, name) ? configuration[name] : definition.default;
    const required = definition.required ? "required" : "";
    const control = kind === "boolean" ? `<select id="ai-agent-parameter-${index}" class="select" aria-label="${escapeHTML(label)}" ${required}><option value="" ${value == null ? "selected" : ""}>请选择</option><option value="true" ${value === true ? "selected" : ""}>是（true）</option><option value="false" ${value === false ? "selected" : ""}>否（false）</option></select>` : `<input id="ai-agent-parameter-${index}" class="input" aria-label="${escapeHTML(label)}" type="${kind === "secret" ? "password" : kind === "integer" ? "number" : "text"}" ${kind === "integer" ? 'step="1"' : ""} value="${escapeHTML(value ?? "")}" autocomplete="${kind === "secret" ? "new-password" : "off"}" ${required}>`;
    const editableControl = kind === "secret" ? `<div class="parameter-secret-control">${control}${button("显示", "ai-toggle-secret", "text", `data-input="ai-agent-parameter-${index}" aria-label="显示或隐藏${escapeHTML(label)}"`)}</div>` : control;
    return `<div class="field"><label for="ai-agent-parameter-${index}" class="${required}">${escapeHTML(label)}</label>${editableControl}<code class="source-parameter-key">${escapeHTML(name)}</code>${definition.description ? `<span class="help">${escapeHTML(definition.description)}</span>` : ""}</div>`;
  }).join("");
  const canResume = metadata && ["waiting_user", "waiting_parameters", "failed", "cancelled"].includes(metadata.run_status);
  const footer = metadata ? `${button("取消", "close-modal")}${entries.length ? button("保存参数", "ai-agent-submit-parameters") : ""}${canResume && entries.length ? button(metadata.run_status.startsWith("waiting") ? "保存并继续" : "保存并重试", "ai-parameters-resume", "primary") : ""}` : `${button("稍后填写", "close-modal")}${button("保存并继续", "ai-agent-submit-parameters", "primary")}`;
  dialog(metadata ? "连接参数" : "填写连接参数", `<p class="source-debug-parameter-intro">连接参数在数据源中统一维护，用于 API 试调和连接器调试。修改后需要重新调试并发布；发布后，所有关联同步表使用更新后的参数，创建同步表时无需重复填写。</p><div class="form-grid single">${entries.length ? fields : '<p class="source-parameter-empty">此连接器暂无需要填写的参数。数灵声明参数后，会在这里显示。</p>'}</div><p id="ai-agent-parameter-error" role="alert" class="source-debug-parameter-error" hidden></p>`, footer);
  ui.modal.type = "ai-agent-parameters";
  ui.modal.agent = { identifier, runId: metadata?.run_id || run?.id || null, entries, metadata };
}

async function aiAgentSubmitParameters(resume = false) {
  const metadata = ui.modal?.agent;
  if (!metadata || ui.modal.type !== "ai-agent-parameters" || metadata.pending) return;
  const errorElement = document.getElementById("ai-agent-parameter-error");
  errorElement.hidden = true;
  try {
    const state = aiSourceState(metadata.identifier);
    if (ui.source?.id !== metadata.identifier || (!metadata.metadata && (state.run?.id !== metadata.runId || state.run.status !== "waiting_parameters"))) throw new Error("当前任务已经变化，请关闭弹窗并重新获取任务。");
    const configuration = {};
    for (const [index, [name, definition]] of metadata.entries.entries()) {
      const input = document.getElementById(`ai-agent-parameter-${index}`);
      const raw = input.value;
      const kind = definition.type || "string";
      if (!raw || (["string", "secret"].includes(kind) && !raw.trim())) {
        if (definition.required) { input.focus(); throw new Error(`请填写${definition.label || name}。`); }
        continue;
      }
      let value = raw;
      if (kind === "integer") { value = Number(raw); if (!Number.isSafeInteger(value)) { input.focus(); throw new Error(`${definition.label || name}需要填写有效整数。`); } }
      if (kind === "boolean") { if (!["true", "false"].includes(raw)) throw new Error(`${definition.label || name}请选择是或否。`); value = raw === "true"; }
      configuration[name] = value;
    }
    metadata.pending = true;
    state.runEpoch = (state.runEpoch || 0) + 1;
    const result = metadata.metadata
      ? await api(`/api/sources/${encodeURIComponent(metadata.identifier)}/parameters`, { revision: metadata.metadata.revision, run_id: metadata.runId, configuration, resume })
      : await api(`/api/sources/${encodeURIComponent(metadata.identifier)}/ai/agent/response`, { run_id: metadata.runId, configuration });
    if (result.source && ui.source?.id === metadata.identifier) {
      ui.source = result.source;
      if (ui.draft) ui.draft.configurationText = JSON.stringify(result.source.configuration, null, 2);
      ui.parameterMetadata = null;
    }
    if (ui.modal?.agent === metadata) closeDialog();
    await aiAcceptRun(metadata.identifier, result.run);
    if (ui.route === "sources") render(); else aiRefresh(metadata.identifier);
    if (metadata.metadata) toast(resume ? "连接参数已保存，正在继续执行。" : "连接参数已保存，可继续调试；发布后用于关联同步表。");
  } catch (error) { if (ui.modal?.agent === metadata) { errorElement.textContent = error.message; errorElement.hidden = false; } else throw error; }
  finally { metadata.pending = false; }
}

function aiRefresh(identifier) {
  if (!aiVisible(identifier)) return;
  const log = document.getElementById("ai-message-log");
  const state = aiSourceState(identifier);
  if (state.composing) { state.refreshQueued = true; return; }
  if (log && !state.scrollEnd) state.scrollTop = log.scrollTop;
  const active = document.activeElement;
  const editing = active?.id === "ai-composer-input" ? { start: active.selectionStart, end: active.selectionEnd } : null;
  if (log?.querySelectorAll) {
    state.detailState ||= {};
    log.querySelectorAll("details[data-ai-detail]").forEach(item => { state.detailState[item.dataset.aiDetail] = item.open; });
  }
  render();
  const nextLog = document.getElementById("ai-message-log");
  if (nextLog?.querySelectorAll) nextLog.querySelectorAll("details[data-ai-detail]").forEach(item => {
    if (Object.hasOwn(state.detailState || {}, item.dataset.aiDetail)) item.open = state.detailState[item.dataset.aiDetail];
  });
  if (editing) {
    const input = document.getElementById("ai-composer-input");
    input?.focus({ preventScroll: true });
    input?.setSelectionRange?.(editing.start, editing.end);
  }
}

async function aiLoadStatus(retry = false) {
  if (ai.statusLoading || (ai.status && !retry)) return;
  ai.statusLoading = true;
  ai.statusError = "";
  try { ai.status = await api("/api/ai/status"); }
  catch (error) { ai.statusError = error.message; }
  finally {
    ai.statusLoading = false;
    if (ui.route === "agent") aiRefresh(ui.source?.id);
  }
}

async function aiLoadHistory(identifier, retry = false) {
  const state = aiSourceState(identifier);
  if (state.loading || (state.loaded && !retry) || state.pending) return;
  const epoch = state.runEpoch || 0;
  state.loading = true;
  state.historyError = "";
  try {
    const result = await api(`/api/sources/${encodeURIComponent(identifier)}/ai`);
    if ((state.runEpoch || 0) !== epoch) return;
    state.messages = result.thread?.messages || [];
    state.loaded = true;
    state.scrollEnd = true;
    state.followTail = true;
  } catch (error) { if ((state.runEpoch || 0) === epoch) state.historyError = error.message; }
  finally { state.loading = false; aiRefresh(identifier); }
}

function aiInlineText(paragraph) {
  // Match identifiers in plain text, never inside already-rendered HTML.
  const field = /(`[^`\n]+`|\b[a-zA-Z][a-zA-Z0-9_]*=(?:-?\d+|null|true|false)\b|\b[a-z][a-z\d]*(?:[A-Z][a-z\d]+)+\b|\b[a-z][a-z\d]*_[a-z][a-z\d_]*\b|\b[a-zA-Z]+\b(?=\s*[（(](?:大写|小写)字母))/g;
  const inline = text => text.split(field).map((piece, i) => {
    if (!(i % 2)) return escapeHTML(piece);
    return "<code>" + escapeHTML(piece.startsWith("`") ? piece.slice(1, -1) : piece) + "</code>";
  }).join("");
  return paragraph.split("\n").map(line => {
    const heading = /^###? (.+)$/.exec(line);
    const body = (heading ? heading[1] : line).split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/g).map((part, i) =>
      i % 2 && part.startsWith("**") ? "<strong>" + inline(part.slice(2, -2)) + "</strong>" : inline(part)
    ).join("");
    return heading ? '<strong class="ai-response-heading">' + body + '</strong>' : body;
  }).join("\n");
}

function aiUserText(content) {
  const text = String(content ?? "");
  const match = text.match(/^([^\n{\[]*?)(\{[\s\S]{48,}\}|\[[\s\S]{48,}\])([。.!！\s]*)$/);
  if (!match) return escapeHTML(text);
  try { JSON.parse(match[2]); } catch { return escapeHTML(text); }
  // Keep original number literals and whitespace. Prefer breaks after commas outside strings.
  const fields = [];
  let start = 0, quoted = false;
  const body = match[2];
  for (let i = 0; i < body.length; i++) {
    if (quoted && body[i] === "\\") { i++; continue; }
    if (body[i] === '"') quoted = !quoted;
    if (!quoted && body[i] === ",") {
      fields.push(body.slice(start, i + 1));
      start = i + 1;
    }
  }
  fields.push(body.slice(start));
  const code = fields.length > 80 || body.includes("\n") ? escapeHTML(body) :
    fields.map(field => '<span class="ai-json-pair">' + escapeHTML(field) + '</span>').join("<wbr>");
  return escapeHTML(match[1]) + '<code class="ai-user-json">' + code + escapeHTML(match[3]) + '</code>';
}

function aiMessageText(content) {
  return String(content || "").replace(/\r\n?/g, "\n").split(/(```[\s\S]*?```)/g).map(part => {
    if (part.startsWith("```")) return `<pre class="ai-text-code" tabindex="0">${escapeHTML(part.replace(/^```[^\n]*\n?/, "").replace(/```$/, ""))}</pre>`;
    const text = part.trim();
    if (!text) return "";
    const paragraphs = text.split(/\n[\t ]*\n(?:[\t ]*\n)*/)
      .filter((paragraph, index, all) => index === 0 || paragraph.trim() !== all[index - 1].trim())
      .map(paragraph => `<p class="ai-text-paragraph">${aiInlineText(paragraph)}</p>`);
    return `<div class="ai-message-text">${paragraphs.join("")}</div>`;
  }).join("");
}

function aiProposal(message, index) {
  if (!message.code) return "";
  const busy = ui.source.busy || ui.source.active_run || ui.sourceDebugging || ui.dependencyInstalling || aiRunActive(aiSourceState().run);
  const attributes = `data-index="${index}" ${busy ? "disabled" : ""}`;
  const applied = ui.draft?.code === message.code;
  return `<section class="ai-proposal"><div class="ai-proposal-title">${icon("code")}<strong>连接器代码方案</strong><span>${applied ? "已在当前草稿中" : "待应用"}</span></div><p>使用当前连接器 SDK。应用后进入草稿，调试成功后才可发布。</p><details><summary>查看完整代码 <span>${message.code.split("\n").length} 行 · Python</span></summary><pre class="ai-proposal-code" tabindex="0">${escapeHTML(message.code)}</pre></details><div class="ai-proposal-actions">${button(applied ? "在编辑器中查看" : "应用到编辑器", "ai-apply", "", attributes, "code")}${button("应用并调试", "ai-debug", "ai-primary", attributes, "play")}</div></section>`;
}

function aiMessage(message, index) {
  const run = aiSourceState().run;
  if (run && !aiRunActive(run) && index === aiSourceState().messages.length - 1 && message.role === "assistant" &&
      (message.run_id ? message.run_id === run.id : !run.timeline_version && message.content === run.message)) return "";
  const user = message.role === "user";
  return `<article class="ai-message ${user ? "ai-message-user" : "ai-message-assistant"}">${user ? "" : `<div class="ai-answer-mark">${aiMark()}</div>`}<div class="ai-message-content">${user ? `<div class="ai-user-bubble">${aiUserText(message.content)}</div>` : `<div class="ai-turn-heading"><span class="ai-speaker">数灵</span></div>${aiMessageText(message.content)}${aiProposal(message, index)}<div class="ai-answer-actions">${button("", "ai-copy", "icon-only", `data-index="${index}" aria-label="复制回答" title="复制回答"`, "copy")}<span>${message.created_at ? escapeHTML(dateTime(message.created_at)) : "数灵"}</span></div>`}</div></article>`;
}

function aiRunRequest(state) {
  const request = state.run?.initial_request || state.run?.request;
  if (!request || state.messages.some(message => message.role === "user" && message.run_id && message.run_id === state.run.id)) return "";
  // Legacy threads have no run IDs. Only the trailing turn can belong to the
  // current request; equal text in earlier turns is a legitimate new request.
  const tail = state.messages.at(-1);
  const previous = tail?.role === "assistant" && !aiRunActive(state.run) ? state.messages.at(-2) : tail;
  if (!state.run.timeline_version && !previous?.run_id && previous?.role === "user" &&
      (previous.content === request || previous.content.startsWith(request + "\n补充："))) return "";
  return aiMessage({ role: "user", content: request }, -1);
}

function aiComposer(state) {
  const configured = ai.status?.configured;
  const disabled = !configured || !state.loaded || state.loading || aiRunWorking(state) || Boolean(state.historyError);
  const context = ui.source ? "" : '<span class="ai-create-hint">发送需求即可创建新连接器</span>';
  return `<div class="ai-composer-area"><div class="ai-composer"><textarea id="ai-composer-input" aria-label="向数灵描述 API 接入需求" rows="3" maxlength="16000" placeholder="${state.run?.status === "waiting_parameters" ? "请先在上方填写连接参数，或停止任务…" : state.run?.status === "waiting_user" ? "回复上面的问题，数灵会继续当前任务…" : ui.source ? "描述要修改的内容，或粘贴接口文档…" : "描述你要接入的 API，或粘贴接口文档，从零生成连接器…"}">${escapeHTML(state.text)}</textarea><div class="ai-composer-toolbar">${context}<span class="spacer"></span><button type="button" class="ai-send" data-action="ai-send" aria-label="发送消息" title="发送（Enter）" ${disabled || !state.text.trim() ? "disabled" : ""}>${state.pending ? '<span class="spinner"></span>' : icon("arrow-up")}</button></div></div><div class="ai-composer-note"><span>Enter 发送 · Shift + Enter 换行</span><span>试调与调试会真实调用 API，完成后由你发布</span></div></div>`;
}

function aiWelcome() {
  const prompts = ui.source ? [["根据接口文档修改连接器", "请先说明完善当前连接器需要补充哪些 API 文档信息，再根据我提供的真实接口规则修改代码。", "file"], ["完善分页与增量同步", "请检查当前连接器的分页、增量断点和异常处理，并给出改进后的完整代码。", "refresh"], ["解释当前连接器", "请解释当前连接器的 Source、Table 和 HttpReader 的分工，以及每张表的同步方式。", "code"]] : [["从接口文档创建连接器", "我想从零创建一个新的 API 连接器。请先告诉我需要提供哪些接口文档信息，再帮我编写连接器。", "file"], ["生成公开天气 API 示例", "请从零创建一个公开天气 API 连接器，读取 Open-Meteo 的上海当前温度和湿度，不需要认证。使用真实接口、全量表和稳定主键，生成符合本平台 SDK 的完整代码。", "code"], ["梳理认证、分页和增量需求", "我想接入一个新的业务 API。请引导我补充认证、分页、表结构和增量取数的信息，然后从零编写连接器。", "refresh"]];
  return `<div class="ai-welcome"><div class="ai-welcome-heading"><h1>${ui.source ? "想如何完善这个连接器？" : "从零创建 API 连接器"}</h1><p>${ui.source ? "描述需要修改的内容，或新建一个连接器。" : "描述你要接入的接口，或粘贴文档，我来编写代码。"}</p></div><div class="ai-suggestions">${prompts.map(([label, prompt, glyph]) => `<button type="button" data-action="ai-suggestion" data-prompt="${escapeHTML(prompt)}">${icon(glyph)}<span>${label}</span>${icon("arrow-right")}</button>`).join("")}</div></div>`;
}

function aiCreateSourceDialog() {
  dialog("新建 API 连接器", `<div class="form-grid single">${field("数据源名称", '<input id="new-source-name" class="input" aria-label="新数据源名称" placeholder="例如：业务系统 API" maxlength="120">')}${field("描述", '<input id="new-source-description" class="input" aria-label="新数据源描述" placeholder="可选" maxlength="2000">')}<input id="new-source-template" type="hidden" value="blank">${notice("从空白 SDK 骨架开始，创建后与数灵对话编写 API 读取逻辑。")}</div>`, `${button("取消", "close-modal")}${button("创建并与数灵对话", "create-source", "primary")}`);
  ui.modal.type = "ai-create-source";
}

function agentPage() {
  const source = ui.source;
  const state = aiSourceState();
  const sources = ui.catalog.sources.filter(item => item.name.toLowerCase().includes(ai.search.toLowerCase()));
  const hasMessages = state.messages.length || state.pending || state.run || state.runError;
  const configurationNotice = ai.statusError ? `<div class="ai-service-notice error" role="alert">${icon("warning")}<span>无法读取 AI 服务状态：${escapeHTML(ai.statusError)}</span>${button("重试", "ai-status-retry", "text")}</div>` : ai.status && !ai.status.configured ? `<div class="ai-service-notice" role="status">${icon("info")}<span>AI 服务尚未配置。请在启动 Demo 的服务端设置模型服务地址、模型和 API Key 后重启。</span>${button("检查配置", "ai-status-retry", "text")}</div>` : "";
  const historyNotice = state.historyError ? `<div class="ai-service-notice error" role="alert">${icon("warning")}<span>对话记录加载失败：${escapeHTML(state.historyError)}</span>${button("重试", "ai-history-retry", "text")}</div>` : "";
  const editorControls = source ? `${button("连接参数", "ai-edit-parameters", "", state.pending || state.run?.status === "running" ? 'disabled title="执行过程中请先停止任务再修改参数"' : "", "edit")}${button("打开连接器", "ai-editor", "ai-editor-link", "", "code")}<select id="ai-source-select" aria-label="当前连接器">${ui.catalog.sources.map(item => `<option value="${escapeHTML(item.id)}" ${item.id === source.id ? "selected" : ""}>${escapeHTML(item.name)}</option>`).join("")}</select>` : "";
  const resetButton = source && (state.messages.length || state.run || state.historyError) ? button("清空当前对话", "ai-reset", "text ai-reset-thread", state.pending || state.loading || aiRunActive(state.run) ? "disabled" : "") : "";
  main.innerHTML = `<section class="ai-workspace ${ai.sidebarOpen ? "ai-sidebar-open" : ""}"><aside class="ai-sidebar" aria-label="连接器对话列表"><div class="ai-sidebar-heading"><strong>数灵</strong><span class="ai-beta">Beta</span><span class="spacer"></span>${button("", "ai-sidebar", "icon-only", 'aria-label="收起对话列表" title="收起对话列表"', "panel")}</div>${button("新建连接器", "ai-start-new", "ai-new-thread", "", "plus")}<div class="ai-history-search">${icon("search")}<input id="ai-history-search" aria-label="搜索连接器对话" placeholder="搜索对话" value="${escapeHTML(ai.search)}"></div><div class="ai-sidebar-group">连接器对话</div><div class="ai-thread-list">${sources.map(item => `<button type="button" class="ai-thread-item ${source?.id === item.id ? "active" : ""}" data-action="ai-select-source" data-id="${escapeHTML(item.id)}" title="${escapeHTML(item.name)}">${icon("file")}<span>${escapeHTML(item.name)}</span>${(ai.sources.get(item.id)?.pending || aiRunActive(ai.sources.get(item.id)?.run)) ? '<span class="ai-running-dot" aria-label="正在生成"></span>' : ""}</button>`).join("")}${!sources.length ? '<p class="ai-list-empty">暂无匹配的连接器对话</p>' : ""}</div>${resetButton}<div class="ai-sidebar-footer">对话按连接器保存，刷新后可继续。</div></aside><button class="ai-sidebar-scrim" data-action="ai-sidebar" aria-label="关闭对话列表"></button><section class="ai-conversation ${hasMessages ? "has-messages" : "is-welcome"}" aria-label="数灵对话"><header class="ai-conversation-header">${button("", "ai-sidebar", "icon-only ai-open-sidebar", 'aria-label="展开对话列表" title="展开对话列表"', "panel")}<strong>${escapeHTML(source ? `${source.name} · 连接器助手` : "数灵 · 新建连接器")}</strong><span class="spacer"></span>${editorControls}${button("新建连接器", "ai-start-new", "ai-primary ai-create-entry", "", "plus")}</header>${configurationNotice}${historyNotice}<div id="ai-message-log" class="ai-message-log ${hasMessages ? "" : "ai-empty-log"}" role="log" aria-live="polite" aria-relevant="additions">${state.loading ? '<div class="ai-history-loading" role="status"><span class="spinner"></span>正在加载对话…</div>' : hasMessages ? `<div class="ai-message-axis">${aiConversation(state)}${state.pending && state.requestText ? `${aiMessage({ role: "user", content: state.requestText }, -1)}<div class="ai-thinking" role="status">${aiMark()}<span class="spinner"></span><span>${source ? "正在分析接口与连接器，整理方案…" : "正在创建新连接器…"}</span></div>` : ""}</div>` : aiWelcome()}</div>${state.error ? `<div class="ai-request-error" role="alert">${icon("warning")}<span>${escapeHTML(state.error)}</span>${button("重试发送", "ai-retry", "text", state.pending ? "disabled" : "")}</div>` : ""}${aiComposer(state)}<div class="ai-model-label">${ai.status?.configured ? `${escapeHTML(ai.status.model || "AI 模型")} · ` : ""}${source ? "数灵会结合当前连接器代码回答" : "从零生成连接器，生成后可继续修改和调试"}</div></section></section>`;
  const log = document.getElementById("ai-message-log");
  log.scrollTop = state.scrollEnd ? log.scrollHeight : state.scrollTop;
  state.scrollEnd = false;
  log.addEventListener("scroll", () => { state.scrollTop = log.scrollTop; state.followTail = log.scrollHeight - log.clientHeight - log.scrollTop < 80; });
  if (!ai.status && !ai.statusLoading && !ai.statusError) queueMicrotask(() => aiLoadStatus());
  if (source && !state.loaded && !state.loading && !state.historyError) queueMicrotask(() => aiLoadHistory(source.id));
  if (source && ai.status?.agent_enabled && !state.runLoaded && !state.runLoading && !state.runError && !state.pending) queueMicrotask(() => aiLoadRun(source.id));
}

async function aiSend(retry = false) {
  let source = ui.source;
  let identifier = source?.id;
  const state = aiSourceState(identifier);
  if (state.loading || aiRunWorking(state)) return;
  if (!ai.status?.configured) throw new Error("请先在服务端配置 AI 模型服务。");
  if (!state.loaded || state.historyError) throw new Error("请先重新加载对话记录。");
  const text = retry ? state.failedText : state.text.trim();
  if (!text) return;
  if (text.length > 16000) throw new Error("消息不能超过 16,000 字符，请分次粘贴接口文档。");
  let code = source ? ui.draft.code : "";
  if (code.length > 200000) throw new Error("当前连接器代码超过 200,000 字符，无法发送给模型。");
  const startingHash = location.hash;
  const startingVersion = ui.version;
  const remainingText = retry && state.text.trim() !== text ? state.text : "";
  state.pending = true;
  state.requestText = text;
  state.failedText = "";
  state.error = "";
  state.text = remainingText;
  state.scrollEnd = true;
  aiRefresh(identifier);
  document.getElementById("ai-composer-input")?.focus({ preventScroll: true });
  try {
    if (source && ai.status.agent_enabled && state.run?.status !== "waiting_user" && ui.dirty) {
      const sourceId = identifier;
      await saveSource(false);
      if (ui.source?.id !== sourceId || ui.dirty) throw new Error("连接器草稿已变化，请返回原连接器确认后重新发送。");
      code = ui.draft.code;
    }
    if (!source) {
      const names = new Set(ui.catalog.sources.map(item => item.name));
      let number = 1;
      while (names.has(`AI 连接器 ${number}`)) number += 1;
      source = await api("/api/sources", { name: `AI 连接器 ${number}`, template: "blank" });
      identifier = source.id;
      code = source.code;
      ai.sources.set(identifier, state);
      if (ai.sources.get(undefined) === state) ai.sources.delete(undefined);
      if (!ui.catalog.sources.some(item => item.id === identifier)) ui.catalog.sources.push(source);
      if (ui.route === "agent" && !ui.source && location.hash === startingHash && ui.version === startingVersion) {
        await navigate(`#agent/${identifier}`);
        if (location.hash === `#agent/${identifier}`) await loadView();
      } else aiRefresh(undefined);
    }
    if (ai.status.agent_enabled) {
      const continuing = state.run?.status === "waiting_user";
      state.runEpoch = (state.runEpoch || 0) + 1;
      const result = await api(`/api/sources/${encodeURIComponent(identifier)}/ai/agent${continuing ? "/response" : ""}`, continuing ? { run_id: state.run.id, message: text } : { message: text, code });
      state.requestText = "";
      if (!continuing) state.messages = [...state.messages, { role: "user", run_id: result.run?.id, content: result.run?.initial_request || text }];
      await aiAcceptRun(identifier, result.run);
    } else {
      const result = await api(`/api/sources/${encodeURIComponent(identifier)}/ai/messages`, { message: text, code });
      state.messages = result.thread?.messages || [...state.messages, { role: "user", content: text }, result.assistant].filter(Boolean);
    }
    state.scrollEnd = true;
  } catch (error) {
    state.error = error.message;
    state.failedText = text;
    if (!state.text) state.text = text;
  } finally { state.pending = false; state.requestText = ""; aiRefresh(identifier); }
}

async function aiCodeHash(code) {
  if (!globalThis.crypto?.subtle) return null;
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(code));
  return Array.from(new Uint8Array(digest), value => value.toString(16).padStart(2, "0")).join("");
}

async function aiApplyProposal(index, debug) {
  const sourceId = ui.source?.id;
  const proposal = aiSourceState(sourceId).messages[index];
  if (!proposal?.code) throw new Error("此回答没有可应用的代码方案。");
  if (aiRunActive(aiSourceState(sourceId).run)) throw new Error("请先等待或停止数灵当前的开发任务。");
  const currentCode = ui.draft.code;
  const hash = await aiCodeHash(currentCode);
  const apply = async () => {
    if (ui.source?.id !== sourceId || ui.draft.code !== currentCode) throw new Error("编辑器草稿已再次变化，请重新选择代码方案。");
    if (ui.source.busy || ui.source.active_run || ui.sourceDebugging || ui.dependencyInstalling) throw new Error("请等待当前运行或依赖安装完成。");
    if (ui.draft.code !== proposal.code) {
      ui.draft.code = proposal.code;
      markDirty();
    }
    ui.sourceTab = "code";
    await navigate(`#sources/${sourceId}`);
    await loadView();
    if (ui.source?.id !== sourceId || location.hash !== `#sources/${sourceId}`) return;
    if (debug) await debugSource();
    else toast("代码方案已应用到编辑器草稿。检查后调试，成功后再发布。");
  };
  if (currentCode === proposal.code || (hash && hash === proposal.base_code_hash)) return apply();
  dialog("核对代码变更", `<p class="confirm-message">编辑器代码与生成此方案时的代码不同。请核对两个版本；应用会替换当前草稿。</p><div class="ai-code-comparison"><section><strong>当前编辑器草稿</strong><pre tabindex="0">${escapeHTML(currentCode)}</pre></section><section><strong>数灵生成的方案</strong><pre tabindex="0">${escapeHTML(proposal.code)}</pre></section></div>`, `${button("保留当前草稿", "close-modal")}${button(debug ? "替换草稿并调试" : "替换当前草稿", "confirm", "primary")}`, true);
  ui.modal.confirm = apply;
}

async function aiAction(name, element) {
  const state = aiSourceState();
  if (name === "ai-open") return navigate(`#agent/${ui.source.id}`);
  if (name === "ai-sidebar") { ai.sidebarOpen = !ai.sidebarOpen; render(); return; }
  if (name === "ai-select-source") return navigate(`#agent/${element.dataset.id}`);
  if (name === "ai-editor") { ui.sourceTab = "code"; return navigate(`#sources/${ui.source.id}`); }
  if (name === "ai-create-source" || name === "ai-start-new" || name === "ai-new") {
    ai.sidebarOpen = !ai.narrow;
    if (!ui.source) { document.getElementById("ai-composer-input")?.focus(); return; }
    return navigate("#agent");
  }
  if (name === "ai-status-retry") return aiLoadStatus(true);
  if (name === "ai-history-retry") return aiLoadHistory(ui.source.id, true);
  if (name === "ai-agent-retry") return aiLoadRun(ui.source.id, true);
  if (name === "ai-task-resume") {
    if (!state.run || state.pending || aiRunWorking(state)) return;
    state.text = state.run.status === "waiting_user" ? "继续按之前确认的需求执行" : `继续上一次需求：\n${state.run.request || "请根据之前的接口文档继续创建连接器"}`;
    return aiSend();
  }
  if (name === "ai-agent-parameters" || name === "ai-edit-parameters") return aiEditParameters();
  if (name === "ai-parameters-resume") return aiAgentSubmitParameters(true);
  if (name === "ai-toggle-secret") { const input = document.getElementById(element.dataset.input); if (input) { input.type = input.type === "password" ? "text" : "password"; element.textContent = input.type === "password" ? "显示" : "隐藏"; } return; }
  if (name === "ai-agent-submit-parameters") return aiAgentSubmitParameters();
  if (name === "ai-agent-cancel") {
    if (!aiRunActive(state.run) || state.pending) return;
    const identifier = ui.source.id;
    state.pending = true;
    state.runEpoch = (state.runEpoch || 0) + 1;
    try { await aiAcceptRun(identifier, (await api(`/api/sources/${encodeURIComponent(identifier)}/ai/agent/cancel`, { run_id: state.run.id })).run); }
    finally { state.pending = false; aiRefresh(identifier); }
    return;
  }
  if (name === "ai-send") return aiSend();
  if (name === "ai-retry") return aiSend(true);
  if (name === "ai-suggestion") {
    state.text = element.dataset.prompt;
    const input = document.getElementById("ai-composer-input");
    input.value = state.text;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.focus();
    return;
  }
  if (name === "ai-copy") {
    if (!navigator.clipboard?.writeText) throw new Error("当前浏览器不支持自动复制，请选择回答内容复制。");
    await navigator.clipboard.writeText(state.messages[Number(element.dataset.index)].content);
    toast("回答已复制。");
    return;
  }
  if (name === "ai-apply" || name === "ai-debug") return aiApplyProposal(Number(element.dataset.index), name === "ai-debug");
  if (name === "ai-reset") {
    if (!ui.source || state.pending || state.loading || aiRunActive(state.run) || (!state.loaded && !state.historyError)) return;
    if (!state.messages.length && !state.run && !state.historyError) { document.getElementById("ai-composer-input")?.focus(); return; }
    const identifier = ui.source.id;
    confirmDialog("清空当前对话", "将清空此连接器的当前对话记录，连接器代码和草稿保持不变。", "清空对话", async () => {
      const result = await api(`/api/sources/${encodeURIComponent(identifier)}/ai/reset`, {});
      const current = aiSourceState(identifier);
      if (current.runTimer) clearTimeout(current.runTimer);
      Object.assign(current, {
        messages: result.thread?.messages || [], run: null, runLoaded: true, loaded: true,
        runEpoch: (current.runEpoch || 0) + 1, runTimer: null, runError: "", finishedRun: null,
        error: "", historyError: "", failedText: "", requestText: "", text: "", detailState: {},
        scrollEnd: true, followTail: true, scrollTop: 0, runChanged: false,
      });
      if (aiVisible(identifier)) render();
    });
  }
}

document.addEventListener("toggle", event => {
  const key = event.target.dataset?.aiDetail;
  if (key) { const state = aiSourceState(); state.detailState ||= {}; state.detailState[key] = event.target.open; }
}, true);

document.addEventListener("input", event => {
  if (event.target.id === "ai-composer-input") {
    const state = aiSourceState();
    state.text = event.target.value;
    const send = document.querySelector('[data-action="ai-send"]');
    if (send) send.disabled = !state.text.trim() || aiRunWorking(state) || state.loading || !state.loaded || Boolean(state.historyError) || !ai.status?.configured;
  }
  if (event.target.id === "ai-history-search") {
    ai.search = event.target.value;
    if (!event.isComposing) render();
  }
});

document.addEventListener("compositionstart", event => {
  if (event.target.id === "ai-composer-input") aiSourceState().composing = true;
});

document.addEventListener("compositionend", event => {
  if (event.target.id === "ai-composer-input") {
    const state = aiSourceState(); state.composing = false;
    if (state.refreshQueued) { state.refreshQueued = false; aiRefresh(ui.source?.id); }
  }
  if (event.target.id === "ai-history-search") event.target.dispatchEvent(new Event("input", { bubbles: true }));
});

document.addEventListener("change", event => {
  if (event.target.id === "ai-source-select") {
    const identifier = event.target.value;
    event.target.value = ui.source.id;
    const caption = event.target.closest(".fdc-select")?.querySelector(".fdc-select-caption");
    if (caption) caption.textContent = ui.source.name;
    navigate(`#agent/${identifier}`).catch(error => toast(error.message, true));
  }
});

document.addEventListener("keydown", event => {
  if (event.target.id === "ai-composer-input" && event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    aiSend().catch(error => toast(error.message, true));
  }
  if (event.key === "Escape" && ui.route === "agent" && ai.sidebarOpen && !ui.modal) {
    ai.sidebarOpen = false;
    render();
  }
});

window.addEventListener("resize", () => {
  const narrow = window.innerWidth <= 1050;
  if (narrow === ai.narrow) return;
  ai.narrow = narrow;
  ai.sidebarOpen = !narrow;
  if (ui.route === "agent") render();
});
