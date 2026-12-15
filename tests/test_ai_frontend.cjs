const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");
const { webcrypto } = require("node:crypto");

const scriptPath = path.join(__dirname, "../src/connector_demo/web/static/ai-ui.js");
const script = fs.readFileSync(scriptPath, "utf8");
const appScriptPath = path.join(__dirname, "../src/connector_demo/web/static/app.js");
const appScript = fs.readFileSync(appScriptPath, "utf8");

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((accept, fail) => { resolve = accept; reject = fail; });
  return { promise, resolve, reject };
}

function createHarness(options = {}) {
  const existing = {
    id: "existing-source", name: "Existing private connector", code: "EXISTING_PRIVATE_CODE",
    configuration: { api_token: "existing-configuration-token" }, description: "Existing source",
    batch_size: 100, busy: false, active_run: null,
  };
  const created = {
    id: "new-source", name: "AI 连接器 1", code: "EMPTY_SDK_STARTER",
    configuration: {}, description: "", batch_size: 100, busy: false, active_run: null,
  };
  const sources = new Map([[existing.id, existing]]);
  const calls = [];
  const navigations = [];
  const renderedSources = [];
  const listeners = {};
  const timers = [];
  const fields = new Map();
  const input = { value: "", focus() {}, dispatchEvent() {}, addEventListener() {} };
  const log = { scrollTop: 0, scrollHeight: 0, addEventListener() {} };
  const ui = {
    route: "agent", source: options.existing ? existing : null,
    draft: options.existing ? { code: existing.code, configurationText: JSON.stringify(existing.configuration) } : null,
    catalog: { sources: [existing], sync_tables: [] }, dirty: false, version: 0, currentHash: "#agent",
  };
  const location = { hash: options.existing ? `#agent/${existing.id}` : "#agent" };

  async function loadView() {
    const [route, identifier] = location.hash.slice(1).split("/");
    ui.version += 1;
    ui.route = route;
    ui.currentHash = location.hash;
    ui.source = sources.get(identifier) || null;
    ui.draft = ui.source ? { code: ui.source.code, configurationText: JSON.stringify(ui.source.configuration) } : null;
  }

  const context = vm.createContext({
    ui, location, crypto: webcrypto, TextEncoder,
    setTimeout(callback) { timers.push(callback); return timers.length; },
    clearTimeout() {},
    window: { innerWidth: 1280, addEventListener() {} },
    document: {
      addEventListener(name, listener) { listeners[name] = listener; },
      getElementById(identifier) { return fields.get(identifier) || (identifier === "ai-composer-input" ? input : identifier === "ai-message-log" ? log : null); },
      querySelector() { return null; },
    },
    main: { innerHTML: "", querySelector() { return { insertAdjacentHTML() {} }; } },
    render() { renderedSources.push(ui.source?.id || null); },
    escapeHTML(value) { return String(value ?? "").replace(/[&<>"']/g, character => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[character]); },
    icon(name) { return `<svg data-icon="${name}"></svg>`; },
    button(label, action, style = "", attributes = "") { return `<button data-action="${action}" class="${style}" ${attributes}>${label}</button>`; },
    dateTime(value) { return value; },
    queueMicrotask, Event: class Event {},
    toast() {}, dialog(title, body, footer) { ui.modal = { title, body, footer }; }, closeDialog() { ui.modal = null; }, confirmDialog(title, body, action, confirm) { ui.modal = { title, body, action, confirm }; }, field() {}, notice() {},
    async saveSource() { calls.push({ endpoint: "save-source" }); if (options.onSave) await options.onSave(ui); else { ui.source.code = ui.draft.code; ui.dirty = false; } },
    loadView,
    async navigate(hash) {
      navigations.push(hash);
      location.hash = hash;
      await loadView();
    },
    async api(endpoint, payload) {
      calls.push({ endpoint, payload: payload === undefined ? undefined : JSON.parse(JSON.stringify(payload)) });
      if (endpoint.endsWith("/parameters")) {
        if (options.onParameters) return options.onParameters(endpoint, payload);
        throw new Error("Parameter service unavailable");
      }
      if (endpoint.includes("/ai/agent")) {
        if (options.onAgent) return options.onAgent(endpoint, payload);
        return { run: { id: "agent-run", status: "running", stage: "explore", events: [] } };
      }
      if (endpoint === "/api/catalog") return { sources: [...sources.values()], sync_tables: [], active_runs: [] };
      if (endpoint === "/api/sources") {
        if (options.onCreate) await options.onCreate(payload);
        const result = { ...created, name: payload.name };
        sources.set(result.id, result);
        return result;
      }
      if (endpoint.endsWith("/ai/messages")) {
        if (options.onChat) return options.onChat(endpoint, payload);
        const assistant = { role: "assistant", content: "Generated a proposal", code: "GENERATED_CODE", base_code_hash: "test-hash" };
        return { assistant, thread: { messages: [{ role: "user", content: payload.message }, assistant] } };
      }
      if (endpoint.endsWith("/ai/reset")) return { thread: { messages: [] } };
      if (endpoint.endsWith("/ai") && options.onHistory) return options.onHistory();
      if (endpoint.endsWith("/ai")) return { thread: { messages: [] } };
      if (endpoint === "/api/ai/status") return { configured: true, model: "test-model" };
      throw new Error(`Unexpected API request: ${endpoint}`);
    },
  });
  vm.runInContext(script, context, { filename: scriptPath });
  vm.runInContext("ai.status = {configured:true, model:'test-model'}", context);
  const run = expression => vm.runInContext(expression, context);
  if (options.existing) run("aiSourceState().loaded = true");

  return {
    ui, location, calls, navigations, renderedSources, existing, created, input, run, timers, fields,
    state(identifier) { return identifier === undefined ? run("aiSourceState()") : run(`aiSourceState(${JSON.stringify(identifier)})`); },
    selectSource(source) {
      sources.set(source.id, source);
      ui.source = source;
      ui.draft = { code: source.code, configurationText: JSON.stringify(source.configuration || {}) };
      ui.route = "agent";
      ui.version += 1;
      location.hash = `#agent/${source.id}`;
    },
  };
}

async function createAppHarness(hash = "#agent") {
  const existing = {
    id: "existing-source", name: "Existing connector", code: "SAVED_CODE", configuration: {},
    description: "", batch_size: 100,
  };
  const calls = [];
  const location = { hash, pathname: "/" };
  const main = { innerHTML: "" };
  const context = vm.createContext({
    location,
    window: { addEventListener() {} },
    document: { getElementById() { return main; }, addEventListener() {} },
    setTimeout, clearTimeout,
    async fetch(endpoint) {
      calls.push(endpoint);
      if (endpoint === "/api/catalog") return { ok: true, json: async () => ({ sources: [existing], sync_tables: [], active_runs: [] }) };
      if (endpoint === `/api/sources/${existing.id}`) return { ok: true, json: async () => existing };
      throw new Error(`Unexpected API request: ${endpoint}`);
    },
  });
  const startup = vm.runInContext(appScript, context, { filename: appScriptPath });
  vm.runInContext("render = () => {}; schedulePoll = () => {};", context);
  await startup;
  const run = expression => vm.runInContext(expression, context);
  return { calls, existing, location, run, ui: run("ui") };
}

test("a fresh conversation accepts a request without an existing connector context", () => {
  const harness = createHarness();
  harness.state().text = "Create a connector from these API docs";
  const html = harness.run("aiComposer(aiSourceState())");
  assert.doesNotMatch(html, /<textarea\b[^>]*\bdisabled\b/);
  assert.doesNotMatch(html, /<button\b[^>]*data-action="ai-send"[^>]*\bdisabled\b/);
  assert.doesNotMatch(html, /Existing private connector|EXISTING_PRIVATE_CODE|ai-context-chip/);
});

test("agent mode saves the current draft before starting a real development task", async () => {
  const harness = createHarness({ existing: true });
  harness.run("ai.status.agent_enabled = true");
  harness.ui.draft.code = "CURRENT_UNSAVED_CODE";
  harness.ui.dirty = true;
  harness.state().text = "Probe this API and build a connector";
  await harness.run("aiSend()");
  assert.deepEqual(harness.calls.map(call => call.endpoint), ["save-source", "/api/sources/existing-source/ai/agent"]);
  assert.equal(harness.calls[1].payload.code, "CURRENT_UNSAVED_CODE");
  assert.equal(harness.state().run.id, "agent-run");
  assert.equal(harness.timers.length, 1);
  assert.doesNotMatch(JSON.stringify(harness.calls), /existing-configuration-token/);
});

test("an answer to a clarification resumes the same task instead of creating another one", async () => {
  const harness = createHarness({ existing: true });
  harness.run("ai.status.agent_enabled = true");
  harness.state().run = { id: "waiting-run", status: "waiting_user", question: "Does child data update its parent cursor?" };
  harness.state().text = "Yes, the parent cursor changes too";
  await harness.run("aiSend()");
  const call = harness.calls[0];
  assert.equal(call.endpoint, "/api/sources/existing-source/ai/agent/response");
  assert.deepEqual(call.payload, { run_id: "waiting-run", message: "Yes, the parent cursor changes too" });
});

test("running and parameter-waiting tasks block duplicate sends while clarification permits replies", () => {
  const harness = createHarness({ existing: true });
  harness.state().text = "reply";
  for (const status of ["running", "waiting_parameters"]) {
    harness.state().run = { id: "run", status };
    assert.match(harness.run("aiComposer(aiSourceState())"), /data-action="ai-send"[^>]*disabled/);
  }
  harness.state().run.status = "waiting_user";
  assert.doesNotMatch(harness.run("aiComposer(aiSourceState())"), /data-action="ai-send"[^>]*disabled/);
});

test("poll completion for another connector preserves the current unsaved editor", async () => {
  const harness = createHarness({ existing: true, onAgent: () => ({ run: { id: "done-run", status: "succeeded", code: "GENERATED" } }) });
  harness.run("ai.status.agent_enabled = true");
  harness.selectSource({ ...harness.created, id: "other-source" });
  harness.ui.dirty = true;
  harness.ui.draft.code = "KEEP_UNSAVED";
  await harness.run("aiLoadRun('existing-source', true)");
  assert.equal(harness.ui.source.id, "other-source");
  assert.equal(harness.ui.draft.code, "KEEP_UNSAVED");
  assert.equal(harness.state("existing-source").run.status, "succeeded");
  assert.equal(harness.navigations.length, 0);
});

test("reopening a conversation retrieves a waiting task and renders actual evidence safely", async () => {
  const harness = createHarness({ existing: true, onAgent: () => ({ run: { id: "restore-run", status: "waiting_user", question: "Choose a start date", events: [{ message: "API responded", result: { status: 200, value: "<script>unsafe</script>" } }] } }) });
  harness.run("ai.status.agent_enabled = true");
  await harness.run("aiLoadRun('existing-source')");
  const html = harness.run("aiRunCard(aiSourceState())");
  assert.match(html, /Choose a start date|API responded|200/);
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<script>/);
  assert.equal(harness.state().run.id, "restore-run");
});

test("parameter entry validates required values and sends typed credentials only through the response form", async () => {
  const harness = createHarness({ existing: true });
  harness.state().run = { id: "param-run", status: "waiting_parameters", parameters: { api_token: { label: "Token", type: "secret", required: true }, count: { type: "integer" }, enabled: { type: "boolean" } } };
  harness.run("aiAgentParametersDialog()");
  assert.match(harness.ui.modal.body, /type="password"/);
  const error = { hidden: true, textContent: "" };
  harness.fields.set("ai-agent-parameter-error", error);
  harness.fields.set("ai-agent-parameter-0", { value: "", focus() {} });
  harness.fields.set("ai-agent-parameter-1", { value: "0", focus() {} });
  harness.fields.set("ai-agent-parameter-2", { value: "false", focus() {} });
  await harness.run("aiAgentSubmitParameters()");
  assert.match(error.textContent, /Token/);
  assert.equal(harness.calls.length, 0);
  harness.fields.get("ai-agent-parameter-0").value = "local-test-token";
  await harness.run("aiAgentSubmitParameters()");
  assert.equal(harness.calls[0].endpoint, "/api/sources/existing-source/ai/agent/response");
  assert.deepEqual(harness.calls[0].payload, { run_id: "param-run", configuration: { api_token: "local-test-token", count: 0, enabled: false } });
  assert.equal(harness.state().messages.length, 0);
  assert.equal(harness.ui.modal, null);
});

test("stale parameter dialogs cannot resume a replaced task", async () => {
  const harness = createHarness({ existing: true });
  harness.state().run = { id: "param-run", status: "waiting_parameters", parameters: { token: { type: "secret" } } };
  harness.run("aiAgentParametersDialog()");
  const error = { hidden: true, textContent: "" };
  harness.fields.set("ai-agent-parameter-error", error);
  harness.state().run = { id: "other-run", status: "running" };
  await harness.run("aiAgentSubmitParameters()");
  assert.match(error.textContent, /任务已经变化/);
  assert.equal(harness.calls.length, 0);
});

test("saved credentials can be reopened edited and saved without sending secrets to chat", async () => {
  const harness = createHarness({ existing: true, onParameters(endpoint, payload) {
    if (!payload) return { revision: "r1", run_id: "waiting-run", run_status: "waiting_user",
      parameters: { appId: { type: "string", required: true, label: "应用 ID" },
                    appSecret: { type: "secret", required: true, label: "应用密钥" } },
      configuration: { appId: "saved-id", appSecret: "saved-secret" } };
    return { source: { ...harness.existing, configuration: payload.configuration },
      run: { id: "waiting-run", status: "waiting_user" } };
  } });
  harness.state().run = { id: "waiting-run", status: "waiting_user" };
  await harness.run("aiEditParameters()");
  assert.match(harness.ui.modal.body, /saved-id/);
  assert.match(harness.ui.modal.body, /type="password"/);
  assert.match(harness.ui.modal.body, /ai-toggle-secret/);
  assert.match(harness.ui.modal.footer, /保存参数|保存并继续/);
  harness.fields.set("ai-agent-parameter-error", { hidden: true, textContent: "" });
  harness.fields.set("ai-agent-parameter-0", { value: "corrected-id", focus() {} });
  harness.fields.set("ai-agent-parameter-1", { value: "corrected-secret", focus() {} });
  await harness.run("aiAgentSubmitParameters()");
  const save = harness.calls.find(c => c.endpoint.endsWith("/parameters") && c.payload);
  assert.deepEqual(save.payload, { revision: "r1", run_id: "waiting-run", configuration: {
    appId: "corrected-id", appSecret: "corrected-secret" }, resume: false });
  assert.equal(harness.ui.source.configuration.appSecret, "corrected-secret");
  assert.equal(harness.state().messages.length, 0);
  assert.equal(harness.ui.modal, null);
});

test("failed runs offer save and retry and request execution only when selected", async () => {
  const harness = createHarness({ existing: true, onParameters(endpoint, payload) {
    if (!payload) return { revision: "r1", run_id: "failed-run", run_status: "failed",
      parameters: { api_token: { type: "secret", required: true } }, configuration: { api_token: "old" } };
    return { source: { ...harness.existing, configuration: payload.configuration }, run: { id: "new-run", status: "running" } };
  } });
  harness.state().run = { id: "failed-run", status: "failed" };
  await harness.run("aiEditParameters()");
  assert.match(harness.ui.modal.footer, /保存并重试/);
  harness.fields.set("ai-agent-parameter-error", { hidden: true, textContent: "" });
  harness.fields.set("ai-agent-parameter-0", { value: "new-token", focus() {} });
  await harness.run("aiAgentSubmitParameters(true)");
  assert.equal(harness.calls.find(c => c.payload?.configuration)?.payload.resume, true);
  assert.equal(harness.state().run.status, "running");
});

test("task status fetch errors expose a retry without losing the conversation", async () => {
  const harness = createHarness({ existing: true, onAgent: () => { throw new Error("Temporary status failure"); } });
  harness.run("ai.status.agent_enabled = true");
  harness.state().messages = [{ role: "user", content: "Keep this message" }];
  await harness.run("aiLoadRun('existing-source')");
  assert.match(harness.run("aiRunCard(aiSourceState())"), /Temporary status failure|ai-agent-retry/);
  assert.equal(harness.state().messages[0].content, "Keep this message");
  harness.run("aiSourceState().runLoaded = true; agentPage()");
  assert.match(harness.run("main.innerHTML"), /Temporary status failure/);
  assert.match(harness.run("main.innerHTML"), /data-action="ai-agent-retry"/);
});

test("a restored task displays its initial user request when history has not recorded it yet", () => {
  const harness = createHarness({ existing: true });
  harness.state().run = { id: "restored", status: "waiting_user", request: "Read my API and preserve order items", question: "Choose a start date" };
  harness.state().runLoaded = true;
  harness.run("agentPage()");
  assert.match(harness.run("main.innerHTML"), /Read my API and preserve order items/);
  assert.match(harness.run("main.innerHTML"), /Choose a start date/);
  harness.state().messages = [{ role: "user", content: "Read my API and preserve order items" }];
  assert.equal(harness.run("aiRunRequest(aiSourceState())"), "");
  harness.state().messages = [{ role: "user", content: "Read my API and preserve order items\n补充：start yesterday" }];
  assert.equal(harness.run("aiRunRequest(aiSourceState())"), "");
});

test("the final task summary is not duplicated as a history answer and proposal", () => {
  const harness = createHarness({ existing: true });
  const message = { role: "assistant", content: "Connector checked", code: "FINAL_CODE" };
  harness.state().run = { id: "done", status: "succeeded", message: "Connector checked", code: "FINAL_CODE" };
  harness.state().messages = [message];
  assert.equal(harness.run(`aiMessage(${JSON.stringify(message)}, 0)`), "");
});

test("agent progress is a chronological timeline with collapsed tool evidence", () => {
  const harness = createHarness({ existing: true });
  const state = harness.state();
  state.run = { id: "timeline-run", status: "waiting_user", message: "需要确认输出方式", question: "items 保留 JSON 还是拆成子表？", events: [
    { id: "p1", stage: "probing", kind: "probe", action_id: "probe-1", message: "检查响应结构" },
    { id: "p2", stage: "probe_result", kind: "probe", action_id: "probe-1", message: "接口试调执行完成", summary: "试调脚本已完成，接口状态见返回证据", duration_seconds: 1.2, result: { status: "succeeded", script: "print('secret')", fields: ["id", "items"] } },
    { id: "q1", stage: "question", kind: "question", message: "需要一个输出选择", question: "items 保留 JSON 还是拆成子表？" },
  ] };
  const html = harness.run("aiRunFlow(aiSourceState())");
  assert.match(html, /执行记录|试调脚本已完成/);
  assert.match(html, /items 保留 JSON 还是拆成子表/);
  assert.match(html, /查看工具结果/);
  assert.match(html, /data-ai-detail/);
  assert.doesNotMatch(html, /class="ai-agent-evidence"[^>]*open/);
});

test("the first request creates an independent blank source before calling its AI endpoint", async () => {
  const harness = createHarness();
  harness.state().text = "Read the public weather API";
  await harness.run("aiSend()");
  const creation = harness.calls.find(call => call.endpoint === "/api/sources");
  const chat = harness.calls.find(call => call.endpoint.endsWith("/ai/messages"));
  assert.equal(creation.payload.template, "blank");
  assert.ok(creation.payload.name);
  assert.equal(chat.endpoint, "/api/sources/new-source/ai/messages");
  assert.equal(chat.payload.message, "Read the public weather API");
  assert.equal(chat.payload.code, harness.created.code);
  assert.doesNotMatch(JSON.stringify(harness.calls), /EXISTING_PRIVATE_CODE|existing-configuration-token/);
  assert.equal(harness.ui.source.id, "new-source");
  assert.equal(harness.ui.draft.code, harness.created.code);
  assert.equal(harness.state("new-source").messages.at(-1).code, "GENERATED_CODE");
  assert.equal(harness.existing.code, "EXISTING_PRIVATE_CODE");
});

test("sending twice while source creation is pending creates only one connector", async () => {
  const creation = deferred();
  const harness = createHarness({ onCreate: () => creation.promise });
  harness.state().text = "Create a new connector";
  const first = harness.run("aiSend()");
  const second = harness.run("aiSend()");
  await second;
  assert.equal(harness.calls.filter(call => call.endpoint === "/api/sources").length, 1);
  creation.resolve();
  await first;
  assert.equal(harness.calls.filter(call => call.endpoint.endsWith("/ai/messages")).length, 1);
});

test("retrying a model failure reuses the newly created source", async () => {
  let attempts = 0;
  const harness = createHarness({
    onChat(endpoint, payload) {
      attempts += 1;
      if (attempts === 1) throw new Error("Temporary model failure");
      return { thread: { messages: [{ role: "user", content: payload.message }, { role: "assistant", content: "Recovered", code: "RETRY_CODE" }] } };
    },
  });
  harness.state().text = "Create a new connector";
  await harness.run("aiSend()");
  assert.match(harness.state("new-source").error, /Temporary model failure/);
  await harness.run("aiSend(true)");
  assert.equal(harness.calls.filter(call => call.endpoint === "/api/sources").length, 1);
  const chats = harness.calls.filter(call => call.endpoint.endsWith("/ai/messages"));
  assert.equal(chats.length, 2);
  assert.ok(chats.every(call => call.endpoint === "/api/sources/new-source/ai/messages"));
  assert.equal(harness.state("new-source").messages.at(-1).code, "RETRY_CODE");
});

test("editing an existing connector sends its current draft without creating a source", async () => {
  const harness = createHarness({ existing: true });
  harness.ui.draft.code = "UNSAVED_CURRENT_DRAFT";
  harness.state().text = "Add pagination";
  await harness.run("aiSend()");
  assert.equal(harness.calls.filter(call => call.endpoint === "/api/sources").length, 0);
  const chat = harness.calls.find(call => call.endpoint.endsWith("/ai/messages"));
  assert.equal(chat.endpoint, "/api/sources/existing-source/ai/messages");
  assert.equal(chat.payload.code, "UNSAVED_CURRENT_DRAFT");
  assert.equal(harness.ui.draft.code, "UNSAVED_CURRENT_DRAFT");
});

test("navigating away while creating a source does not pull the user back or replace another draft", async () => {
  const creation = deferred();
  const harness = createHarness({ onCreate: () => creation.promise });
  harness.state().text = "Create a separate connector";
  const sending = harness.run("aiSend()");
  harness.selectSource(harness.existing);
  harness.ui.draft.code = "OTHER_CONNECTOR_UNSAVED_DRAFT";
  creation.resolve();
  await sending;
  assert.equal(harness.ui.source.id, harness.existing.id);
  assert.equal(harness.ui.draft.code, "OTHER_CONNECTOR_UNSAVED_DRAFT");
  assert.deepEqual(harness.navigations, []);
  assert.equal(harness.calls.find(call => call.endpoint.endsWith("/ai/messages")).payload.code, harness.created.code);
  assert.equal(harness.state("new-source").messages.at(-1).code, "GENERATED_CODE");
  assert.equal(harness.state(harness.existing.id).messages.length, 0);
});

test("model replies remain attached to their source after switching connectors", async () => {
  const response = deferred();
  const harness = createHarness({ existing: true, onChat: () => response.promise });
  harness.state().text = "Improve this connector";
  const sending = harness.run("aiSend()");
  const other = { ...harness.created, id: "other-source", code: "OTHER_DRAFT" };
  harness.selectSource(other);
  response.resolve({ thread: { messages: [{ role: "assistant", content: "Proposal for existing source", code: "EXISTING_PROPOSAL" }] } });
  await sending;
  assert.equal(harness.ui.source.id, other.id);
  assert.equal(harness.ui.draft.code, "OTHER_DRAFT");
  assert.equal(harness.state(harness.existing.id).messages.at(-1).code, "EXISTING_PROPOSAL");
  assert.equal(harness.state(other.id).messages.length, 0);
});

test("a missing model configuration does not create a blank connector", async () => {
  const harness = createHarness();
  harness.state().text = "Create a connector";
  harness.run("ai.status = {configured:false}");
  await assert.rejects(harness.run("aiSend()"), /AI/);
  assert.equal(harness.calls.length, 0);
});

test("starting a new connector preserves the previous conversation instead of resetting it", async () => {
  const harness = createHarness({ existing: true });
  harness.state().messages = [{ role: "assistant", content: "Keep this conversation" }];
  await harness.run("aiAction('ai-start-new', {})");
  assert.equal(harness.location.hash, "#agent");
  assert.equal(harness.ui.source, null);
  assert.equal(harness.ui.draft, null);
  assert.equal(harness.state(harness.existing.id).messages[0].content, "Keep this conversation");
  assert.equal(harness.calls.length, 0);
});

test("returning to the blank homepage during creation does not reattach a stale request", async () => {
  const creation = deferred();
  const harness = createHarness({ onCreate: () => creation.promise });
  harness.state().text = "Create a separate connector";
  const sending = harness.run("aiSend()");
  harness.selectSource(harness.existing);
  harness.ui.source = null;
  harness.ui.draft = null;
  harness.ui.version += 1;
  harness.location.hash = "#agent";
  creation.resolve();
  await sending;
  assert.equal(harness.ui.source, null);
  assert.equal(harness.ui.draft, null);
  assert.deepEqual(harness.navigations, []);
  assert.equal(harness.state().pending, false);
  assert.equal(harness.state().messages.length, 0);
  assert.equal(harness.state("new-source").messages.at(-1).code, "GENERATED_CODE");
  assert.equal(harness.renderedSources.at(-1), null);
});

test("the agent homepage clears old connector context even when the catalog contains sources", async () => {
  const harness = await createAppHarness();
  harness.ui.source = harness.existing;
  harness.ui.draft = { code: "PREVIOUS_CONNECTOR_DRAFT" };
  harness.ui.dirty = false;
  harness.calls.length = 0;
  await harness.run("loadView()");
  assert.equal(harness.ui.source, null);
  assert.equal(harness.ui.draft, null);
  assert.equal(harness.ui.route, "agent");
  assert.deepEqual(harness.calls, ["/api/catalog"]);
});

test("explicit source routes preserve a matching draft while the blank homepage is a different context", async () => {
  const harness = await createAppHarness("#agent/existing-source");
  harness.ui.draft.code = "UNSAVED_DRAFT";
  harness.ui.dirty = true;
  harness.location.hash = "#sources/existing-source";
  await harness.run("loadView()");
  assert.equal(harness.ui.draft.code, "UNSAVED_DRAFT");
  assert.equal(harness.run("keepsSourceDraft('#agent/existing-source')"), true);
  assert.equal(harness.run("keepsSourceDraft('#sources/existing-source')"), true);
  assert.equal(harness.run("keepsSourceDraft('#agent')"), false);
  assert.equal(harness.run("keepsSourceDraft('#agent/another-source')"), false);
  harness.location.hash = "#agent/existing-source";
  await harness.run("loadView()");
  assert.equal(harness.ui.draft.code, "UNSAVED_DRAFT");
  assert.equal(harness.ui.source.id, harness.existing.id);
});


test("clarification and user reply replay in order after reload without duplicated turns", () => {
  const h = createHarness({existing:true});
  const run = {id:"flow", timeline_version:2, status:"succeeded", outcome:"answer", initial_request:"INITIAL_REQUEST", request:"INITIAL_REQUEST\n补充：USER_CHOICE", message:"FINAL_RESULT", events:[
    {id:"q",stage:"question",message:"REASON",question:"CHOOSE_OUTPUT"},
    {id:"u",stage:"user_answer",message:"USER_CHOICE"},
    {id:"d1",stage:"debugging",action_id:"d",message:"VERIFY_OUTPUT"},
    {id:"d2",stage:"debug_result",action_id:"d",message:"CHECKED",summary:"VERIFIED_TABLES",result:{status:"succeeded",records_read:3,tables:[]}},
    {id:"done",stage:"succeeded",message:"FINAL_RESULT"}
  ]};
  h.state().run=run;
  h.state().messages=[{role:"user",run_id:"flow",content:"INITIAL_REQUEST"}, {role:"assistant",run_id:"flow",content:"FINAL_RESULT",agent_run:run}];
  const html=h.run("aiConversation(aiSourceState())");
  for (const text of ["INITIAL_REQUEST","CHOOSE_OUTPUT","USER_CHOICE","VERIFIED_TABLES","FINAL_RESULT"]) assert.equal(html.split(text).length-1,1,text);
  assert.ok(html.indexOf("CHOOSE_OUTPUT")<html.indexOf("USER_CHOICE"));
  assert.ok(html.indexOf("USER_CHOICE")<html.indexOf("VERIFIED_TABLES"));
  assert.match(html,/回答完成/);
  assert.doesNotMatch(html,/待应用|已调试并保存草稿/);
  // A later task must retain the complete earlier exchange.
  h.state().run={id:"next",status:"running",request:"NEXT_TASK",events:[]};
  const later=h.run("aiConversation(aiSourceState())");
  assert.ok(later.indexOf("USER_CHOICE")<later.indexOf("NEXT_TASK"));
});

test("parameter cards have one current entry and no chat values", () => {
  const h=createHarness({existing:true});
  h.state().run={id:"params",status:"waiting_parameters",events:[{id:"p",stage:"parameters",message:"Need authentication",parameter_names:["api_token"]}]};
  const html=h.run("aiRunFlow(aiSourceState())");
  assert.equal(html.split('data-action="ai-agent-parameters"').length-1,1);
  assert.doesNotMatch(html,/existing-configuration-token/);
});

test("polling respects a reader away from the tail and preserves an input selection", async () => {
  const h=createHarness({existing:true});
  h.state().run={id:"x",status:"running",events:[]};
  h.state().followTail=false;
  h.state().scrollEnd=false;
  await h.run("aiAcceptRun('existing-source',{id:'x',status:'running',events:[{stage:'planning'}]})");
  assert.equal(h.state().scrollEnd,false);
  h.run("document.activeElement=document.getElementById('ai-composer-input')");
  h.input.id="ai-composer-input";
  h.input.selectionStart=2; h.input.selectionEnd=4;
  let focused=0, selection;
  h.input.focus=()=>{focused+=1};
  h.input.setSelectionRange=(start,end)=>{selection=[start,end]};
  h.run("aiRefresh('existing-source')");
  assert.equal(focused,1);
  assert.deepEqual(selection,[2,4]);
});

test("tool evidence expansion is scoped by run and stays collapsed by default", () => {
  const h=createHarness({existing:true});
  const event={id:"result",stage:"probe_result",result:{status:"succeeded",stdout:"EVIDENCE"}};
  h.state().detailState={"one:result:result":true};
  assert.match(h.run(`aiToolEvidence(${JSON.stringify(event)},'one:result')`),/data-ai-detail="one:result:result" open/);
  assert.doesNotMatch(h.run(`aiToolEvidence(${JSON.stringify(event)},'two:result')`),/data-ai-detail="two:result:result" open/);
});

test("debug preview uses a real escaped table and distinguishes an empty sample", () => {
  const h=createHarness({existing:true});
  const html=h.run(`aiPreview({columns:{id:'STRING',payload:'JSON'},records:[{id:'<unsafe>',payload:{count:2}}]})`);
  assert.match(html,/<table class="ai-preview-table">/);
  assert.match(html,/&lt;unsafe&gt;/);
  assert.doesNotMatch(html,/<unsafe>/);
  assert.match(h.run("aiPreview({columns:{id:'STRING'},records:[]})"),/没有样本记录/);
});


test("an in-flight tool always retains a visible stop action", () => {
  const h=createHarness({existing:true});
  h.state().run={id:"working",status:"running",events:[{id:"tool",stage:"probing",action_id:"t",message:"Check API"}]};
  assert.match(h.run("aiRunFlow(aiSourceState())"),/data-action="ai-agent-cancel"/);
});

test("a repeated request in a different run remains visible and a plain answer has no task card", () => {
  const h = createHarness({ existing: true });
  h.state().messages = [{ role: "user", run_id: "old", content: "同一需求" },
    { role: "assistant", run_id: "old", content: "同一回答" }];
  h.state().run = { id: "new", status: "succeeded", outcome: "answer", timeline_version: 2,
    request: "同一需求", message: "同一回答", events: [] };
  const html = h.run("aiConversation(aiSourceState())");
  assert.equal(html.split("同一需求").length - 1, 2);
  assert.equal(html.split("同一回答").length - 1, 2);
  assert.doesNotMatch(html, /class="ai-agent-run /);
});

test("clarifications and saved parameter forms have one active action and can be stopped", () => {
  const h = createHarness({ existing: true });
  h.state().run = { id: "q", status: "waiting_user", question: "同步哪个表？", events: [
    { stage: "question", message: "已获取结构。同步哪个表？", question: "同步哪个表？" }] };
  const html = h.run("aiRunFlow(aiSourceState())");
  assert.equal(html.split("同步哪个表？").length - 1, 1);
  assert.match(html, /ai-agent-cancel/);
  h.state().run = { id: "p", status: "waiting_parameters", parameters: { id: { label: "应用 ID" } },
    events: [{ stage: "parameters", message: "填写参数" }, { stage: "parameters_saved" }] };
  const waiting = h.run("aiRunFlow(aiSourceState())");
  assert.equal(waiting.split('data-action="ai-agent-parameters"').length - 1, 1);
  assert.match(waiting, /确认参数并继续/);
  assert.match(waiting, /ai-agent-cancel/);
  assert.equal(waiting.split("连接参数已保存").length - 1, 1);
});

test("clearing a conversation discards a late history refresh and the local run", async () => {
  const history = deferred();
  const h = createHarness({ existing: true, onHistory: () => history.promise });
  h.state().detailState = { "a:table:test": true };
  const finished = h.run("aiAcceptRun('existing-source', {id:'a',status:'succeeded',message:'old answer'})");
  await h.run("aiAction('ai-reset', {})");
  await h.ui.modal.confirm();
  history.resolve({ thread: { messages: [{ role: "assistant", content: "old answer" }] } });
  await finished;
  assert.equal(h.state().run, null);
  assert.equal(h.state().messages.length, 0);
  assert.equal(Object.keys(h.state().detailState).length, 0);
  assert.equal(h.state().finishedRun, null);
  assert.equal(h.run("aiConversation(aiSourceState())"), "");
});

test("sampled drafts retain their scope and collapse evidence in previous turns", () => {
  const h = createHarness({existing:true});
  const run = {id:"s", status:"succeeded", outcome:"saved_draft", code:"sample()", message:"项目已保存",
    debug:{status:"succeeded", sampled:true, tables:[{table:"projects", records:[], records_read:20}]}};
  h.state().run = run;
  const active = h.run("aiConversation(aiSourceState())");
  assert.match(active, /抽样通过/);
  assert.match(active, /未读完全部数据/);
  h.state().messages=[{role:"assistant", run_id:"s", agent_run:run, code:run.code}];
  h.state().run=null;
  const previous=h.run("aiConversation(aiSourceState())");
  assert.match(previous, /历史草稿 · 抽样通过 · 1 张表/);
  assert.doesNotMatch(previous, /data-action="ai-editor"/);
  assert.equal(previous.split("项目已保存").length-1,1);
});

test("each probe belongs to its reply and a parameter-only response separates two questions", () => {
  const h = createHarness({existing:true});
  h.state().run = {id:"turns",status:"waiting_user",question:"怎么同步？",events:[
    {stage:"parameters_saved"}, {stage:"probing",action_id:"first"}, {stage:"probe_result",action_id:"first",message:"第一次结果"},
    {stage:"question",message:"未取得数据。",question:"请检查参数。"},
    {stage:"parameters_saved"}, {stage:"probe_result",action_id:"second",message:"第二次结果"},
    {stage:"question",message:"已取得数据。",question:"怎么同步？"}
  ]};
  const html=h.run("aiRunFlow(aiSourceState())");
  const turns=html.match(/<article[\s\S]*?<\/article>/g);
  assert.equal(turns.length,2);
  assert.match(turns[0],/连接参数已保存[\s\S]*试调 1 次[\s\S]*第一次结果[\s\S]*请检查参数/);
  assert.doesNotMatch(turns[0],/is-current|第二次结果/);
  assert.match(html,/<\/article><div class="ai-user-receipt">[\s\S]*?<\/div><article/);
  assert.match(turns[1],/第二次结果[\s\S]*is-current[\s\S]*怎么同步/);
  assert.equal((html.match(/ai-agent-cancel/g)||[]).length,1);
});

test("field names keep spelling and pasted JSON keeps large integers and quoted commas", () => {
  const h = createHarness({existing:true});
  const response=h.run('aiMessageText("**appId**（大写字母 I）还是 appld（小写字母 l）？subCode=510013")');
  assert.match(response,/<strong><code>appId<\/code><\/strong>/);
  assert.match(response,/<code>appld<\/code>/);
  assert.match(response,/<code>subCode=510013<\/code>/);
  const body='请求体：{"id":9007199254740995,"note":"x,y","time":"2026-12-14 10:00:00"}。';
  const html=h.run("aiUserText("+JSON.stringify(body)+")");
  assert.equal(html.replace(/<[^>]+>/g,"").replaceAll("&quot;",'"'),body);
  assert.equal((html.match(/ai-json-pair/g)||[]).length,3);
  assert.doesNotMatch(h.run('aiUserText("<script>unsafe</script>")'),/<script>/);
});
