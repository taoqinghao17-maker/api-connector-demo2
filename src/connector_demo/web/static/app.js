"use strict";

const ui = {
  catalog: { sources: [], sync_tables: [], active_runs: [] },
  route: "preparation", source: null, table: null, data: null, runs: [],
  sourceTab: "code", tableTab: "info", infoTab: "data", schemaTable: null,
  draft: null, dirty: false, search: "", treeSearch: "", run: null,
  modal: null, pending: false, version: 0, timer: null, draftVersion: 0,
  currentHash: location.hash,
};
const main = document.getElementById("main");
const modalRoot = document.getElementById("modal-root");
const escapeHTML = value => String(value ?? "").replace(/[&<>"']/g, character => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[character]);
const pretty = value => JSON.stringify(value, null, 2);
const icon = name => `<svg class="icon" aria-hidden="true"><use href="#icon-${name}"></use></svg>`;
const button = (label, action, style = "", attributes = "", glyph = "") => `<button type="button" class="btn ${style}" data-action="${action}" ${attributes}>${glyph ? icon(glyph) : ""}${escapeHTML(label)}</button>`;
const dateTime = value => value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "—";
const shortId = value => value ? value.slice(0, 8) : "—";
const statusClass = value => ({ succeeded: "success", failed: "failed", running: "running", not_run: "pending" })[value] || "pending";
const statusText = value => ({ succeeded: "成功", failed: "失败", running: "运行中", not_run: "未运行" })[value] || "未运行";
const status = value => `<span class="status ${statusClass(value)}">${statusText(value)}</span>`;
const notice = (message, kind = "") => `<div class="notice ${kind}">${icon(kind === "warning" || kind === "error" ? "warning" : "info")}<p>${escapeHTML(message)}</p></div>`;
const empty = (title, description, controls = "") => `<div class="empty">${icon("table")}<h3>${escapeHTML(title)}</h3><p>${escapeHTML(description)}</p>${controls}</div>`;
const tabs = (items, selected, action) => `<div class="tabs" role="tablist">${items.map(([value, label]) => `<button type="button" class="tab ${selected === value ? "active" : ""}" role="tab" aria-selected="${selected === value}" data-action="${action}" data-value="${value}">${label}</button>`).join("")}</div>`;
const field = (label, control, hint = "") => `<div class="field"><label>${escapeHTML(label)}</label>${control}${hint ? `<span class="help">${escapeHTML(hint)}</span>` : ""}</div>`;

async function api(path, payload) {
  const response = await fetch(path, payload === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-Connector-Demo": "local-ui" },
    body: JSON.stringify(payload),
  });
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error || `请求失败（${response.status}）`);
    error.log = result.log || "";
    throw error;
  }
  return result;
}

function toast(message, error = false) {
  const item = document.createElement("div");
  item.className = `toast ${error ? "error" : ""}`;
  item.setAttribute("role", error ? "alert" : "status");
  item.innerHTML = `${icon(error ? "warning" : "check")}<span>${escapeHTML(message)}</span>`;
  document.getElementById("toast-root").append(item);
  setTimeout(() => item.remove(), error ? 9000 : 4500);
}

function dataGrid(columns, rows, emptyText = "暂无数据") {
  if (!columns.length) return empty(emptyText, "调试连接器后，这里会显示声明的字段。");
  return `<div class="table-wrap"><table class="data-table"><thead><tr>${columns.map(column => `<th>${escapeHTML(column)}</th>`).join("")}</tr></thead><tbody>${rows.length ? rows.map(row => `<tr>${row.map(value => `<td${String(value).length > 80 ? ' class="wrap"' : ""}>${value === null ? '<span class="muted">NULL</span>' : escapeHTML(typeof value === "object" ? JSON.stringify(value) : value)}</td>`).join("")}</tr>`).join("") : `<tr><td colspan="${columns.length}" class="muted">${escapeHTML(emptyText)}</td></tr>`}</tbody></table></div>`;
}

