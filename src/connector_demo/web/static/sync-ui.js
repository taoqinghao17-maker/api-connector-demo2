"use strict";

ui.openTables = [];
ui.previewSearch = "";
ui.previewPage = 1;
ui.previewSize = 20;
ui.runFilter = "all";
ui.creation = null;

const tableImage = () => '<img class="table-glyph" src="/assets/sync-table.svg" alt="">';
const sourceById = identifier => ui.catalog.sources.find(source => source.id === identifier);
const publishedSyncSourceById = identifier => ui.catalog.sources.find(source => source.id === identifier && source.published);
const syncSourceSchemas = source => source?.published?.tables || [];
const typeMark = type => `<span class="type-mark ${["INTEGER", "DOUBLE"].includes(type) ? "number" : ""}">${escapeHTML(({ INTEGER: "#", DOUBLE: "#", BOOLEAN: "◉", JSON: "{}" })[type] || "T")}</span>`;

function sourceSchema(table) {
  return table?.schema || syncSourceSchemas(sourceById(table?.source_id)).find(schema => schema.table === table.source_table);
}

function schemaRole(schema, source) {
  if (schema?.parent || schema?.table_role === "SUB") return "SUB";
  if (schema?.table_role === "MAIN" || syncSourceSchemas(source).some(table => table.parent === schema?.table)) return "MAIN";
  return "NORMAL";
}

function roleBadge(schema, source) {
  const role = schemaRole(schema, source);
  return role === "NORMAL" ? "" : `<span class="table-role ${role === "MAIN" ? "main-role" : "sub-role"}">${role === "MAIN" ? "主表" : "子表"}</span>`;
}

function orderedSchemas(source) {
  const tables = syncSourceSchemas(source);
  const children = new Map();
  for (const schema of tables) {
    if (!children.has(schema.parent)) children.set(schema.parent, []);
    children.get(schema.parent).push(schema);
  }
  const result = [];
  const visited = new Set();
  function append(schema) {
    if (visited.has(schema.table)) return;
    visited.add(schema.table);
    result.push(schema);
    children.get(schema.table)?.forEach(append);
  }
  tables.filter(schema => !schema.parent).forEach(append);
  tables.forEach(append);
  return result;
}

function orderedCreationTables(source, selected) {
  const positions = new Map(orderedSchemas(source).map((schema, index) => [schema.table, index]));
  return [...selected].sort((left, right) => (positions.get(left.source_table) ?? Infinity) - (positions.get(right.source_table) ?? Infinity));
}

function creationTable(source, tableName) {
  const schema = syncSourceSchemas(source).find(table => table.table === tableName);
  const result = { source_table: tableName, name: `${tableName}_同步表`, description: "" };
  if (!schema?.parent && schema?.incremental?.start_position !== undefined) result.start_position = schema.incremental.start_position;
  return result;
}

function effectiveSchema(schema, mode) {
  return mode === "AS_JSON" && schema?.json_columns ? { ...schema, columns: schema.json_columns } : schema;
}

function selectedWithParents(source, names) {
  const selected = new Set(names);
  for (const name of names) {
    let schema = syncSourceSchemas(source).find(table => table.table === name);
    const visited = new Set();
    while (schema?.parent && !visited.has(schema.parent)) {
      visited.add(schema.parent);
      selected.add(schema.parent);
      schema = syncSourceSchemas(source).find(table => table.table === schema.parent);
    }
  }
  return orderedSchemas(source).filter(schema => selected.has(schema.table)).map(schema => schema.table);
}

