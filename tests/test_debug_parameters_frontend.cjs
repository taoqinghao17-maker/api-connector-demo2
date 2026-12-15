const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const scriptPath = path.join(__dirname, "../src/connector_demo/web/static/sources-ui.js");
const script = fs.readFileSync(scriptPath, "utf8");

function createHarness(options = {}) {
  const calls = [];
  const saves = [];
  const dialogs = [];
  const elements = new Map();
  const source = {
    id: "parameter-source", name: "Parameter source", revision: "revision-1",
    code: "SOURCE_CODE", configuration: options.configuration || {},
    busy: false, active_run: null,
  };
  const ui = {
    route: "sources", source, dirty: false, draftVersion: 0,
    draft: { code: source.code, configurationText: JSON.stringify(source.configuration) },
    catalog: { sources: [], sync_tables: [] }, sourceTab: "code", modal: null,
  };
  const document = {
    addEventListener() {}, activeElement: null,
    getElementById(identifier) { return elements.get(identifier) || null; },
  };
  const context = vm.createContext({
    ui, document, console, setTimeout, clearTimeout, queueMicrotask,
    sourcesPage() {}, newSourceDialog() {}, sourcePage() {},
    main: { innerHTML: "", querySelectorAll() { return []; } },
    modalRoot: { innerHTML: "", querySelector() { return null; }, querySelectorAll() { return []; } },
    pretty: value => JSON.stringify(value, null, 2),
    escapeHTML: value => String(value ?? "").replace(/[&<>"']/g, character => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[character]),
    button(label, action, style = "", attributes = "") { return `<button data-action="${action}" ${attributes}>${label}</button>`; },
    icon() { return ""; }, toast() {}, render() {}, notice(message) { return `<p>${message}</p>`; },
    field(label, control, hint = "") { return `<label>${label}</label>${control}<p>${hint}</p>`; },
    dialog(title, body, footer) {
      dialogs.push({ title, body, footer });
      ui.modal = {};
      context.modalRoot.innerHTML = body + footer;
      for (const match of body.matchAll(/<(input|select|textarea)\b([^>]*\bid="([^"]+)"[^>]*)>([\s\S]*?)(?:<\/\1>|(?=<input|<select|<textarea|$))/g)) {
        const attributes = match[2];
        const value = match[1] === "select"
          ? /<option\b[^>]*value="([^"]*)"[^>]*selected/.exec(match[4])?.[1] || ""
          : /\bvalue="([^"]*)"/.exec(attributes)?.[1] || "";
        elements.set(match[3], { value, checked: /\bchecked\b/.test(attributes),
          focus() {}, setCustomValidity() {}, reportValidity() { return true; },
          checkValidity() { return true; }, classList: { add() {}, remove() {} },
        });
      }
      elements.set("debug-parameters-error", { hidden: true, textContent: "" });
    },
    closeDialog() { ui.modal = null; },
    markDirty() { ui.dirty = true; ui.draftVersion += 1; },
    async saveSource() {
      saves.push(JSON.parse(ui.draft.configurationText));
      if (options.onSave) await options.onSave(saves.length);
      source.configuration = JSON.parse(ui.draft.configurationText);
      source.revision = `revision-${saves.length + 1}`;
      ui.source = source;
      ui.dirty = false;
    },
    async loadView() {},
    async api(endpoint, payload) {
      calls.push({ endpoint, payload });
      if (endpoint.endsWith("/debug-parameters") || endpoint.endsWith("/parameters")) {
        if (options.onPreflight) await options.onPreflight();
        return { revision: source.revision, parameters: options.parameters || {}, configuration: source.configuration };
      }
      if (endpoint.endsWith("/debug")) {
        return { ...source, debug: { status: "succeeded", revision: source.revision } };
      }
      throw new Error(`Unexpected request: ${endpoint}`);
    },
  });
  vm.runInContext(script, context, { filename: scriptPath });
  vm.runInContext("sourcePage = function() {};", context);
  const run = code => vm.runInContext(code, context);
  return { ui, source, context, calls, saves, dialogs, elements, run };
}