function schemaGrid(schema) {
  if (!schema) return empty("尚无字段结构", "在代码页调试连接器，查看 Table 定义和输出记录。");
  const rows = Object.entries(schema.columns).map(([name, type]) => [name, type, schema.primary_key.includes(name) ? "主键" : "—"]);
  return dataGrid(["字段名称", "字段类型", "主键"], rows);
}

function editor(code) {
  return `<div class="code-editor"><div class="editor-toolbar"><span class="file-label">${icon("code")}connector.py</span><span>Python · Tab 缩进 · Ctrl / ⌘ + S 保存</span></div><div class="editor-body"><div class="line-numbers" aria-hidden="true">${code.split("\n").map((_, index) => index + 1).join("\n")}</div><textarea id="source-code" class="code-input" aria-label="连接器 Python 代码" spellcheck="false" autocapitalize="off" autocomplete="off" wrap="off">${escapeHTML(code)}</textarea></div></div>`;
}

function sourceCodePanel() {
  return sourceDevelopmentPanel();
}

function sourceConfigPanel() {
  const source = ui.source;
  return `<div class="form-grid source-config-form">${field("数据源名称", `<input class="input" id="source-name" aria-label="数据源名称" maxlength="120" value="${escapeHTML(ui.draft.name)}">`)}${field("写入批次大小", `<input class="input" id="source-batch" aria-label="写入批次大小" type="number" min="1" max="10000" value="${ui.draft.batch_size}">`, "限制 SQLite 每批提交的记录数，不决定 API 分页大小。")}
    <div class="field full"><label for="source-description">描述</label><input class="input" id="source-description" value="${escapeHTML(ui.draft.description)}" maxlength="2000"></div>
    <div class="field full source-parameter-information">${sourceParameterInformation()}</div></div>
    ${source.demo?.base_url ? `<div class="section demo-controls"><h3 class="section-title">内置 API 实验</h3><p class="section-description">在本地项目 API 上验证增量和失败恢复；自定义外部地址不支持“修改演示数据”。</p><div class="actions">${button("修改演示数据", "mutate-source", "", `data-id="${source.id}"`, "edit")}${button(source.demo.failure ? "恢复 API" : "模拟 API 故障", "failure-source", source.demo.failure ? "primary" : "", `data-id="${source.id}" data-enabled="${!source.demo.failure}"`, "warning")}<span class="muted small-text">${source.demo.failure ? "p2 第 2 页返回 HTTP 503" : `已模拟 ${source.demo.mutation} 次数据变更`}</span></div></div>` : ""}`;
}

function metric(label, value, unit = "") {
  return `<div class="metric"><div class="label">${escapeHTML(label)}</div><div class="value">${escapeHTML(value)}${unit ? `<span class="unit">${unit}</span>` : ""}</div></div>`;
}

function duration(run) {
  if (!run.finished_at) return "执行中";
  return `${Math.max(0, (new Date(run.finished_at) - new Date(run.started_at)) / 1000).toFixed(2)} 秒`;
}

function render() {
  document.body.classList.toggle("sources-workspace", ui.route === "sources");
  document.body.classList.toggle("agent-workspace", ui.route === "agent");
  const focused = main.contains(document.activeElement) ? document.activeElement : null;
  const selection = focused?.id ? { id: focused.id, start: focused.selectionStart, end: focused.selectionEnd, scroll: focused.scrollTop } : null;
  document.querySelectorAll("[data-route]").forEach(element => {
    const active = element.dataset.route === ui.route;
    element.classList.toggle("active", active);
    if (active) element.setAttribute("aria-current", "page");
    else element.removeAttribute("aria-current");
  });
  if (ui.route === "sources") ui.source ? sourcePage() : sourcesPage();
  else if (ui.route === "agent") agentPage();
  else preparationPage();
  const replacement = selection && document.getElementById(selection.id);
  if (replacement) {
    replacement.focus({ preventScroll: true });
    if (typeof selection.start === "number" && typeof replacement.setSelectionRange === "function") replacement.setSelectionRange(selection.start, selection.end);
    replacement.scrollTop = selection.scroll;
  }
}