function cursorPosition(value) {
  if (value === undefined || value === null || value === "") return "连接器默认位置";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

function fieldDetails(schema, showSource = false) {
  if (!schema) return empty("尚无已发布字段", "请在数据源中调试并发布连接器。");
  return `<div class="field-grid"><table class="data-table"><thead><tr><th class="row-number"></th>${showSource ? "<th>来源字段</th>" : ""}<th>同步表字段</th><th>类型</th><th>主键</th><th>字段角色</th></tr></thead><tbody>${Object.entries(schema.columns).map(([name, type], index) => {
    const role = schema.field_roles?.[name];
    const parentKey = role === "MAIN_TABLE_KEY" || Object.hasOwn(schema.parent_key || {}, name);
    const rowKey = role === "SUB_TABLE_KEY";
    return `<tr><td class="row-number">${index + 1}</td>${showSource ? `<td>${typeMark(type)}${escapeHTML(name)}</td>` : ""}<td>${typeMark(type)}${escapeHTML(name)}</td><td>${escapeHTML(type)}</td><td>${(schema.primary_key || []).includes(name) ? '<span class="primary-key" title="主键">⚿</span>' : "—"}</td><td>${parentKey ? '<span class="field-role">父子关联键</span>' : rowKey ? '<span class="field-role">明细标识</span>' : '<span class="muted">普通字段</span>'}</td></tr>`;
  }).join("")}</tbody></table></div>`;
}

function synchronizationRules(schema = ui.table?.schema, options = {}) {
  const source = options.source || sourceById(ui.table?.source_id);
  const parent = schema?.parent && syncSourceSchemas(source).find(table => table.table === schema.parent);
  const effective = parent || schema;
  if (!effective) return '<span class="muted">当前发布版没有对应的来源表。</span>';
  const fullRefresh = effective?.sync_type === "full_refresh";
  const incremental = effective?.incremental;
  const parentDraft = schema?.parent && ui.creation?.selected.find(table => table.source_table === schema.parent);
  const parentInstance = schema?.parent && ui.catalog.sync_tables.find(table => table.id === ui.table?.parent_sync_table_id);
  const configured = options.current?.start_position ?? (options.creation ? parentDraft?.start_position : ui.table?.start_position ?? parentInstance?.start_position) ?? incremental?.start_position;
  const association = Object.keys(schema?.parent_key || {});
  const writeRule = schema?.parent && !fullRefresh
    ? `按主表关联键${association.length ? `“${association.join("、")}”` : ""}先删后插更新数据`
    : fullRefresh ? "成功后替换完整快照，失败保留旧数据"
      : effective?.primary_key?.length ? "按主键更新数据，写入成功后保存进度" : "追加写入，失败重试可能产生重复记录";
  const positionInput = options.creation && !schema?.parent && incremental
    ? `<input class="input cursor-position-input" id="creation-start-position" aria-label="游标起点" aria-describedby="creation-start-position-hint" value="${escapeHTML(configured ?? "")}" placeholder="${incremental.cursor_type === "NUMERIC" ? "请输入数值起点" : "请输入带时区的时间，例如 2026-01-01T00:00:00Z"}"><small class="cursor-position-hint" id="creation-start-position-hint">可覆盖连接器默认值。没有已保存断点时使用此起点，后续从已保存断点继续。</small>`
    : escapeHTML(cursorPosition(configured));
  const mode = options.creation ? ui.creation?.subtableMode : ui.table?.subtable_mode;
  const structureRule = !schema?.parent && schemaRole(schema, source) === "MAIN" ? `<div><strong>嵌套数组</strong><span>${mode === "AS_JSON" ? "保留为 JSON 字段" : "拆分为独立子表"}</span></div>` : "";
  const partition = effective?.partition_key;
  const version = effective?.version_field;
  const extraRules = [
    [partition, "分片字段", "各分片独立保存进度"], [version, "版本字段", "旧版本不会覆盖新数据"]
  ].filter(([field]) => field).map(([field, label, hint]) =>
    '<div><strong>' + label + '</strong><span><code>' + escapeHTML(field) + '</code> · ' + hint + '</span></div>').join("");
  const rules = `<div class="sync-rules"><div><strong>读取方式</strong><span>${fullRefresh ? "全量读取" : "增量读取"}</span></div>${structureRule}${!fullRefresh ? incremental ? `<div><strong>游标字段</strong><span><code>${escapeHTML(incremental.cursor_field)}</code><span class="cursor-type">${incremental.cursor_type === "NUMERIC" ? "数值" : "时间"}</span></span></div><div><strong>游标起点</strong><span>${positionInput}</span></div>` : `<div><strong>增量进度</strong><span>由连接器维护自定义断点</span></div>` : ""}${extraRules}<div><strong>写入方式</strong><span>${writeRule.startsWith("按主表") ? escapeHTML(writeRule) : writeRule}</span></div></div>`;
  return schema?.parent ? `<details class="sync-inheritance"><summary><span>继承主表</span>${icon("chevron-down")}</summary><div class="inheritance-source">主表：<code>${escapeHTML(schema.parent)}</code> · 共用读取、同步配置和断点</div>${rules}</details>` : rules;
}

function tableMetadata() {
  const table = ui.table;
  const schema = sourceSchema(table);
  const source = sourceById(table.source_id);
  const related = table.related_tables || [];
  return `<aside class="table-metadata"><div class="metadata-item"><label>表类型</label><span>${tableImage()}${!schema ? "来源表不可用" : schema.sync_type === "full_refresh" ? "全量同步表" : "增量同步表"}${roleBadge(schema, source)}</span></div>${related.length > 1 ? `<div class="metadata-item related-table-links"><label>共同更新的主子表</label>${related.map(item => button(item.name, "open-table", "text", `data-id="${item.id}"`)).join("")}<p>任一表更新时，整组共同取数并维护进度。</p></div>` : ""}<div class="metadata-item"><label>责任人</label><span><i class="person-avatar">本</i>本地用户</span></div><div class="metadata-item"><label>创建人</label><span><i class="person-avatar">本</i>本地用户</span></div><div class="metadata-item"><label>创建时间</label><span>${icon("clock")}${dateTime(table.created_at)}</span></div><div class="metadata-item"><label>最近编辑时间</label><span>${icon("clock")}${dateTime(table.last_edited_at || table.created_at)}</span></div><div class="metadata-item separated"><label>最近成功更新时间</label><span>${icon("clock")}${dateTime(table.last_success_at)}</span></div><div class="metadata-item"><label>数据目录位置</label><span>全部数据</span></div><div class="metadata-item"><label>描述${button("", "edit-description", "ghost icon-only", 'aria-label="编辑描述"', "edit")}</label><p>${escapeHTML(table.description || "—")}</p></div></aside>`;
}

function previewTable() {
  const data = ui.data || { columns: [], rows: [], count: 0 };
  const keyword = ui.previewSearch.toLowerCase();
  const rows = data.rows.filter(row => !keyword || data.columns.some(name => String(typeof row[name] === "object" ? JSON.stringify(row[name]) : row[name] ?? "").toLowerCase().includes(keyword)));
  const pages = Math.max(1, Math.ceil(rows.length / ui.previewSize));
  ui.previewPage = Math.max(1, Math.min(ui.previewPage, pages));
  const selected = rows.slice((ui.previewPage - 1) * ui.previewSize, ui.previewPage * ui.previewSize);
  return `<div class="preview-grid"><div class="grid-scroller"><table class="data-table preview-data"><thead><tr>${data.columns.map(name => `<th>${typeMark(ui.table.schema?.columns[name])}${escapeHTML(name)}</th>`).join("")}</tr></thead><tbody>${selected.map(row => `<tr>${data.columns.map(name => `<td title="${escapeHTML(typeof row[name] === "object" ? JSON.stringify(row[name]) : row[name])}">${row[name] === null ? '<span class="muted">NULL</span>' : escapeHTML(typeof row[name] === "object" ? JSON.stringify(row[name]) : row[name])}</td>`).join("")}</tr>`).join("")}</tbody></table>${!selected.length ? `<div class="preview-empty"><img src="/assets/select-table.svg" alt=""><p>${keyword ? "没有匹配的数据" : "暂无数据"}</p>${!keyword && !ui.table.update_blocker && ui.table.schema ? '<span>点击右上角“更新”读取来源数据</span>' : ""}</div>` : ""}</div><div class="grid-pagination"><select class="select" id="preview-page-size" aria-label="每页条数">${[20, 50, 100].map(size => `<option value="${size}" ${size === ui.previewSize ? "selected" : ""}>${size} 条/页</option>`).join("")}</select><span>共 ${keyword ? rows.length : data.count} 条${data.count > data.rows.length ? ` · 预览前 ${data.rows.length} 条` : ""}</span><span class="spacer"></span>${button("", "preview-first", "icon-only", `aria-label="第一页" ${ui.previewPage === 1 ? "disabled" : ""}`, "arrow-left")}${button("", "preview-previous", "icon-only", `aria-label="上一页" ${ui.previewPage === 1 ? "disabled" : ""}`, "chevron")}<span class="page-current">${ui.previewPage}</span><span>/ ${pages}</span>${button("", "preview-next", "icon-only", `aria-label="下一页" ${ui.previewPage === pages ? "disabled" : ""}`, "chevron")}</div></div>`;
}

function tableInfo() {
  const table = ui.table;
  if (ui.infoTab === "schema") return `<div class="fields-panel"><div class="section-toolbar"><strong>字段详情</strong><span class="spacer"></span><span class="muted">${Object.keys(table.schema?.columns || {}).length} 个字段</span></div>${fieldDetails(table.schema)}<p class="editor-hint">字段由已发布版本的 Table.schema 声明，修改后需重新调试并发布。</p></div>`;
  if (ui.infoTab === "config") return `<div class="sync-config-detail"><div class="form-detail-row"><label>来源连接</label><div>${button(table.source_name, "open-source", "text", `data-id="${table.source_id}"`)}<p>Python API 连接器</p></div></div><div class="form-detail-row"><label>来源表</label><div><code>${escapeHTML(table.source_table)}</code>${roleBadge(table.schema, sourceById(table.source_id))}</div></div><div class="form-detail-row"><label>数据同步逻辑</label><div>${synchronizationRules()}</div></div><div class="form-detail-row"><label>同步目标</label><div><span>${icon("database")} 本地 SQLite · ${escapeHTML(table.target_table)}</span><p class="path-text">${escapeHTML(table.destination)}</p></div></div><div class="form-detail-row"><label>字段映射</label><div class="mapping-detail">${fieldDetails(table.schema, true)}</div></div><div class="form-detail-row"><label>同步断点</label><div>${button("查看已确认断点", "show-state", "text", "", "clock")}<p>${table.related_tables?.length > 1 ? "主表与选中的子表共用断点，相关数据成功写入后才确认。" : "记录成功写入后才确认同步进度。"}</p></div></div></div>`;
  return previewTable();
}

function tableRuns() {
  const runs = ui.runs.filter(run => ui.runFilter === "all" || run.status === ui.runFilter);
  return `<div class="run-history">${ui.table.related_tables?.length > 1 ? `<div class="group-run-notice">${icon("table")}主子表共同更新，以下记录包含整组 ${ui.table.related_tables.length} 张表的执行结果。</div>` : ""}<div class="history-toolbar"><div class="history-filters">${[["all", "全部"], ["succeeded", "成功"], ["failed", "失败"], ["running", "运行中"]].map(([value, label]) => button(`${label} ${value === "all" ? ui.runs.length : ui.runs.filter(run => run.status === value).length}`, "filter-runs", ui.runFilter === value ? "selected" : "", `data-value="${value}"`)).join("")}</div><span class="spacer"></span>${button("刷新", "refresh", "", "", "refresh")}</div><div class="history-grid"><table class="data-table"><thead><tr><th>执行状态</th><th>触发方式</th><th>更新范围</th><th>开始时间</th><th>运行耗时</th><th>写入记录数</th><th>操作</th></tr></thead><tbody>${runs.map(run => `<tr><td>${status(run.status)}</td><td>手动更新</td><td>${run.table_ids?.length > 1 ? `主子表 · ${run.table_ids.length} 张` : "当前表"}</td><td>${dateTime(run.started_at)}</td><td>${duration(run)}</td><td>${run.summary?.records_committed ?? "—"}</td><td>${button("执行详情", "open-run", "text", `data-id="${run.id}"`)}</td></tr>`).join("")}</tbody></table>${!runs.length ? empty("暂无更新记录", "执行更新后，可在这里查看运行状态和日志。") : ""}</div><div class="grid-pagination"><span>最近 ${ui.runs.length} 次更新（最多 50 次）</span></div></div>`;
}

function tableUpdateControls(table, source) {
  const blocked = table.update_blocker || !table.schema;
  const label = table.active_run ? "更新中…" : table.migration_required ? "重新初始化" : "更新";
  const action = table.migration_required ? "confirm-reinitialize" : "run-table";
  const primary = blocked
    ? button("查看连接器", "open-source", "primary", 'data-id="' + escapeHTML(table.source_id) + '"', "code")
    : button(label, action, "primary", 'data-id="' + table.id + '"' + (source?.active_run ? " disabled" : ""), "refresh");
  return '<div class="update-controls">' + primary +
    button("", "update-menu", "primary icon-only", 'aria-label="更新更多操作"', "more") + '</div>';
}

function tableUpdateNotice(table) {
  let warning = table.update_blocker;
  if (!warning && !table.schema) warning = "当前发布版没有对应的来源表，请检查连接器。";
  if (!warning && table.migration_required) warning = "来源参数已变化或无法确认数据范围。请核对连接后重新初始化，成功前保留上次结果。";
  if (!warning && table.needs_resync) warning = "连接器已更新，下次将从起点读取。当前显示上次成功的结果。";
  return warning ? '<div class="version-notice">' + notice(warning, "warning") + '</div>' : "";
}

function preparationPage() {
  document.body.classList.remove("sources-workspace");
  const table = ui.table;
  const treeScroll = main.querySelector(".asset-tree")?.scrollTop || 0;
  if (table && !ui.openTables.includes(table.id)) ui.openTables.push(table.id);
  ui.openTables = ui.openTables.filter(identifier => ui.catalog.sync_tables.some(item => item.id === identifier));
  const source = table && sourceById(table.source_id);
  const openTabs = ui.openTables.map(identifier => ui.catalog.sync_tables.find(item => item.id === identifier));
  main.innerHTML = `<div class="workspace product-workspace"><aside class="asset-sidebar"><div class="asset-create">${button("创建表", "new-table", "primary")}</div><div class="asset-tools"><div class="search-input">${icon("search")}<input id="tree-search" aria-label="搜索同步表" placeholder="搜索" value="${escapeHTML(ui.treeSearch)}"></div></div><div class="all-assets">${icon("preparation")}<span>全部数据</span><span class="spacer"></span>${button("", "refresh", "ghost icon-only", 'title="刷新目录" aria-label="刷新目录"', "refresh")}</div><div class="asset-tree"></div></aside><section class="workbench"><div class="workbench-tabs" role="tablist">${openTabs.map(item => `<div class="workspace-tab ${table?.id === item.id ? "active" : ""}"><button role="tab" aria-selected="${table?.id === item.id}" data-action="open-table" data-id="${item.id}">${tableImage()}<span>${escapeHTML(item.name)}</span></button>${button("", "close-table-tab", "ghost icon-only", `data-id="${item.id}" aria-label="关闭${escapeHTML(item.name)}页签"`, "close")}</div>`).join("")}<span class="spacer"></span></div>${table ? `<div class="table-topbar">${tabs([["info", "表信息"], ["runs", "更新记录"]], ui.tableTab, "table-tab")}<span class="spacer"></span>${ui.tableTab === "info" ? button("表属性", "toggle-metadata", "metadata-toggle small", `aria-expanded="${Boolean(ui.metadataOpen)}"`) : ""}${tableUpdateControls(table, source)}</div>${tableUpdateNotice(table)}${ui.tableTab === "info" ? `<div class="table-detail-body${ui.metadataOpen ? " metadata-open" : ""}"><div class="table-main"><div class="table-subbar">${tabs([["data", "表数据"], ["schema", "表字段"], ["config", "同步配置"]], ui.infoTab, "info-tab")}<span class="spacer"></span>${ui.infoTab === "data" ? `<div class="search-input"><span>${icon("search")}</span><input class="input" id="preview-search" aria-label="搜索预览数据" placeholder="搜索预览数据" value="${escapeHTML(ui.previewSearch)}"></div>` : ""}</div><div class="table-view-content">${tableInfo()}</div></div>${tableMetadata()}</div>` : tableRuns()}` : `<div class="preparation-guide"><img src="/assets/preparation-guide.svg" alt=""><div><h2>开始准备你的数据</h2><button class="guide-choice" data-action="new-table">${tableImage()}<span><strong>同步表</strong><small>同步外部数据并生成表，表数据及结构由平台管理</small></span>${icon("arrow-right")}</button></div></div>`}</section></div>`;
  renderAssetTree();
  main.querySelector(".asset-tree").scrollTop = treeScroll;
  main.querySelector(".workspace-tab.active")?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
}

function renderAssetTree() {
  const keyword = ui.treeSearch.trim().toLowerCase();
  const allTables = ui.catalog.sync_tables;
  const visible = new Set(allTables.filter(table => table.name.toLowerCase().includes(keyword)).map(table => table.id));
  for (const table of allTables) {
    if (visible.has(table.id) && table.parent_sync_table_id) visible.add(table.parent_sync_table_id);
  }
  const children = new Map();
  for (const table of allTables) {
    if (!children.has(table.parent_sync_table_id)) children.set(table.parent_sync_table_id, []);
    children.get(table.parent_sync_table_id).push(table);
  }
  const ordered = [];
  const visited = new Set();
  function append(table) {
    if (visited.has(table.id)) return;
    visited.add(table.id);
    if (visible.has(table.id)) ordered.push(table);
    children.get(table.id)?.forEach(append);
  }
  allTables.filter(table => !table.parent_sync_table_id).forEach(append);
  allTables.forEach(append);
  main.querySelector(".asset-tree").innerHTML = ordered.map(table => `<div class="asset-row ${table.parent_sync_table_id ? "is-child" : ""} ${ui.table?.id === table.id ? "active" : ""}"><button class="tree-item" data-action="open-table" data-id="${table.id}" title="${escapeHTML(table.name)}">${tableImage()}<span class="tree-name">${escapeHTML(table.name)}</span>${table.subtable_mode === "AS_JSON" && table.table_role === "MAIN" ? '<span class="table-role json-role">JSON</span>' : roleBadge(sourceSchema(table), sourceById(table.source_id))}</button>${button("", "table-menu", "ghost icon-only tree-more", `data-id="${table.id}" aria-label="${escapeHTML(table.name)}的更多操作"`, "more")}</div>`).join("") || '<p class="tree-empty">暂无同步表</p>';
}

function newTableDialog(sourceId, tableName) {
  const source = publishedSyncSourceById(sourceId);
  ui.creation = { sourceId: source?.id || "", selected: [], active: null, showPicker: false, checked: [], showSource: false, pickerSearch: "", pickerCollapsed: [], pickerGroupCollapsed: false, saving: false, error: "", subtableMode: "AS_SUBTABLE", sourceRevision: source?.published?.revision };
  if (source && syncSourceSchemas(source).some(table => table.table === tableName)) {
    ui.creation.selected = selectedWithParents(source, [tableName]).map(name => creationTable(source, name));
    ui.creation.active = tableName;
  }
  ui.modal = { type: "table-create", previous: document.activeElement };
  document.getElementById("app").inert = true;
  renderTableCreation();
  document.getElementById("creation-source").focus();
}

function closeSourcePicker() {
  const draft = ui.creation;
  if (draft.beforePicking) Object.assign(draft, draft.beforePicking);
  draft.beforePicking = null;
  draft.checked = [];
  draft.showPicker = false;
  renderTableCreation();
  modalRoot.querySelector('[data-action="select-source-tables"]')?.focus();
}

function renderTableCreation() {
  const draft = ui.creation;
  const pickerScroll = modalRoot.querySelector(".picker-tables")?.scrollTop || 0;
  const sidebarScroll = modalRoot.querySelector(".creation-tables")?.scrollTop || 0;
  const lastForm = modalRoot.querySelector(".creation-config");
  const formScroll = lastForm?.dataset?.table === draft.active ? lastForm.scrollTop : 0;
  const source = publishedSyncSourceById(draft.sourceId);
  const current = draft.selected.find(item => item.source_table === draft.active);
  const schema = effectiveSchema(syncSourceSchemas(source).find(item => item.table === draft.active), draft.subtableMode);
  const explanation = schema?.parent ? "子表跟随主表取数，完整明细集合按父关联键替换。" : schemaRole(schema, source) === "MAIN" ? draft.subtableMode === "AS_JSON" ? "嵌套数组作为 JSON 字段存储在当前表中，不创建子表。" : "主表和选中的子表共同取数，成功写入后确认同步进度。" : "读取及输出规则来自已发布连接器。";
  const rows = orderedCreationTables(source, draft.selected).map(item => {
    const definition = syncSourceSchemas(source).find(table => table.table === item.source_table);
    const hasChildren = draft.selected.some(child => syncSourceSchemas(source).find(table => table.table === child.source_table)?.parent === item.source_table);
    return `<div class="creation-table-row ${definition?.parent ? "is-child" : ""} ${item.source_table === draft.active ? "active" : ""}"><button data-action="select-creation-table" data-value="${escapeHTML(item.source_table)}" title="${escapeHTML(item.name)}">${tableImage()}<span>${escapeHTML(item.name)}</span>${draft.subtableMode === "AS_JSON" && schemaRole(definition, source) === "MAIN" ? '<span class="table-role json-role">JSON</span>' : roleBadge(definition, source)}</button>${button("", "remove-creation-table", "ghost icon-only", `data-value="${escapeHTML(item.source_table)}" aria-label="移除${escapeHTML(item.source_table)}" ${hasChildren ? 'disabled title="请先移除该主表的子表"' : ""}`, "close")}</div>`;
  }).join("");
  const availableSources = ui.catalog.sources.filter(item => item.published);
  const sourceOptions = availableSources.map(item => `<option value="${escapeHTML(item.id)}" ${item.id === draft.sourceId ? "selected" : ""}>${escapeHTML(item.name)}（Python API）</option>`).join("");
  const sidebar = `<aside class="creation-tables">${draft.selected.length ? `<div class="creation-table-tools"><span>已添加 ${draft.selected.length} 张表</span>${button("添加", "select-source-tables", "primary")}</div><div class="creation-table-list">${rows}</div>` : `<div class="creation-empty"><img src="/assets/select-table.svg" alt=""><p>当前没有同步表</p>${syncSourceSchemas(source).length ? button("添加", "select-source-tables", "primary") : button("前往数据源调试并发布", "creation-source-link", "text", `data-id="${source?.id}"`)}</div>`}</aside>`;
  const configuration = current ? `<div class="creation-form"><div class="creation-form-row"><label for="creation-table-name">同步表名称 <em>*</em></label><div><input class="input" id="creation-table-name" aria-label="同步表名称" maxlength="120" value="${escapeHTML(current.name)}"><p>来源表：${escapeHTML(source.name)}.${escapeHTML(current.source_table)} ${roleBadge(schema, source)}</p></div></div><div class="creation-form-row"><label for="creation-description">描述</label><textarea class="textarea" id="creation-description" aria-label="表描述" placeholder="请输入描述" maxlength="2000">${escapeHTML(current.description)}</textarea></div><div class="creation-form-row"><label>数据同步逻辑</label><div>${synchronizationRules(schema, { creation: true, current, source })}<p class="creation-explanation">${explanation}</p></div></div></div><div class="creation-fields"><div class="section-toolbar"><strong>字段详情</strong><span class="spacer"></span>${button(draft.showSource ? "隐藏来源字段" : "显示来源字段", "toggle-source-fields", "", "", "table")}</div>${fieldDetails(schema, draft.showSource)}<p class="editor-hint">字段结构与关联键由连接器声明；主子表关系随发布版本一起校验。</p></div>` : `<div class="creation-empty"><img src="/assets/select-table.svg" alt=""><p>请在左侧添加表</p></div>`;
  modalRoot.innerHTML = `<div class="creation-backdrop"><section class="table-creation" role="dialog" aria-modal="true" aria-labelledby="creation-title"><div class="creation-header"><h2 id="creation-title">创建同步表</h2>${button("", "close-modal", "ghost icon-only", 'aria-label="关闭创建同步表"', "close")}</div><div class="creation-source"><label for="creation-source">来源连接 <em>*</em></label><select class="select" id="creation-source"><option value="">请选择</option>${sourceOptions}</select>${source ? button("查看连接", "creation-source-link", "text", `data-id="${source.id}"`) : ""}</div>${draft.error ? `<div class="creation-error" role="alert">${notice(draft.error, "error")}</div>` : ""}<div class="creation-body">${source ? `${sidebar}<div class="creation-config" data-table="${escapeHTML(draft.active)}">${configuration}</div>` : `<div class="creation-empty whole"><img src="/assets/select-table.svg" alt=""><p>${availableSources.length ? "请先选择来源连接" : "暂无已发布的来源连接，请先调试并发布连接器。"}</p>${!availableSources.length ? button(ui.catalog.sources.length ? "前往数据源管理" : "创建数据连接", "go-sources", "text") : ""}</div>`}</div><div class="creation-footer">${button("取消", "close-modal", "", draft.saving ? "disabled" : "")}${button(draft.saving ? "创建中…" : draft.selected.length ? `创建${draft.selected.length}张同步表` : "创建", "create-selected-tables", "primary", !draft.selected.length || draft.saving ? "disabled" : "")}<span class="spacer"></span><span class="muted">同步目标：本地 SQLite</span></div></section>${draft.showPicker ? sourceTablePicker(source) : ""}</div>`;
  const focusTarget = draft.showPicker ? modalRoot.querySelector('.source-table-picker button') : document.getElementById(current ? "creation-table-name" : "creation-source");
  focusTarget?.focus({ preventScroll: true });
  const sidebarNode = modalRoot.querySelector(".creation-tables");
  if (sidebarNode) sidebarNode.scrollTop = sidebarScroll;
  const formNode = modalRoot.querySelector(".creation-config");
  if (formNode) formNode.scrollTop = formScroll;
  if (draft.showPicker) {
    modalRoot.querySelectorAll("[data-picker-indeterminate]").forEach(control => { control.indeterminate = true; });
    const picker = modalRoot.querySelector(".picker-tables");
    if (picker) picker.scrollTop = pickerScroll;
  }
}

function sourceTablePicker(source) {
  const draft = ui.creation;
  const schemas = syncSourceSchemas(source);
  const hasSubtables = schemas.some(schema => schema.parent && schemas.some(parent => parent.table === schema.parent));
  const keyword = (draft.pickerSearch || "").toLowerCase();
  const matching = new Set(schemas.filter(schema => (draft.subtableMode !== "AS_JSON" || !schema.parent) && schema.table.toLowerCase().includes(keyword)).map(schema => schema.table));
  const visible = new Set(selectedWithParents(source, [...matching]));
  const split = draft.subtableMode !== "AS_JSON";
  const added = new Set(draft.selected.map(item => item.source_table));
  const checked = new Set([...draft.checked, ...added]);
  const candidates = orderedSchemas(source).filter(schema => (split || !schema.parent) && (!added.has(schema.table) || split && syncSourceSchemas(source).some(child => child.parent === schema.table && !added.has(child.table))));
  const selectable = candidates.filter(schema => !added.has(schema.table) && visible.has(schema.table));
  const allChecked = selectable.length > 0 && selectable.every(schema => checked.has(schema.table));
  const halfChecked = !allChecked && selectable.some(schema => checked.has(schema.table));
  const groupExpanded = keyword || !draft.pickerGroupCollapsed;
  const items = candidates.filter(schema => visible.has(schema.table) && groupExpanded && (keyword || !schema.parent || !(draft.pickerCollapsed || []).includes(schema.parent))).map(schema => {
    const locked = added.has(schema.table);
    const hasChildren = split && candidates.some(child => child.parent === schema.table);
    const expanded = keyword || !(draft.pickerCollapsed || []).includes(schema.table);
    const arrow = hasChildren ? `<button type="button" class="picker-expander ${expanded ? "is-expanded" : ""}" data-action="toggle-picker-table" data-value="${escapeHTML(schema.table)}" aria-label="${expanded ? "收起" : "展开"}${escapeHTML(schema.table)}" aria-expanded="${Boolean(expanded)}">${icon("chevron")}</button>` : '<span class="picker-arrow-space"></span>';
    return `<div class="picker-tree-row picker-table ${schema.parent ? "is-child" : ""} ${locked ? "is-disabled" : ""}" role="treeitem" aria-level="${schema.parent ? 3 : 2}" ${hasChildren ? `aria-expanded="${Boolean(expanded)}"` : ""}>${arrow}<label class="picker-node-label"><input type="checkbox" data-pick-table="${escapeHTML(schema.table)}" aria-label="${escapeHTML(schema.table)}" ${checked.has(schema.table) ? "checked" : ""} ${locked ? 'disabled title="已添加"' : ""}>${tableImage()}<span class="picker-name" title="${escapeHTML(schema.table)}">${escapeHTML(schema.table)}</span><span class="spacer"></span>${split ? roleBadge(schema, source) : ""}</label></div>`;
  }).join("");
  const group = candidates.some(schema => visible.has(schema.table)) ? `<div class="picker-tree-row picker-group" role="treeitem" aria-level="1" aria-expanded="${Boolean(groupExpanded)}"><button type="button" class="picker-expander ${groupExpanded ? "is-expanded" : ""}" data-action="toggle-picker-group" aria-label="${groupExpanded ? "收起" : "展开"}${escapeHTML(source.name)}" aria-expanded="${Boolean(groupExpanded)}">${icon("chevron")}</button><label class="picker-node-label"><input type="checkbox" data-pick-group="all" aria-label="选择${escapeHTML(source.name)}全部来源表" ${allChecked ? "checked" : ""} ${halfChecked ? 'data-picker-indeterminate="true" aria-checked="mixed"' : ""} ${selectable.length ? "" : "disabled"}><span class="picker-name">${escapeHTML(source.name)}</span></label></div>${items}` : '<div class="picker-no-results">没有匹配的来源表</div>';
  const splitControl = hasSubtables ? `<div class="picker-toolbar-divider"></div><span class="split-table-name">拆分子表</span><span class="picker-help" tabindex="0" aria-label="拆分子表说明"><span class="picker-help-symbol" aria-hidden="true">i</span><span class="picker-help-content" role="tooltip">不拆分子表时，子表以 JSON 字段显示在主表中<br>拆分子表时，子表数据以独立子表显示</span></span><label class="split-table-control"><input type="checkbox" role="switch" id="split-subtables" aria-label="拆分子表" ${split ? "checked" : ""}><span class="split-table-switch" aria-hidden="true"></span></label>` : "";
  const parentNotice = hasSubtables ? `<div class="picker-info-banner"><span class="picker-info-symbol" aria-hidden="true">i</span><span>${split ? "选择子表时，系统将同时添加对应的主表。" : "嵌套数组将保留为主表中的 JSON 字段。"}</span></div>` : "";
  return `<div class="picker-backdrop"><section class="source-table-picker" role="dialog" aria-modal="true" aria-labelledby="picker-title"><div class="dialog-header"><h2 id="picker-title">选择来源表</h2>${button("", "close-source-picker", "ghost icon-only", 'aria-label="关闭来源表选择"', "close")}</div>${parentNotice}<div class="picker-search"><div class="search-input">${icon("search")}<input class="input" id="source-picker-search" aria-label="搜索来源表" placeholder="搜索" value="${escapeHTML(draft.pickerSearch || "")}">${draft.pickerSearch ? button("", "clear-picker-search", "ghost icon-only picker-search-clear", 'aria-label="清空搜索"', "close") : ""}</div>${splitControl}</div><div class="picker-tables" role="tree" aria-label="来源表">${group}</div><div class="dialog-footer"><span class="footer-left">${draft.checked.length ? `已选：<span id="picker-count">${draft.checked.length}</span>` : "不支持添加重复的表"}</span>${button("取消", "close-source-picker")}${button("添加为同步表", "add-source-tables", "primary", draft.checked.length ? "" : "disabled")}</div></section></div>`;
}

async function action(name, element) {
  const identifier = element.dataset.id;
  if (sourceUIAction(name)) return;
  if (name === "confirm-reinitialize") {
    if (ui.table?.id !== identifier || !ui.table.migration_required) return;
    const sourceRevision = ui.table.source_revision;
    const scope = ui.table.related_tables?.length > 1 ? "主子表会一起更新，" : "";
    return confirmDialog("重新初始化并更新？", `更换账号、无法确认数据范围或旧版连接参数不一致时，需要从起点重新读取。${scope}成功前保留上次结果。`, "重新初始化并更新", async () => {
      await api(`/api/sync-tables/${identifier}/reinitialize`, { source_revision: sourceRevision });
      closeDialog();
      try { await baseAction("run-table", element); }
      catch (error) { await loadView(); throw error; }
    });
  }
  if (name === "close-sources") { ui.sourceCreateStep = null; return navigate("#preparation"); }
  if (name === "open-table") {
    ui.metadataOpen = false;
    ui.blankWorkbench = false; ui.previewSearch = ""; ui.previewPage = 1; ui.runFilter = "all";
  }
  if (name === "close-table-tab") {
    const position = ui.openTables.indexOf(identifier);
    ui.openTables = ui.openTables.filter(value => value !== identifier);
    if (ui.table?.id === identifier) {
      const next = ui.openTables[Math.min(position, ui.openTables.length - 1)];
      ui.blankWorkbench = !next;
      return navigate(next ? `#preparation/${next}` : "#preparation");
    }
    return preparationPage();
  }
  if (name === "table-menu") {
    const table = ui.catalog.sync_tables.find(item => item.id === identifier);
    dialog(table.name, `<div class="table-action-list">${button("打开同步表", "open-table-from-dialog", "", `data-id="${identifier}"`, "table")}${button("重命名", "rename-any-table", "", `data-id="${identifier}" data-name="${escapeHTML(table.name)}"`, "edit")}${button("删除同步表", "delete-table", "danger", `data-id="${identifier}"`, "delete")}</div>`, button("关闭", "close-modal"));
    return;
  }
  if (name === "open-table-from-dialog") { closeDialog(); return action("open-table", element); }
  if (name === "rename-any-table") {
    dialog("重命名同步表", field("同步表名称", `<input id="rename-table-name" class="input" aria-label="同步表新名称" value="${escapeHTML(element.dataset.name)}" maxlength="120">`), `${button("取消", "close-modal")}${button("保存", "save-table-name", "primary", `data-id="${identifier}"`)}`);
    return;
  }
  if (name === "edit-description") {
    dialog("编辑描述", `<textarea id="table-description" class="textarea" aria-label="表描述" maxlength="2000">${escapeHTML(ui.table.description || "")}</textarea>`, `${button("取消", "close-modal")}${button("保存", "save-description", "primary")}`);
    return;
  }
  if (name === "save-description") {
    await api(`/api/sync-tables/${ui.table.id}`, { description: document.getElementById("table-description").value });
    closeDialog(); return loadView();
  }
  if (name === "update-menu") {
    dialog("同步表操作", `<div class="table-action-list">${button("查看同步断点", "show-state", "", "", "clock")}${button("编辑来源连接器", "source-from-dialog", "", `data-id="${ui.table.source_id}"`, "code")}${sourceById(ui.table.source_id)?.demo?.base_url ? button("本地 API 实验", "demo-experiment", "", "", "settings") : ""}</div>`, button("关闭", "close-modal"));
    return;
  }
  if (name === "show-state") {
    dialog("同步断点", `${notice("只展示已确认写入的断点。API 请求、分页游标与增量策略由连接器代码维护。")}<pre class="run-log state-json">${escapeHTML(pretty(ui.table.state))}</pre>`, button("关闭", "close-modal"), true);
    return;
  }
  if (name === "source-from-dialog" || name === "creation-source-link") { closeDialog(); return navigate(`#sources/${identifier}`); }
  if (name === "demo-experiment") {
    const source = sourceById(ui.table.source_id);
    dialog("本地 API 实验", `<p class="section-description">修改本地 API 的任务数据，或模拟第二个项目的分页请求失败，然后执行更新查看结果。</p><div class="table-action-list">${button("修改演示数据", "mutate-source", "", `data-id="${source.id}"`, "edit")}${button(source.demo.failure ? "恢复 API" : "模拟 API 故障", "failure-source", "", `data-id="${source.id}" data-enabled="${!source.demo.failure}"`, "warning")}</div>`, button("关闭", "close-modal"));
    return;
  }
  if (name === "select-source-tables") {
    const { selected, active, subtableMode } = ui.creation;
    ui.creation.beforePicking = { selected, active, subtableMode };
    ui.creation.checked = []; ui.creation.pickerSearch = ""; ui.creation.pickerCollapsed = []; ui.creation.pickerGroupCollapsed = false; ui.creation.showPicker = true; renderTableCreation();
    modalRoot.querySelector('.source-table-picker button').focus(); return;
  }
  if (name === "toggle-picker-group") {
    ui.creation.pickerGroupCollapsed = !ui.creation.pickerGroupCollapsed;
    renderTableCreation();
    modalRoot.querySelector('[data-action="toggle-picker-group"]')?.focus();
    return;
  }
  if (name === "toggle-picker-table") {
    const collapsed = new Set(ui.creation.pickerCollapsed || []);
    if (collapsed.has(element.dataset.value)) collapsed.delete(element.dataset.value);
    else collapsed.add(element.dataset.value);
    ui.creation.pickerCollapsed = [...collapsed];
    renderTableCreation();
    Array.from(modalRoot.querySelectorAll('[data-action="toggle-picker-table"]')).find(control => control.dataset.value === element.dataset.value)?.focus();
    return;
  }
  if (name === "clear-picker-search") {
    ui.creation.pickerSearch = "";
    renderTableCreation();
    document.getElementById("source-picker-search")?.focus();
    return;
  }
  if (name === "close-source-picker") return closeSourcePicker();
  if ((name === "failure-source" || name === "mutate-source") && ui.modal) closeDialog();
  if (name === "add-source-tables") {
    const source = sourceById(ui.creation.sourceId);
    const names = ui.creation.subtableMode === "AS_JSON" ? ui.creation.checked : selectedWithParents(source, ui.creation.checked);
    for (const tableName of names) {
      if (!ui.creation.selected.some(item => item.source_table === tableName)) ui.creation.selected.push(creationTable(source, tableName));
    }
    ui.creation.beforePicking = null;
    ui.creation.selected = orderedCreationTables(source, ui.creation.selected);
    ui.creation.error = "";
    ui.creation.active ||= ui.creation.selected[0]?.source_table;
    ui.creation.showPicker = false; return renderTableCreation();
  }
  if (name === "select-creation-table") { ui.creation.active = element.dataset.value; return renderTableCreation(); }
  if (name === "remove-creation-table") {
    const source = sourceById(ui.creation.sourceId);
    if (ui.creation.selected.some(item => syncSourceSchemas(source).find(schema => schema.table === item.source_table)?.parent === element.dataset.value)) {
      toast("请先移除该主表的子表。", true); return;
    }
    ui.creation.selected = ui.creation.selected.filter(item => item.source_table !== element.dataset.value);
    if (ui.creation.active === element.dataset.value) ui.creation.active = ui.creation.selected[0]?.source_table;
    return renderTableCreation();
  }
  if (name === "toggle-source-fields") {
    ui.creation.showSource = !ui.creation.showSource;
    renderTableCreation();
    modalRoot.querySelector('[data-action="toggle-source-fields"]')?.focus({ preventScroll: true });
    return;
  }
  if (name === "create-selected-tables") {
    const draft = ui.creation;
    if (draft.saving) return;
    if (draft.selected.some(item => !item.name.trim())) throw new Error("请填写每张同步表的名称。");
    if (new Set(draft.selected.map(item => item.name.trim().toLowerCase())).size !== draft.selected.length) throw new Error("同步表名称不能重复。");
    const source = publishedSyncSourceById(draft.sourceId);
    if (!source) throw new Error("请选择已发布的来源连接。");
    const tables = draft.selected.map(item => {
      const result = { ...item };
      const schema = syncSourceSchemas(source).find(table => table.table === item.source_table);
      if (!schema) throw new Error("来源表不在已发布版本中，请重新选择。");
      if (!schema.parent && schema?.incremental && Object.hasOwn(item, "start_position")) {
        if (typeof item.start_position === "string" && !item.start_position.trim()) throw new Error(`请填写 ${item.name} 的游标起点。`);
        if (schema.incremental.cursor_type === "NUMERIC") {
          const raw = String(item.start_position).trim();
          const integer = schema.columns?.[schema.incremental.cursor_field] === "INTEGER";
          if (integer) {
            if (!/^[+-]?[0-9]+$/.test(raw)) throw new Error(`${item.name} 的游标起点必须是整数。`);
            const position = BigInt(raw);
            if (position < -(2n ** 63n) || position >= 2n ** 63n) throw new Error(`${item.name} 的游标起点超出 64 位整数范围。`);
            // JSON numbers lose precision above 2^53; keep large integer cursors in decimal text.
            result.start_position = Number.isSafeInteger(Number(position)) ? Number(position) : position.toString();
          } else {
            result.start_position = Number(raw);
            if (!Number.isFinite(result.start_position)) throw new Error(`${item.name} 的游标起点必须是有效数值。`);
          }
        }
      }
      return result;
    });
    draft.saving = true; draft.error = ""; renderTableCreation();
    let created;
    try {
      const result = await api("/api/sync-tables/batch", { source_id: draft.sourceId, source_revision: draft.sourceRevision, tables, subtable_mode: draft.subtableMode });
      created = result.tables;
    } catch (error) {
      draft.saving = false; draft.error = error.message;
      if (ui.creation === draft) renderTableCreation();
      return;
    }
    ui.blankWorkbench = false;
    closeDialog();
    dialog("创建完成", `<div class="creation-result">${icon("check")}<h3>成功创建 ${created.length} 张同步表</h3><p>可以打开同步表，点击“更新”将 API 数据写入本地 SQLite。</p>${created.map(item => button(item.name, "open-table-from-dialog", "text", `data-id="${item.id}"`)).join("")}</div>`, `${button("关闭", "close-modal")}${button("查看同步表", "open-table-from-dialog", "primary", `data-id="${created[0].id}"`)}`);
    return loadView();
  }
  if (name === "toggle-metadata") { ui.metadataOpen = !ui.metadataOpen; return preparationPage(); }
  if (name === "filter-runs") { ui.runFilter = element.dataset.value; return preparationPage(); }
  if (name === "preview-first") { ui.previewPage = 1; return preparationPage(); }
  if (name === "preview-previous") { ui.previewPage -= 1; return preparationPage(); }
  if (name === "preview-next") { ui.previewPage += 1; return preparationPage(); }
  return baseAction(name, element);
}

document.addEventListener("input", event => {
  const input = event.target;
  if (input.id === "creation-start-position") {
    const current = ui.creation?.selected.find(item => item.source_table === ui.creation.active);
    if (current) current.start_position = input.value;
  }
  if (input.id === "source-picker-search") {
    ui.creation.pickerSearch = input.value;
    if (event.isComposing) return;
    const start = input.selectionStart;
    renderTableCreation();
    const replacement = document.getElementById("source-picker-search");
    replacement.focus(); replacement.setSelectionRange(start, start);
  }
  if (input.id === "creation-table-name" || input.id === "creation-description") {
    const current = ui.creation?.selected.find(item => item.source_table === ui.creation.active);
    if (current) current[input.id === "creation-table-name" ? "name" : "description"] = input.value;
    const label = modalRoot.querySelector(`.creation-table-row.active > button > span`);
    if (label && input.id === "creation-table-name") label.textContent = input.value;
  }
  if (input.id === "preview-search") {
    ui.previewSearch = input.value; ui.previewPage = 1;
    if (event.isComposing) return;
    main.querySelector(".table-view-content").innerHTML = previewTable();
  }
});

document.addEventListener("compositionend", event => {
  if (["preview-search", "source-picker-search"].includes(event.target.id)) event.target.dispatchEvent(new Event("input", { bubbles: true }));
});

document.addEventListener("change", async event => {
  const input = event.target;
  if (input.id === "creation-source") {
    ui.creation.beforePicking = null;
    ui.creation.sourceId = publishedSyncSourceById(input.value)?.id || ""; ui.creation.selected = []; ui.creation.active = null;
    ui.creation.checked = []; ui.creation.showPicker = false;
    ui.creation.error = ""; ui.creation.subtableMode = "AS_SUBTABLE";
    ui.creation.sourceRevision = publishedSyncSourceById(ui.creation.sourceId)?.published?.revision;
    renderTableCreation();
    return;
  }
  if (input.id === "split-subtables") {
    const source = sourceById(ui.creation.sourceId);
    ui.creation.subtableMode = input.checked ? "AS_SUBTABLE" : "AS_JSON";
    if (!input.checked) {
      const roots = new Set(syncSourceSchemas(source).filter(schema => !schema.parent).map(schema => schema.table));
      ui.creation.selected = ui.creation.selected.filter(item => roots.has(item.source_table));
      if (!roots.has(ui.creation.active)) ui.creation.active = ui.creation.selected[0]?.source_table || null;
    }
    ui.creation.checked = [];
    ui.creation.pickerCollapsed = [];
    ui.creation.pickerGroupCollapsed = false;
    ui.creation.error = "";
    renderTableCreation();
    document.getElementById("split-subtables")?.focus();
    return;
  }
  if (input.dataset.pickGroup) {
    const source = sourceById(ui.creation.sourceId);
    const added = new Set(ui.creation.selected.map(table => table.source_table));
    const keyword = ui.creation.pickerSearch.toLowerCase();
    const matches = orderedSchemas(source).filter(schema => !added.has(schema.table) && (ui.creation.subtableMode !== "AS_JSON" || !schema.parent) && schema.table.toLowerCase().includes(keyword));
    const visible = new Set(selectedWithParents(source, matches.map(schema => schema.table)));
    const pending = new Set(ui.creation.checked);
    for (const name of visible) {
      if (input.checked) pending.add(name);
      else pending.delete(name);
    }
    ui.creation.checked = selectedWithParents(source, [...pending]).filter(name => !added.has(name));
    renderTableCreation();
    modalRoot.querySelector("[data-pick-group]")?.focus();
    return;
  }
  if (input.dataset.pickTable) {
    const source = sourceById(ui.creation.sourceId);
    let selected = ui.creation.checked.filter(name => name !== input.dataset.pickTable);
    if (input.checked) selected.push(input.dataset.pickTable);
    else selected = selected.filter(name => syncSourceSchemas(source).find(schema => schema.table === name)?.parent !== input.dataset.pickTable);
    ui.creation.checked = selectedWithParents(source, selected).filter(name => !ui.creation.selected.some(item => item.source_table === name));
    renderTableCreation();
    Array.from(modalRoot.querySelectorAll("input[data-pick-table]")).find(control => control.dataset.pickTable === input.dataset.pickTable)?.focus();
  }
  if (input.id === "preview-page-size") { ui.previewSize = Number(input.value); ui.previewPage = 1; preparationPage(); }
});