test("a connector with no declared parameters executes directly after preflight", async () => {
  const harness = createHarness();
  await harness.run("debugSource()");
  assert.deepEqual(harness.calls.map(call => call.endpoint), [
    "/api/sources/parameter-source/debug-parameters", "/api/sources/parameter-source/debug",
  ]);
  assert.equal(harness.dialogs.length, 0);
  assert.equal(harness.ui.source.debug.status, "succeeded");
});

test("declared parameters always open a dialog with saved values and secret input", async () => {
  const harness = createHarness({ parameters: {
    api_token: { type: "secret", required: true, label: "认证 Token", description: "Bearer credential" },
  }, configuration: { api_token: 'saved-token"<script>' } });
  await harness.run("debugSource()");
  assert.equal(harness.dialogs.length, 1);
  assert.equal(harness.dialogs[0].title, "填写调试参数");
  assert.match(harness.dialogs[0].body, /type="password"/);
  assert.match(harness.dialogs[0].body, /saved-token&quot;&lt;script&gt;/);
  assert.match(harness.dialogs[0].body, /Bearer credential/);
  assert.equal(harness.calls.filter(call => call.endpoint.endsWith("/debug")).length, 0);
  assert.equal(harness.ui.modal.type, "debug-parameters");
  assert.equal(harness.ui.sourceDebugging, null);
});

test("unsaved draft is saved before parameter discovery", async () => {
  let harness;
  harness = createHarness({ parameters: { token: { required: true } }, onPreflight() {
    assert.equal(harness.saves.length, 1);
    assert.equal(harness.ui.dirty, false);
  } });
  harness.ui.dirty = true;
  await harness.run("debugSource()");
  assert.equal(harness.ui.modal.parameters.revision, "revision-2");
});

test("zero and false defaults survive the popup and are submitted with their types", async () => {
  const harness = createHarness({ parameters: {
    limit: { type: "integer", default: 0 }, enabled: { type: "boolean", default: false },
  }, configuration: { extra_unlisted: "preserve-me" } });
  await harness.run("debugSource()");
  assert.match(harness.dialogs[0].body, /value="0"/);
  assert.match(harness.dialogs[0].body, /value="false" selected/);
  harness.elements.get("debug-parameter-0").value = "0";
  harness.elements.get("debug-parameter-1").value = "false";
  await harness.run("submitSourceDebugParameters()");
  assert.deepEqual(harness.saves[0], { extra_unlisted: "preserve-me", limit: 0, enabled: false });
  assert.equal(harness.ui.modal, null);
  assert.equal(harness.calls.filter(call => call.endpoint.endsWith("/debug")).length, 1);
});

test("required and invalid integer inputs remain in popup without saving or executing", async () => {
  const harness = createHarness({ parameters: {
    token: { type: "secret", required: true, label: "认证 Token" }, count: { type: "integer" },
  } });
  await harness.run("debugSource()");
  harness.elements.get("debug-parameter-0").value = "   ";
  await harness.run("submitSourceDebugParameters()");
  assert.match(harness.elements.get("debug-parameters-error").textContent, /请填写认证 Token/);
  harness.elements.get("debug-parameter-0").value = "valid-token";
  harness.elements.get("debug-parameter-1").value = "1.5";
  await harness.run("submitSourceDebugParameters()");
  assert.match(harness.elements.get("debug-parameters-error").textContent, /有效整数/);
  assert.equal(harness.saves.length, 0);
  assert.equal(harness.calls.filter(call => call.endpoint.endsWith("/debug")).length, 0);
  assert.equal(harness.ui.modal.type, "debug-parameters");
});