async function loadView(prefetchedCatalog) {
  const version = ++ui.version;
  const [route, identifier] = location.hash.slice(1).split("/");
  const catalog = prefetchedCatalog ?? await api("/api/catalog");
  if (version !== ui.version) return;
  ui.catalog = catalog;
  ui.route = route === "sources" || route === "agent" ? route : "preparation";
  if (ui.route === "sources" || ui.route === "agent") {
    const sourceId = identifier || null;
    if (sourceId) {
      const source = await api(`/api/sources/${encodeURIComponent(sourceId)}`);
      if (version !== ui.version) return;
      if (ui.source?.id !== source.id || !ui.dirty) {
        ui.draft = { code: source.code, configurationText: pretty(source.configuration), name: source.name, description: source.description, batch_size: source.batch_size };
        ui.dirty = false;
        ui.source = source;
      } else {
        // Keep the revision the editor loaded, even if another tab has saved a newer draft.
        ui.source.active_run = source.active_run;
        ui.source.busy = source.busy;
      }
    } else {
      ui.source = null;
      ui.draft = null;
      ui.dirty = false;
    }
  } else {
    const selected = catalog.sync_tables.find(table => table.id === identifier) || (!ui.blankWorkbench ? catalog.sync_tables[0] : null);
    if (selected) {
      const [table, data, history] = await Promise.all([
        api(`/api/sync-tables/${selected.id}`), api(`/api/sync-tables/${selected.id}/data`), api(`/api/sync-tables/${selected.id}/runs`),
      ]);
      if (version !== ui.version) return;
      ui.table = table; ui.data = data; ui.runs = history.runs;
    } else { ui.table = null; ui.data = null; ui.runs = []; }
  }
  render(); schedulePoll();
}

async function navigate(hash) {
  if (ui.dirty && !keepsSourceDraft(hash)) {
    confirmDialog("离开连接器编辑", "这份连接器有未保存的代码或参数。离开会丢弃这些更改。", "丢弃并离开", async () => { ui.dirty = false; await navigate(hash); });
    return;
  }
  if (location.hash === hash) await loadView();
  else location.hash = hash;
}

function keepsSourceDraft(hash) {
  const [route, identifier] = hash.slice(1).split("/");
  return Boolean(ui.source && ["sources", "agent"].includes(route) && identifier === ui.source.id);
}

function markDirty() {
  const invalidateDebug = !ui.dirty && ui.source?.debug;
  ui.dirty = true;
  if (invalidateDebug && document.querySelector(".source-debug-panel")) refreshDebugPanel();
  ui.draftVersion += 1;
  const indicator = document.getElementById("save-indicator");
  if (indicator) indicator.textContent = "有未保存更改";
  const publish = document.querySelector('[data-action="publish-source"]');
  if (publish) { publish.disabled = true; publish.title = "当前草稿已有修改，请重新调试后发布"; }
  document.querySelectorAll(".source-publication-badge").forEach(element => { element.textContent = ui.source?.published ? "有未发布修改" : "草稿"; });
}

function bindCodeEditor() {
  const input = document.getElementById("source-code");
  if (!input) return;
  const numbers = input.previousElementSibling;
  input.addEventListener("input", () => {
    ui.draft.code = input.value;
    numbers.textContent = input.value.split("\n").map((_, index) => index + 1).join("\n");
    markDirty();
  });
  input.addEventListener("scroll", () => { numbers.scrollTop = input.scrollTop; });
  input.addEventListener("keydown", event => {
    if (event.key === "Tab") {
      event.preventDefault(); input.setRangeText("    ", input.selectionStart, input.selectionEnd, "end");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }
  });
}

