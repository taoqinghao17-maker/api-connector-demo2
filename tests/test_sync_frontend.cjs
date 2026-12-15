const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "../src/connector_demo/web/static/sync-ui.js"), "utf8");

function createHarness(options = {}) {
  const source = {
    id: "orders-source", name: "订单 API", table_count: 4,
    tables: [
      { table: "orders", columns: { id: "STRING", updated_at: "STRING" }, json_columns: { id: "STRING", updated_at: "STRING", items: "JSON", payments: "JSON" }, primary_key: ["id"], sync_type: "incremental", table_role: "MAIN", incremental: { cursor_field: "updated_at", cursor_type: "TIMESTAMP", start_position: "2026-01-01T00:00:00Z" } },
      { table: "items", columns: { order_id: "STRING", line_id: "STRING" }, primary_key: ["order_id", "line_id"], parent: "orders", root_table: "orders", parent_key: { order_id: "id" }, table_role: "SUB", sync_type: "incremental", field_roles: { order_id: "MAIN_TABLE_KEY", line_id: "SUB_TABLE_KEY" } },
      { table: "payments", columns: { order_id: "STRING", amount: "DOUBLE" }, primary_key: [], parent: "orders", root_table: "orders", parent_key: { order_id: "id" }, table_role: "SUB", sync_type: "incremental" },
      { table: "users", columns: { name: "STRING" }, primary_key: [], sync_type: "full_refresh" },
    ],
  };
  source.published = { revision: "published-v1", tables: source.tables };
  const listeners = {};
  const calls = [];
  const elements = new Map();
  function element(id) {
    if (!elements.has(id)) elements.set(id, { innerHTML: "", value: "", focus() {}, setSelectionRange() {}, insertAdjacentHTML(position, html) { context.modalRoot.innerHTML += html; } });
    return elements.get(id);
  }
  const ui = { catalog: { sources: [source], sync_tables: [] }, table: null, runs: [], treeSearch: "", openTables: [], creation: null };
  const context = vm.createContext({
    ui,
    main: { innerHTML: "", querySelector: element },
    modalRoot: { innerHTML: "", querySelector: element, querySelectorAll() { return []; } },
    document: {
      activeElement: null, body: { classList: { remove() {} } },
      addEventListener(name, callback) { (listeners[name] ||= []).push(callback); },
      getElementById: element,
    },
    tableInfo() {}, tableRuns() {}, preparationPage() {}, newTableDialog() {}, runDialog() {}, action() {},
    sourceUIAction() { return false; }, icon(name) { return `<i>${name}</i>`; },
    escapeHTML(value) { return String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;"); },
    empty(title) { return title; }, notice(text) { return `<p>${text}</p>`; },
    button(label, action, kind = "", attributes = "") { return `<button data-action="${action}" ${attributes}>${label}</button>`; },
    dateTime(value) { return value || "—"; }, duration() { return "1s"; }, status(value) { return value; }, tabs() { return ""; },
    closeDialog() { ui.modal = null; }, dialog() {}, toast() {}, loadView() {}, navigate() {}, pretty: JSON.stringify,
    async api(endpoint, payload) {
      calls.push({ endpoint, payload });
      if (options.onApi) return options.onApi(endpoint, payload);
      if (endpoint.endsWith("/sync-parameters")) return { revision: source.published.revision, parameters: options.parameters || {} };
      if (endpoint === "/api/sync-tables/batch") return { tables: payload.tables.map((table, index) => ({ ...table, id: `created-${index}` })) };
      return ui.catalog;
    },
  });
  vm.runInContext(script, context);
  const run = code => vm.runInContext(code, context);
  function dispatch(name, target) { return Promise.all((listeners[name] || []).map(listener => listener({ target, isComposing: false }))); }
  function open() { return run('newTableDialog("orders-source")'); }
  return { source, ui, calls, context, elements, run, dispatch, open };
}

test("the source dropdown excludes never-published connectors even if a draft has discovered tables", () => {
  const harness = createHarness();
  harness.ui.catalog.sources.push({ id: "draft-source", name: "仅草稿连接器", table_count: 1, tables: [{ table: "draft_only", columns: {} }], published: null });
  harness.run("newTableDialog()");
  assert.match(harness.context.modalRoot.innerHTML, /<option value="orders-source"/);
  assert.doesNotMatch(harness.context.modalRoot.innerHTML, /draft-source|仅草稿连接器|· 未发布/);
});

test("an unpublished source cannot be preselected or selected through a stale control", () => {
  const harness = createHarness();
  harness.source.published = null;
  harness.run('newTableDialog("orders-source", "orders")');
  assert.equal(harness.ui.creation.sourceId, "");
  assert.equal(harness.ui.creation.selected.length, 0);
  assert.match(harness.context.modalRoot.innerHTML, /暂无已发布的来源连接/);
  assert.match(harness.context.modalRoot.innerHTML, /前往数据源管理/);
  harness.dispatch("change", { id: "creation-source", value: "orders-source", dataset: {} });
  assert.equal(harness.ui.creation.sourceId, "");
  assert.doesNotMatch(harness.context.modalRoot.innerHTML, /<option value="orders-source"/);
});

test("published connectors with newer drafts remain selectable and expose only published tables", async () => {
  const harness = createHarness();
  harness.source.revision = "draft-v2";
  harness.source.tables = [{ table: "draft_only", columns: { draft_field: "STRING" }, sync_type: "full_refresh" }];
  harness.source.table_count = 1;
  await harness.open();
  assert.equal(harness.ui.creation.sourceId, harness.source.id);
  assert.match(harness.context.modalRoot.innerHTML, /<option value="orders-source" selected/);
  const picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
  assert.match(picker, /data-pick-table="orders"/);
  assert.match(picker, /data-pick-table="items"/);
  assert.doesNotMatch(picker, /draft_only|draft_field/);
  harness.ui.creation.checked = ["items"];
  await harness.run('action("add-source-tables", {dataset:{}})');
  assert.deepEqual(Array.from(harness.ui.creation.selected, table => table.source_table), ["orders", "items"]);
  assert.equal(harness.ui.creation.selected[0].start_position, "2026-01-01T00:00:00Z");
  assert.match(harness.context.modalRoot.innerHTML, /updated_at/);
  assert.doesNotMatch(harness.context.modalRoot.innerHTML, /draft_only|draft_field/);
});

test("selecting a child selects its parent without selecting sibling arrays", async () => {
  const harness = createHarness();
  await harness.open();
  harness.dispatch("change", { dataset: { pickTable: "items" }, checked: true });
  assert.deepEqual(Array.from(harness.ui.creation.checked), ["orders", "items"]);
  assert.doesNotMatch(harness.context.modalRoot.innerHTML, /每张表独立保存/);
});

test("unselecting a parent also removes its pending children", async () => {
  const harness = createHarness();
  await harness.open();
  harness.dispatch("change", { dataset: { pickTable: "items" }, checked: true });
  harness.dispatch("change", { dataset: { pickTable: "orders" }, checked: false });
  assert.equal(harness.ui.creation.checked.length, 0);
});

test("adding a child creates an ordered parent and child draft", async () => {
  const harness = createHarness();
  await harness.open();
  harness.ui.creation.checked = ["items"];
  await harness.run('action("add-source-tables", {dataset:{}})');
  assert.deepEqual(Array.from(harness.ui.creation.selected, table => table.source_table), ["orders", "items"]);
  assert.equal(harness.ui.creation.selected[0].start_position, "2026-01-01T00:00:00Z");
  harness.ui.creation.active = "items";
  harness.run("renderTableCreation()");
  assert.match(harness.context.modalRoot.innerHTML, /继承主表/);
  assert.match(harness.context.modalRoot.innerHTML, /先删后插/);
  assert.doesNotMatch(harness.context.modalRoot.innerHTML, /id="creation-start-position"/);
});

test("a main draft cannot be removed while its child remains", async () => {
  const harness = createHarness();
  await harness.open();
  harness.ui.creation.checked = ["items"];
  await harness.run('action("add-source-tables", {dataset:{}})');
  await harness.run('action("remove-creation-table", {dataset:{value:"orders"}})');
  assert.equal(harness.ui.creation.selected.length, 2);
});

test("turning splitting off keeps customized main settings and exposes JSON columns", async () => {
  const harness = createHarness();
  await harness.open();
  harness.ui.creation.checked = ["items"];
  await harness.run('action("add-source-tables", {dataset:{}})');
  harness.ui.creation.selected[0].name = "销售订单";
  harness.ui.creation.selected[0].start_position = "2026-03-01T00:00:00Z";
  harness.ui.creation.active = "items";
  harness.dispatch("change", { id: "split-subtables", checked: false });
  assert.equal(harness.ui.creation.subtableMode, "AS_JSON");
  assert.deepEqual(Array.from(harness.ui.creation.selected, table => table.source_table), ["orders"]);
  assert.equal(harness.ui.creation.selected[0].name, "销售订单");
  assert.equal(harness.ui.creation.selected[0].start_position, "2026-03-01T00:00:00Z");
  assert.match(harness.context.modalRoot.innerHTML, /保留为 JSON 字段/);
  assert.match(harness.context.modalRoot.innerHTML, /items/);
  const picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
  assert.doesNotMatch(picker, /data-pick-table="items"/);
  assert.match(picker, /role="switch"/);
});

test("published source tables already used elsewhere remain available for another instance", async () => {
  const harness = createHarness();
  await harness.open();
  harness.ui.catalog.sync_tables.push({ id: "existing", source_id: harness.source.id, source_table: "orders", subtable_mode: "AS_SUBTABLE" });
  const picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
  const checkbox = picker.match(/<input[^>]+data-pick-table="orders"[^>]*>/)[0];
  assert.doesNotMatch(checkbox, /disabled/);
});

test("creation sends one atomic batch containing split mode and custom start position", async () => {
  const harness = createHarness();
  await harness.open();
  harness.ui.creation.checked = ["items"];
  await harness.run('action("add-source-tables", {dataset:{}})');
  await harness.run('action("create-selected-tables", {dataset:{}})');
  const request = harness.calls.find(call => call.endpoint === "/api/sync-tables/batch");
  assert.equal(request.payload.subtable_mode, "AS_SUBTABLE");
  assert.equal(request.payload.tables.length, 2);
  assert.equal(request.payload.tables[0].start_position, "2026-01-01T00:00:00Z");
  assert.equal(harness.calls.filter(call => call.endpoint === "/api/sync-tables").length, 0);
});

test("a failed batch preserves all draft settings and displays the actual error", async () => {
  const harness = createHarness({ onApi: async endpoint => {
    if (endpoint.endsWith("/sync-parameters")) return { revision: "published-v1", parameters: {} };
    throw new Error("游标起点无效");
  } });
  await harness.open();
  harness.ui.creation.checked = ["items"];
  await harness.run('action("add-source-tables", {dataset:{}})');
  await harness.run('action("create-selected-tables", {dataset:{}})');
  assert.equal(harness.ui.creation.selected.length, 2);
  assert.equal(harness.ui.creation.saving, false);
  assert.match(harness.context.modalRoot.innerHTML, /游标起点无效/);
});

test("numeric cursor starts are serialized as numbers", async () => {
  const harness = createHarness();
  harness.source.tables[0].incremental = { cursor_field: "sequence", cursor_type: "NUMERIC", start_position: 0 };
  await harness.open();
  harness.ui.creation.checked = ["orders"];
  await harness.run('action("add-source-tables", {dataset:{}})');
  harness.ui.creation.selected[0].start_position = "12";
  await harness.run('action("create-selected-tables", {dataset:{}})');
  assert.equal(harness.calls.find(call => call.endpoint === "/api/sync-tables/batch").payload.tables[0].start_position, 12);
});

test("a custom timestamp start entered in the form reaches creation and explains resume priority", async () => {
  const harness = createHarness();
  await harness.open();
  harness.ui.creation.checked = ["orders"];
  await harness.run('action("add-source-tables", {dataset:{}})');
  assert.match(harness.context.modalRoot.innerHTML, /aria-label="游标起点"/);
  assert.match(harness.context.modalRoot.innerHTML, /没有已保存断点时使用此起点/);
  await harness.dispatch("input", {id: "creation-start-position", value: "2026-06-01T00:00:00+08:00"});
  await harness.run('action("create-selected-tables", {dataset:{}})');
  const request = harness.calls.find(call => call.endpoint === "/api/sync-tables/batch");
  assert.equal(request.payload.tables[0].start_position, "2026-06-01T00:00:00+08:00");
});

test("ordinary tables still support full refresh and fields without a primary key", async () => {
  const harness = createHarness();
  await harness.open();
  const rules = harness.run('synchronizationRules(ui.catalog.sources[0].tables[3], {creation:true})');
  assert.match(rules, /全量读取/);
  assert.match(rules, /替换完整快照/);
  assert.doesNotMatch(rules, /继承主表/);
  assert.match(harness.run('fieldDetails(ui.catalog.sources[0].tables[3])'), /普通字段/);
});

test("child fields expose their association and row identity roles", () => {
  const harness = createHarness();
  const fields = harness.run('fieldDetails(ui.catalog.sources[0].tables[1])');
  assert.match(fields, /父子关联键/);
  assert.match(fields, /明细标识/);
});

test("searching for a child keeps its parent visible", async () => {
  const harness = createHarness();
  await harness.open();
  harness.ui.creation.pickerSearch = "items";
  const picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
  assert.match(picker, /data-pick-table="orders"/);
  assert.match(picker, /data-pick-table="items"/);
  assert.doesNotMatch(picker, /data-pick-table="payments"/);
});

test("child details inherit the actual configured main start position", () => {
  const harness = createHarness();
  harness.ui.table = { source_id: harness.source.id, source_table: "items", schema: harness.source.tables[1], parent_sync_table_id: "main-instance" };
  harness.ui.catalog.sync_tables = [{ id: "main-instance", start_position: "2026-05-01T00:00:00Z" }];
  const rules = harness.run("synchronizationRules()");
  assert.match(rules, /2026-05-01T00:00:00Z/);
  assert.doesNotMatch(rules, /2026-01-01T00:00:00Z/);
});

test("JSON mode is sent to the backend with only main output tables", async () => {
  const harness = createHarness();
  await harness.open();
  harness.ui.creation.checked = ["items"];
  await harness.run('action("add-source-tables", {dataset:{}})');
  harness.dispatch("change", { id: "split-subtables", checked: false });
  await harness.run('action("create-selected-tables", {dataset:{}})');
  const request = harness.calls.find(call => call.endpoint === "/api/sync-tables/batch");
  assert.equal(request.payload.subtable_mode, "AS_JSON");
  assert.deepEqual(Array.from(request.payload.tables, table => table.source_table), ["orders"]);
});

test("asset tree groups main and child instances and labels JSON instances", () => {
  const harness = createHarness();
  harness.ui.catalog.sync_tables = [
    { id: "child", name: "订单明细", source_id: harness.source.id, source_table: "items", parent_sync_table_id: "main" },
    { id: "main", name: "订单", source_id: harness.source.id, source_table: "orders", table_role: "MAIN" },
    { id: "json", name: "订单JSON", source_id: harness.source.id, source_table: "orders", table_role: "MAIN", subtable_mode: "AS_JSON" },
  ];
  harness.run("preparationPage()");
  const tree = harness.elements.get(".asset-tree").innerHTML;
  assert.ok(tree.indexOf('data-id="main"') < tree.indexOf('data-id="child"'));
  assert.match(tree, /asset-row is-child/);
  assert.match(tree, /json-role">JSON/);
});

test("the picker matches online labels without adding mode badges to ordinary or JSON tables", async () => {
  const harness = createHarness();
  await harness.open();
  let picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
  assert.match(picker, /picker-info-banner/);
  assert.match(picker, /picker-toolbar-divider/);
  assert.match(picker, /拆分子表说明/);
  assert.match(picker, /不支持添加重复的表/);
  assert.doesNotMatch(picker, /class="badge"|json-role/);
  harness.ui.creation.subtableMode = "AS_JSON";
  picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
  assert.doesNotMatch(picker, /json-role|>JSON<|table-role/);
});

test("ordinary published tables hide the entire split control and parent notice", async () => {
  const harness = createHarness();
  harness.source.published.tables = [harness.source.tables[3]];
  await harness.open();
  const picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
  assert.doesNotMatch(picker, /picker-info-banner|picker-toolbar-divider|split-table-name|picker-help|split-table-control|split-subtables|选择子表/);
  assert.match(picker, /source-table-picker/);
  assert.match(picker, /data-pick-table="users"/);
  assert.match(picker, /id="source-picker-search"/);
  assert.equal(harness.ui.creation.subtableMode, "AS_SUBTABLE");
  harness.dispatch("change", { dataset: { pickTable: "users" }, checked: true });
  await harness.run('action("add-source-tables", {dataset:{}})');
  assert.deepEqual(Array.from(harness.ui.creation.selected, table => table.source_table), ["users"]);
  assert.doesNotMatch(harness.context.modalRoot.innerHTML, /json-role|保留为 JSON 字段|拆分为独立子表/);
});

test("split controls use the complete published relationship regardless of search and JSON mode", async () => {
  const harness = createHarness();
  harness.source.tables = [{ table: "draft_ordinary", columns: {}, sync_type: "full_refresh" }];
  await harness.open();
  for (const search of ["users", "no_matching_table"]) {
    harness.ui.creation.pickerSearch = search;
    harness.ui.creation.subtableMode = "AS_JSON";
    const picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
    assert.match(picker, /picker-info-banner/);
    assert.match(picker, /picker-toolbar-divider/);
    assert.match(picker, /拆分子表说明/);
    assert.match(picker, /id="split-subtables"/);
    assert.doesNotMatch(picker, /id="split-subtables"[^>]*checked/);
    assert.doesNotMatch(picker, /data-pick-table="items"|draft_ordinary/);
  }
  harness.dispatch("change", { id: "split-subtables", checked: true });
  assert.equal(harness.ui.creation.subtableMode, "AS_SUBTABLE");
  harness.ui.creation.pickerSearch = "";
  const picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
  assert.match(picker, /id="split-subtables"[^>]*checked/);
  assert.match(picker, /data-pick-table="items"/);
});

test("the category checkbox selects all available tables and reflects a partial selection", async () => {
  const harness = createHarness();
  await harness.open();
  harness.dispatch("change", { dataset: { pickTable: "items" }, checked: true });
  let picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
  assert.match(picker, /data-pick-group="all"[^>]*aria-checked="mixed"/);
  assert.match(picker, /已选：<span id="picker-count">2/);
  harness.dispatch("change", { dataset: { pickGroup: "all" }, checked: true });
  assert.deepEqual(Array.from(harness.ui.creation.checked), ["orders", "items", "payments", "users"]);
  picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
  assert.match(picker, /data-pick-group="all"[^>]*checked/);
  assert.doesNotMatch(picker, /data-picker-indeterminate/);
  harness.dispatch("change", { dataset: { pickGroup: "all" }, checked: false });
  assert.equal(harness.ui.creation.checked.length, 0);
});

test("the category can collapse and reopen without losing checks", async () => {
  const harness = createHarness();
  await harness.open();
  await harness.run('action("select-source-tables", {dataset:{}})');
  harness.dispatch("change", { dataset: { pickTable: "items" }, checked: true });
  await harness.run('action("toggle-picker-group", {dataset:{}})');
  assert.doesNotMatch(harness.context.modalRoot.innerHTML, /data-pick-table=/);
  assert.equal(harness.ui.creation.checked.length, 2);
  await harness.run('action("toggle-picker-group", {dataset:{}})');
  assert.match(harness.context.modalRoot.innerHTML, /data-pick-table="items"[^>]*checked/);
});

test("the main-table arrow collapses only its children and search temporarily reveals matching descendants", async () => {
  const harness = createHarness();
  await harness.open();
  await harness.run('action("select-source-tables", {dataset:{}})');
  await harness.run('action("toggle-picker-table", {dataset:{value:"orders"}})');
  assert.doesNotMatch(harness.context.modalRoot.innerHTML, /data-pick-table="items"/);
  assert.match(harness.context.modalRoot.innerHTML, /data-pick-table="users"/);
  harness.ui.creation.pickerSearch = "items";
  let picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
  assert.match(picker, /data-pick-table="orders"/);
  assert.match(picker, /data-pick-table="items"/);
  assert.match(picker, /data-action="clear-picker-search"/);
  await harness.run('action("clear-picker-search", {dataset:{}})');
  assert.equal(harness.ui.creation.pickerSearch, "");
  picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
  assert.doesNotMatch(picker, /data-pick-table="items"/);
});

test("switching split mode clears temporary picker checks but preserves configured main drafts", async () => {
  const harness = createHarness();
  await harness.open();
  harness.ui.creation.checked = ["items"];
  await harness.run('action("add-source-tables", {dataset:{}})');
  harness.ui.creation.selected[0].name = "销售订单";
  harness.ui.creation.selected[0].start_position = "2026-02-01T00:00:00Z";
  harness.ui.creation.checked = ["payments"];
  harness.dispatch("change", { id: "split-subtables", checked: false });
  assert.equal(harness.ui.creation.checked.length, 0);
  assert.equal(harness.ui.creation.selected[0].name, "销售订单");
  assert.equal(harness.ui.creation.selected[0].start_position, "2026-02-01T00:00:00Z");
});

test("already-added parents remain disabled only while a selectable child still needs them", async () => {
  const harness = createHarness();
  await harness.open();
  harness.ui.creation.checked = ["items"];
  await harness.run('action("add-source-tables", {dataset:{}})');
  let picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
  assert.match(picker, /data-pick-table="orders"[^>]*disabled/);
  assert.doesNotMatch(picker, /data-pick-table="items"/);
  assert.match(picker, /data-pick-table="payments"/);
  harness.ui.creation.checked = ["payments"];
  await harness.run('action("add-source-tables", {dataset:{}})');
  picker = harness.run('sourceTablePicker(ui.catalog.sources[0])');
  assert.doesNotMatch(picker, /data-pick-table="orders"/);
});

test("selecting a parameterized connector uses datasource parameters without a popup or metadata request", async () => {
  const harness = createHarness({ parameters: { credential: { type: "secret", required: true } } });
  harness.source.configuration = { credential: "saved-datasource-secret" };
  harness.run("newTableDialog()");
  await harness.dispatch("change", { id: "creation-source", value: harness.source.id, dataset: {} });
  assert.equal(harness.ui.creation.sourceRevision, "published-v1");
  assert.doesNotMatch(harness.context.modalRoot.innerHTML, /creation-parameters-dialog|填写连接参数|修改连接参数|saved-datasource-secret/);
  assert.equal(harness.calls.length, 0);
  await harness.run('action("select-source-tables", {dataset:{}})');
  assert.equal(harness.ui.creation.showPicker, true);
});

test("creation sends source revision and table options without copying datasource credentials", async () => {
  const harness = createHarness({ parameters: { api_token: { type: "secret", required: true } } });
  harness.source.configuration = { api_token: "saved-datasource-secret" };
  await harness.open();
  harness.ui.creation.checked = ["items"];
  await harness.run('action("add-source-tables", {dataset:{}})');
  await harness.run('action("create-selected-tables", {dataset:{}})');
  const request = harness.calls.find(call => call.endpoint === "/api/sync-tables/batch");
  assert.equal(request.payload.source_revision, "published-v1");
  assert.equal(request.payload.tables.length, 2);
  assert.equal(Object.hasOwn(request.payload, "configuration"), false);
  assert.doesNotMatch(JSON.stringify(harness.calls), /saved-datasource-secret|sync-parameters/);
  assert.equal(harness.source.configuration.api_token, "saved-datasource-secret");
});

test("switching datasource clears selected tables and uses the selected publication", async () => {
  const harness = createHarness();
  harness.ui.catalog.sources.push({ id: "other", name: "Other", published: { revision: "other-v1", tables: [] } });
  await harness.open();
  harness.ui.creation.selected = [{ source_table: "users", name: "用户表" }];
  await harness.dispatch("change", { id: "creation-source", value: "other", dataset: {} });
  assert.equal(harness.ui.creation.sourceId, "other");
  assert.equal(harness.ui.creation.sourceRevision, "other-v1");
  assert.equal(harness.ui.creation.selected.length, 0);
  assert.equal(harness.calls.length, 0);
  assert.doesNotMatch(harness.context.modalRoot.innerHTML, /creation-parameters-dialog/);
});

test("datasource parameter errors during creation point back to the datasource and preserve table choices", async () => {
  const harness = createHarness({ onApi: async endpoint => {
    if (endpoint === "/api/sync-tables/batch") throw new Error("请在数据源中填写连接参数并调试发布：认证 Token");
    throw new Error("Unexpected request");
  } });
  await harness.open();
  harness.ui.creation.checked = ["users"];
  await harness.run('action("add-source-tables", {dataset:{}})');
  await harness.run('action("create-selected-tables", {dataset:{}})');
  assert.equal(harness.ui.creation.saving, false);
  assert.equal(harness.ui.creation.selected[0].source_table, "users");
  assert.match(harness.context.modalRoot.innerHTML, /请在数据源中填写连接参数/);
  assert.match(harness.context.modalRoot.innerHTML, /查看连接/);
  assert.doesNotMatch(harness.context.modalRoot.innerHTML, /creation-parameters-dialog/);
});

test("integer cursors preserve signed 64-bit boundaries and reject overflow and fractions", async () => {
  for (const [raw, valid] of [["9007199254740993", true], ["9223372036854775807", true], ["-9223372036854775808", true], ["9223372036854775808", false], ["-9223372036854775809", false], ["3.2", false]]) {
    const h = createHarness();
    h.source.tables[0].incremental = { cursor_field: "sequence", cursor_type: "NUMERIC", start_position: 0 };
    h.source.tables[0].columns.sequence = "INTEGER";
    h.run('newTableDialog("orders-source", "orders")');
    h.ui.creation.selected[0].start_position = raw;
    const request = h.run('action("create-selected-tables", {dataset:{}})');
    if (valid) {
      await request;
      assert.equal(h.calls.find(c => c.endpoint.endsWith("/batch")).payload.tables[0].start_position, raw);
    } else {
      await assert.rejects(request, /整数/);
      assert.equal(h.calls.length, 0);
    }
  }
});

test("canceling a JSON mode change restores the configured child tables", async () => {
  const h = createHarness();
  h.run('newTableDialog("orders-source", "items")');
  h.ui.creation.selected[1].name = "已配置的订单明细";
  await h.run('action("select-source-tables", {dataset:{}})');
  await h.dispatch("change", { id: "split-subtables", checked: false });
  assert.equal(h.ui.creation.selected.length, 1);
  await h.run('action("close-source-picker", {dataset:{}})');
  assert.equal(h.ui.creation.selected[1].name, "已配置的订单明细");
  assert.equal(h.ui.creation.subtableMode, "AS_SUBTABLE");
  assert.equal(h.ui.creation.active, "items");
});

test("select all in a search result keeps other choices and skips unrelated tables", async () => {
  const h = createHarness();
  await h.open();
  h.ui.creation.checked = ["users"];
  h.ui.creation.pickerSearch = "items";
  await h.dispatch("change", { dataset: { pickGroup: "all" }, checked: true });
  assert.deepEqual(Array.from(h.ui.creation.checked), ["orders", "items", "users"]);
  await h.dispatch("change", { dataset: { pickGroup: "all" }, checked: false });
  assert.deepEqual(Array.from(h.ui.creation.checked), ["users"]);
});

test("migration requires explicit confirmation with the displayed publication revision", async () => {
  const h = createHarness();
  const table = { id: "sync1", source_id: h.source.id, name: "订单", source_table: "orders", schema: h.source.tables[0], migration_required: true, source_revision: "r1" };
  h.ui.catalog.sync_tables = [table];
  h.ui.table = table;
  let confirm;
  h.context.confirmDialog = (title, text, label, submit) => { confirm = submit; };
  h.context.baseAction = (name, element) => h.calls.push({ endpoint: name, id: element.dataset.id });
  h.run("preparationPage()");
  assert.match(h.context.main.innerHTML, /data-action="confirm-reinitialize"/);
  assert.doesNotMatch(h.context.main.innerHTML, /data-action="run-table"/);
  await h.run('action("confirm-reinitialize", {dataset:{id:"sync1"}})');
  assert.equal(h.calls.length, 0);
  h.ui.table.source_revision = "r2";
  await confirm();
  assert.equal(h.calls[0].endpoint, "/api/sync-tables/sync1/reinitialize");
  assert.equal(h.calls[0].payload.source_revision, "r1");
  assert.equal(h.calls[1].endpoint, "run-table");
  assert.equal(h.calls[1].id, "sync1");
});

test("rejected initialization does not run a stale publication", async () => {
  const h = createHarness({ onApi() { throw new Error("版本已变化"); } });
  h.ui.table = { id: "sync1", source_revision: "r1", migration_required: true };
  let confirm;
  h.context.confirmDialog = (title, text, label, submit) => { confirm = submit; };
  h.context.baseAction = () => assert.fail("run must not start when the publication changed");
  await h.run('action("confirm-reinitialize", {dataset:{id:"sync1"}})');
  await assert.rejects(confirm(), /版本已变化/);
  assert.equal(h.calls.length, 1);
});

test("an unavailable table keeps its preview and offers the connector instead of resetting data", () => {
  const h = createHarness();
  const table = { id: "sync1", source_id: h.source.id, name: "旧订单", source_table: "old_orders", schema: null,
    update_blocker: "当前发布版已不包含来源表「old_orders」。", migration_required: true };
  Object.assign(h.ui, { table, tableTab: "info", infoTab: "data", data: { columns: ["id"], rows: [{ id: 54321 }], count: 1 } });
  h.ui.catalog.sync_tables = [table];
  h.run("preparationPage()");
  assert.match(h.context.main.innerHTML, /54321/);
  assert.match(h.context.main.innerHTML, /查看连接器/);
  assert.match(h.context.main.innerHTML, /old_orders/);
  assert.doesNotMatch(h.context.main.innerHTML, /重新初始化|data-action="run-table"|增量同步表/);
});