test("clearing an optional value removes it and retains undeclared configuration keys", async () => {
  const harness = createHarness({ parameters: { optional: { type: "string" } },
    configuration: { optional: "old value", retained: 123 } });
  await harness.run("debugSource()");
  harness.elements.get("debug-parameter-0").value = "";
  await harness.run("submitSourceDebugParameters()");
  assert.deepEqual(harness.saves[0], { retained: 123 });
  assert.equal(harness.ui.source.debug.status, "succeeded");
});

test("canceling parameter entry neither mutates configuration nor executes the connector", async () => {
  const harness = createHarness({ parameters: { token: { type: "secret" } }, configuration: { token: "original" } });
  await harness.run("debugSource()");
  harness.elements.get("debug-parameter-0").value = "new-unsaved-token";
  harness.run("closeDialog()");
  await harness.run("submitSourceDebugParameters()");
  assert.deepEqual(harness.source.configuration, { token: "original" });
  assert.equal(harness.saves.length, 0);
  assert.equal(harness.calls.filter(call => call.endpoint.endsWith("/debug")).length, 0);
});

test("stale popup cannot save configuration or execute after source revision changes", async () => {
  const harness = createHarness({ parameters: { token: { type: "secret" } } });
  await harness.run("debugSource()");
  harness.elements.get("debug-parameter-0").value = "new-token";
  harness.source.revision = "concurrent-revision";
  await harness.run("submitSourceDebugParameters()");
  assert.match(harness.elements.get("debug-parameters-error").textContent, /草稿已经变化/);
  assert.equal(harness.saves.length, 0);
  assert.equal(harness.calls.filter(call => call.endpoint.endsWith("/debug")).length, 0);
});

test("configuration page shows parameter descriptions without values or JSON editor", () => {
  const harness = createHarness({ configuration: { api_token: "DO-NOT-DISPLAY" } });
  harness.ui.parameterMetadata = { sourceId: harness.source.id, revision: harness.source.revision,
    parameters: { api_token: { type: "secret", label: "认证 Token", required: true, description: "API 访问凭证" } },
  };
  const html = harness.run("sourceParameterInformation()");
  assert.match(html, /认证 Token/);
  assert.match(html, /API 访问凭证/);
  assert.match(html, /必填/);
  assert.doesNotMatch(html, /DO-NOT-DISPLAY|<input|<textarea/);
  const app = fs.readFileSync(path.join(__dirname, "../src/connector_demo/web/static/app.js"), "utf8");
  const configurationPanel = app.slice(app.indexOf("function sourceConfigPanel()"), app.indexOf("function sourceConfigPanel()") + 2200);
  assert.match(configurationPanel, /sourceParameterInformation\(\)/);
  assert.doesNotMatch(configurationPanel, /id="source-configuration"/);
});

test("failed asynchronous parameter discovery offers a retry without showing a value editor", async () => {
  const harness = createHarness({ onPreflight() { throw new Error("参数声明服务不可用"); } });
  harness.ui.sourceTab = "configuration";
  const loading = harness.run("sourceParameterInformation()");
  assert.match(loading, /正在读取参数声明/);
  await harness.ui.parameterMetadata.promise;
  const failed = harness.run("sourceParameterInformation()");
  assert.match(failed, /参数声明服务不可用/);
  assert.match(failed, /data-action="reload-source-parameters"/);
  assert.match(failed, /重新读取/);
  assert.doesNotMatch(failed, /<input|<textarea/);
  assert.equal(harness.ui.parameterMetadata.loading, false);
});

test("publishing waits for an already-running parameter preflight", async () => {
  const harness = createHarness();
  let release;
  harness.ui.parameterMetadata = { sourceId: harness.source.id, loading: true,
    promise: new Promise(resolve => { release = resolve; }),
  };
  harness.run("sourceCanPublish = function() { return true; };");
  harness.context.api = async (endpoint, payload) => { harness.calls.push({ endpoint, payload }); return {}; };
  const pending = harness.run("publishSource()");
  await Promise.resolve();
  assert.equal(harness.calls.length, 0);
  harness.ui.parameterMetadata.loading = false;
  release();
  await pending;
  assert.equal(harness.calls.length, 1);
  assert.equal(harness.calls[0].endpoint, "/api/sources/parameter-source/publish");
  assert.equal(harness.calls[0].payload.expected_revision, harness.source.revision);
});