async function saveSource(announce = true) {
  if (ui.parameterMetadata?.sourceId === ui.source.id && ui.parameterMetadata.loading) await ui.parameterMetadata.promise;
  const version = ui.draftVersion;
  const sourceId = ui.source.id;
  const snapshot = { ...ui.draft };
  let configuration;
  try { configuration = JSON.parse(snapshot.configurationText); }
  catch (error) { throw new Error(`连接参数不是合法 JSON：${error.message}`); }
  const source = await api(`/api/sources/${ui.source.id}`, {
    expected_revision: ui.source.revision,
    name: snapshot.name, description: snapshot.description, code: snapshot.code,
    configuration, selected_tables: snapshot.selected_tables || ui.source.selected_tables, batch_size: Number(snapshot.batch_size),
  });
  if (ui.source?.id !== sourceId || source.id !== sourceId) return;
  ui.source = source; ui.dirty = version !== ui.draftVersion;
  if (announce) toast(ui.dirty ? "此前提交的内容已保存。保存期间的新编辑仍在草稿中，请再次保存。" : "草稿已保存，调试成功后可发布供同步表使用。");
  await loadView();
}

function dialog(title, body, footer, wide = false) {
  const previous = ui.modal?.previous || document.activeElement;
  ui.modal = { previous };
  document.getElementById("app").inert = true;
  modalRoot.innerHTML = `<div class="dialog-backdrop"><section class="dialog ${wide ? "wide" : ""}" role="dialog" aria-modal="true" aria-labelledby="dialog-title" tabindex="-1"><div class="dialog-header"><h2 id="dialog-title">${escapeHTML(title)}</h2>${button("", "close-modal", "ghost icon-only", 'aria-label="关闭"', "close")}</div><div class="dialog-body">${body}</div><div class="dialog-footer">${footer}</div></section></div>`;
  const target = modalRoot.querySelector("input, select, textarea") || modalRoot.querySelector(".dialog");
  target.focus();
}

function closeDialog() {
  const previous = ui.modal?.previous;
  if (ui.modal?.type === "table-create") ui.creation = null;
  ui.modal = null; ui.run = null; modalRoot.replaceChildren();
  document.getElementById("app").inert = false;
  if (previous?.isConnected) previous.focus();
}

function confirmDialog(title, message, label, confirm) {
  dialog(title, `<p class="confirm-message">${escapeHTML(message)}</p>`, `${button("取消", "close-modal")}${button(label, "confirm", "primary")}`);
  ui.modal.confirm = confirm;
}

function runDialog() {
  const run = ui.run;
  const summary = run.summary || {};
  const log = run.logs || (run.status === "running" ? "正在启动连接器进程，等待日志…" : "本次运行没有额外日志。");
  const body = `<div class="run-heading">${status(run.status)}<span class="muted">${escapeHTML(run.table_name)} · ${shortId(run.id)} · 版本 ${shortId(run.revision)}</span><span class="spacer"></span><span class="muted">${duration(run)}</span></div>${run.error ? notice(run.error, "error") : ""}<div class="metrics">${metric("已提交记录", summary.records_submitted ?? "—")}${metric("已写入记录", summary.records_committed ?? "—")}${metric("已确认断点", summary.checkpoints_confirmed ?? run.checkpoints.length)}${metric("断点覆盖记录", summary.records_checkpointed ?? run.checkpoints.at(-1)?.records_committed ?? 0)}</div><section class="section"><h3 class="section-title">执行日志</h3><pre class="run-log ${run.status === "failed" ? "error" : ""}">${escapeHTML(log)}</pre></section><section class="section"><h3 class="section-title">写入确认与断点</h3>${run.checkpoints.length ? dataGrid(["断点", "累计确认操作", "状态", "确认时间"], run.checkpoints.map(checkpoint => [checkpoint.checkpoint_id, checkpoint.records_committed, checkpoint.state_json, dateTime(checkpoint.confirmed_at)])) : '<p class="muted small-text">还没有已确认的断点。</p>'}</section>`;
  if (ui.modal?.type === "run") {
    const panel = modalRoot.querySelector(".dialog-body");
    if (ui.modal.body === body) return;
    const position = panel.scrollTop;
    const logPanel = panel.querySelector(".run-log");
    const follow = !logPanel || logPanel.scrollHeight - logPanel.scrollTop - logPanel.clientHeight < 8;
    panel.innerHTML = body;
    const nextLog = panel.querySelector(".run-log");
    if (nextLog) nextLog.scrollTop = follow ? nextLog.scrollHeight : logPanel.scrollTop;
    panel.scrollTop = position;
  } else {
    dialog("运行详情", body, `${button("关闭", "close-modal")}`, true);
    ui.modal.type = "run";
    modalRoot.querySelector(".dialog-backdrop")?.classList.add("run-drawer-backdrop");
    modalRoot.querySelector(".dialog")?.classList.add("run-drawer");
  }
  ui.modal.body = body;
}

function schedulePoll() {
  clearTimeout(ui.timer);
  if (!ui.catalog.active_runs.length && ui.run?.status !== "running") return;
  ui.timer = setTimeout(pollRuns, 900);
}

async function pollRuns() {
  if (ui.pending) { schedulePoll(); return; }
  try {
    const version = ui.version;
    const previous = ui.catalog.active_runs.map(run => run.id);
    const catalog = await api("/api/catalog");
    if (ui.pending || version !== ui.version) return;
    if (ui.modal?.type === "run" && ui.run?.status === "running") {
      const identifier = ui.run.id;
      const detail = await api(`/api/catalog/runs/${identifier}`);
      if (ui.run?.id === identifier) { ui.run = detail; runDialog(); }
    }
    if (ui.pending || version !== ui.version) return;
    const current = new Set(catalog.active_runs.map(run => run.id));
    const completed = previous.filter(id => !current.has(id));
    if (completed.length || current.size !== previous.length) {
      // Avoid replacing the entire editor, table grid and sidebar at every heartbeat.
      if (ui.route !== "agent" && !ui.sourceCreateStep) await loadView(catalog);
      else ui.catalog = catalog;
    }
    for (const identifier of completed) {
      const run = ui.run?.id === identifier ? ui.run : await api(`/api/catalog/runs/${identifier}`);
      toast(run.status === "succeeded" ? `${run.table_name} 同步成功` : `${run.table_name} 同步失败，查看日志了解原因`, run.status !== "succeeded");
    }
  } catch (error) { toast(error.message, true); }
  finally { schedulePoll(); }
}