test("failed configuration save leaves dialog values available for a successful retry", async () => {
  const harness = createHarness({ parameters: { token: { type: "secret", required: true } },
    configuration: { retained: 123 }, onSave(attempt) {
      if (attempt === 1) throw new Error("保存请求失败，请重试");
    },
  });
  await harness.run("debugSource()");
  const previousConfiguration = harness.ui.draft.configurationText;
  harness.elements.get("debug-parameter-0").value = "retry-token";
  await harness.run("submitSourceDebugParameters()");
  assert.equal(harness.ui.modal.type, "debug-parameters");
  assert.equal(harness.elements.get("debug-parameter-0").value, "retry-token");
  assert.equal(harness.ui.draft.configurationText, previousConfiguration);
  assert.equal(harness.ui.dirty, false);
  assert.match(harness.elements.get("debug-parameters-error").textContent, /保存请求失败/);
  assert.equal(harness.calls.filter(call => call.endpoint.endsWith("/debug")).length, 0);
  await harness.run("submitSourceDebugParameters()");
  assert.equal(harness.saves.length, 2);
  assert.equal(harness.ui.modal, null);
  assert.equal(harness.ui.source.debug.status, "succeeded");
  assert.deepEqual(harness.source.configuration, { retained: 123, token: "retry-token" });
});

test("sampled checks describe actual coverage and still allow publishing the tested draft", () => {
  const h = createHarness();
  h.context.tabs = () => "";
  h.context.dataGrid = () => "";
  h.source.debug = {
    revision: h.source.revision, status: "succeeded", sampled: true, records_read: 9,
    tables: [{ table: "orders", records_read: 9, records: [{ id: 1 }] }, { table: "items", records_read: 0 }],
  };
  const html = h.run("sourceDebugResults()");
  assert.match(html, /抽样通过/);
  assert.match(html, /2 张表中有 1 张返回记录/);
  assert.match(html, /读取 9 条，预览 1 条/);
  assert.doesNotMatch(html, /最多保留 50/);
  assert.equal(h.run("sourceCanPublish()"), true);
  h.ui.dirty = true;
  assert.equal(h.run("sourceCanPublish()"), false);
  assert.match(h.run("sourceDebugResults()"), /草稿已变化/);
});

test("background refresh keeps a dirty editor bound to its original revision", async () => {
  const app = fs.readFileSync(path.join(__dirname, "../src/connector_demo/web/static/app.js"), "utf8");
  const requests = [];
  const current = { id: "crm", name: "CRM", code: "old", configuration: {}, revision: "r1", batch_size: 100 };
  const context = vm.createContext({
    location: { hash: "#sources/crm" }, window: { addEventListener() {} },
    document: { addEventListener() {}, getElementById() { return {}; } },
    setTimeout, clearTimeout,
    async fetch(endpoint, options) {
      if (options.method === "POST") {
        requests.push(JSON.parse(options.body));
        return { ok: false, json: async () => ({ error: "版本已变化" }) };
      }
      return { ok: true, json: async () => endpoint === "/api/catalog" ? { sources: [], sync_tables: [], active_runs: [] } : { ...current } };
    },
  });
  const run = code => vm.runInContext(code, context);
  const startup = run(app);
  run("render = () => {}; schedulePoll = () => {};");
  await startup;
  run('ui.dirty = true; ui.draft.code = "my edits"');
  current.revision = "r2";
  await run("loadView()");
  await assert.rejects(run("saveSource(false)"), /版本已变化/);
  assert.equal(requests[0].expected_revision, "r1");
  assert.equal(requests[0].code, "my edits");
  assert.equal(run("ui.dirty"), true);
});