async function baseAction(name, element) {
  const identifier = element.dataset.id;
  if (name.startsWith("dependency-demo-") && typeof dependencyDemoAction === "function") return dependencyDemoAction(name, element);
  if (name === "debug-source") return debugSource();
  if (name === "submit-debug-parameters") return submitSourceDebugParameters();
  if (name === "publish-source") return publishSource();
  if (name === "debug-result-tab") { ui.debugResultTab = element.dataset.value; refreshDebugPanel(); return; }
  if (name === "install-dependencies") return installSourceDependencies();
  if (name === "remove-dependency") return removeSourceDependencyDialog(element.dataset.filename);
  if (name === "clear-dependency-files") {
    ui.dependencyFiles = null;
    sourcePage();
    return;
  }
  if (name === "sdk-guide") return sdkGuideDialog();
  if (name === "sdk-guide-tab") return sdkGuideDialog(element.dataset.value);
  if (name === "copy-sdk-code") return copySDKGuideText(SDK_GUIDE_CODE, "示例代码已复制，不会覆盖编辑器中的代码。");
  if (name === "copy-sdk-configuration") return copySDKGuideText(pretty(sdkGuideConfiguration()), "示例连接参数已复制。");
  if (name === "copy-sdk-instructions") return copySDKGuideText(sdkGuideInstructions(), "开发规范已复制，可交给 AI 并补充你的 API 文档。");
  if (name === "load-sdk-example") {
    return confirmDialog("载入新版 SDK 示例", "将替换当前编辑器草稿和连接参数，尚未保存的编辑会丢失。保存后才会生成新版本；已有运行历史保留。", "载入到草稿", async () => {
      const example = await api("/api/connector-example");
      ui.draft.code = example.code;
      ui.draft.configurationText = pretty(example.configuration);
      ui.draft.selected_tables = example.selected_tables;
      ui.dirty = true;
      ui.draftVersion += 1;
      ui.sourceTab = "code";
      sourcePage();
      toast("新版示例已载入草稿，调试并发布后可用于同步。");
    });
  }
  if (name === "refresh") return loadView();
  if (name === "open-source") { ui.sourceCreateStep = null; ui.sourceTab = "code"; return navigate(`#sources/${identifier}`); }
  if (name === "source-list") { ui.sourceCreateStep = null; return navigate("#sources"); }
  if (name === "go-sources") { closeDialog(); return navigate("#sources"); }
  if (name === "open-table") { ui.tableTab = "info"; ui.infoTab = "data"; return navigate(`#preparation/${identifier}`); }
  if (name === "source-tab") { ui.sourceTab = element.dataset.value; sourcePage(); return; }
  if (name === "table-tab") { ui.tableTab = element.dataset.value; preparationPage(); return; }
  if (name === "info-tab") { ui.infoTab = element.dataset.value; preparationPage(); return; }
  if (name === "new-source") { newSourceDialog(); return; }
  if (name === "new-table") { newTableDialog(identifier, element.dataset.table); return; }
  if (name === "close-modal") { closeDialog(); return; }
  if (name === "confirm") { const modal = ui.modal; await modal.confirm(); if (ui.modal === modal) closeDialog(); return; }
  if (name === "save-source") return saveSource();
  if (name === "create-source") {
    const enterAI = ui.modal?.type === "ai-create-source";
    const payload = { name: document.getElementById("new-source-name").value, description: document.getElementById("new-source-description").value, template: document.getElementById("new-source-template").value };
    const source = await api("/api/sources", payload);
    ui.sourceCreateStep = null;
    closeDialog(); ui.sourceTab = "code"; toast("已创建连接器，编写代码后调试并发布。");
    return navigate(`#${enterAI ? "agent" : "sources"}/${source.id}`);
  }
  if (name === "run-table") {
    const run = await api(`/api/sync-tables/${identifier}/run`, {});
    await loadView();
    ui.run = await api(`/api/catalog/runs/${run.id}`); runDialog(); schedulePoll(); return;
  }
  if (name === "open-run") {
    ui.run = await api(`/api/catalog/runs/${identifier}`); runDialog(); schedulePoll(); return;
  }
  if (name === "mutate-source") {
    const result = await api(`/api/sources/${identifier}/mutate`, {});
    toast(result.message); return loadView();
  }
  if (name === "failure-source") {
    const result = await api(`/api/sources/${identifier}/failure`, { enabled: element.dataset.enabled === "true" });
    toast(result.failure ? "已启用故障：p2 第 2 页将返回 HTTP 503。" : "API 已恢复，可重新运行验证断点恢复。"); return loadView();
  }
  if (name === "rename-table") {
    dialog("重命名同步表", field("同步表名称", `<input id="rename-table-name" class="input" value="${escapeHTML(ui.table.name)}" maxlength="120" aria-label="同步表新名称">`), `${button("取消", "close-modal")}${button("保存", "save-table-name", "primary", `data-id="${identifier}"`)}`); return;
  }
  if (name === "save-table-name") {
    await api(`/api/sync-tables/${identifier}`, { name: document.getElementById("rename-table-name").value });
    closeDialog(); return loadView();
  }
  if (name === "delete-table") {
    confirmDialog("删除同步表", "删除同步表定义后，它将从列表移除。本地已有数据库与日志保留。", "删除", async () => {
      await api(`/api/sync-tables/${identifier}/delete`, {}); await navigate("#preparation"); toast("已删除同步表定义。");
    }); return;
  }
  if (name === "delete-source") {
    confirmDialog("删除数据源", "删除后数据源将从列表移除；仍被同步表引用的数据源无法删除。", "删除", async () => {
      await api(`/api/sources/${identifier}/delete`, {}); await loadView(); toast("已删除数据源。");
    });
  }
}

document.addEventListener("click", async event => {
  const navigation = event.target.closest("[data-route]");
  const hashLink = event.target.closest('a[href^="#"]');
  const target = event.target.closest("[data-action]");
  if (hashLink) event.preventDefault();
  if (!navigation && !target && !hashLink) return;
  if (target?.disabled) return;
  if (target?.dataset.action.startsWith("ai-")) {
    try { await aiAction(target.dataset.action, target); }
    catch (error) { toast(error.message, true); }
    return;
  }
  if (ui.pending) return;
  ui.pending = true;
  if (target) target.disabled = true;
  try { if (navigation) await navigate(`#${navigation.dataset.route}`); else if (hashLink) await navigate(hashLink.getAttribute("href")); else await action(target.dataset.action, target); }
  catch (error) { toast(error.message, true); }
  finally { ui.pending = false; if (target?.isConnected) target.disabled = false; schedulePoll(); }
});

document.addEventListener("input", event => {
  const input = event.target;
  const fields = { "source-name": "name", "source-description": "description", "source-batch": "batch_size" };
  if (fields[input.id]) { ui.draft[fields[input.id]] = input.value; markDirty(); }
  if (input.id === "source-search" || input.id === "tree-search") {
    if (input.id === "source-search") ui.search = input.value;
    else ui.treeSearch = input.value;
    if (event.isComposing) return;
    const cursor = input.selectionStart;
    if (input.id === "tree-search") { renderAssetTree(); return; }
    ui.sourceListPage = 1;
    sourcesPage();
    const replacement = document.getElementById(input.id); replacement.focus(); replacement.setSelectionRange(cursor, cursor);
  }
});

document.addEventListener("compositionend", event => {
  if (["source-search", "tree-search"].includes(event.target.id)) event.target.dispatchEvent(new Event("input", { bubbles: true }));
});

document.addEventListener("keydown", event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s" && ui.source && ui.route === "sources") {
    event.preventDefault(); if (!ui.pending) document.querySelector('[data-action="save-source"]')?.click();
  }
  if (event.key === "Escape" && ui.modal && !ui.pending) {
    if (ui.creation?.showPicker && ui.modal.type === "table-create") closeSourcePicker();
    else closeDialog();
  }
  if (event.key === "Tab" && ui.modal) {
    const activeDialog = modalRoot.querySelector('.source-table-picker') || modalRoot.querySelector('[role="dialog"]');
    if (!activeDialog) return;
    const items = [...activeDialog.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled):not(.fdc-native-select), textarea:not(:disabled), [tabindex="0"]')];
    if (!items.length) return;
    const first = items[0]; const last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  }
});

window.addEventListener("beforeunload", event => { if (ui.dirty) { event.preventDefault(); event.returnValue = ""; } });
window.addEventListener("hashchange", () => {
  const requested = location.hash;
  if (ui.dirty && requested !== ui.currentHash && !keepsSourceDraft(requested)) {
    history.replaceState(null, "", ui.currentHash || location.pathname);
    confirmDialog("离开连接器编辑", "当前有未保存的更改。离开会丢弃这些更改。", "丢弃并离开", async () => { ui.dirty = false; await navigate(requested); });
    return;
  }
  ui.currentHash = requested;
  closeDialog();
  ui.sourceCreateStep = null;
  loadView().catch(error => toast(error.message, true));
});
const startWorkspace = () => loadView().catch(error => { main.innerHTML = `<section class="panel">${empty("工作区加载失败", error.message, button("重试", "refresh", "primary"))}</section>`; });

// Deferred scripts register the page renderers before the initial request.
if (document.readyState && document.readyState !== "complete") document.addEventListener("DOMContentLoaded", startWorkspace, { once: true });
else startWorkspace();
