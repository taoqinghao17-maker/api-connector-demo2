"use strict";

const dependencyDemoCache = new Map();
const dependencyDemoBuilds = new Map();
const dependencyDemoPrefix = "connector-demo:dependency-declarations:v1:";

function dependencyDemoRead(key, fallback) {
  if (dependencyDemoCache.has(key)) return dependencyDemoCache.get(key);
  let value = fallback;
  try { value = JSON.parse(localStorage.getItem(dependencyDemoPrefix + key)) || fallback; }
  catch { value = fallback; }
  dependencyDemoCache.set(key, value);
  return value;
}

function dependencyDemoWrite(key, value) {
  dependencyDemoCache.set(key, value);
  try { localStorage.setItem(dependencyDemoPrefix + key, JSON.stringify(value)); }
  catch { ui.dependencyDemoStorageWarning = true; }
}

function dependencyDemoState(sourceId = ui.source.id) {
  const state = dependencyDemoRead(`source:${sourceId}`, {});
  if (!Array.isArray(state.declarations)) state.declarations = [];
  if (!Array.isArray(state.versions)) state.versions = [];
  return state;
}

function dependencyDemoLibrary() {
  const library = dependencyDemoRead("tenant-sdk-library", []);
  return Array.isArray(library) ? library : [];
}

function dependencyDemoSave(sourceId = ui.source.id) {
  dependencyDemoWrite(`source:${sourceId}`, dependencyDemoState(sourceId));
}

function dependencyDemoRefresh(sourceId) {
  if (ui.source?.id === sourceId && ui.route === "sources" && ui.sourceTab === "dependencies") sourcePage();
}

function dependencyDeclarationPanel() {
  const source = ui.source;
  if (ui.dependencyDemoActual === source.id) {
    return `<div class="dependency-actual-link">${button("返回依赖声明示意", "dependency-demo-declarations", "text", "", "arrow-left")}<span class="muted small-text">此区域为已有的真实离线安装功能，操作会影响连接器草稿。</span></div>${sourceInstalledDependencyPanel()}`;
  }
  const state = dependencyDemoState();
  const build = dependencyDemoBuilds.get(source.id);
  const selected = state.versions.find(version => version.id === state.selectedVersion);
  const binding = state.binding;
  const disabled = build ? "disabled" : "";
  const statusLabel = build ? "准备中 · 示意" : selected ? "已准备 · 示意" : "待准备";
  const steps = ["检查声明", "解析依赖", "准备环境", "锁定版本"];
  const packageRows = state.declarations.map((item, index) => `<tr><td><div class="dependency-package-name"><strong>${escapeHTML(item.name)}</strong>${item.filename ? `<small>${escapeHTML(item.filename)}</small>` : ""}</div></td><td class="mono">${escapeHTML(item.version)}</td><td>${item.kind === "sdk" ? "租户 SDK 目录" : "公共 Python 包"}</td><td><span class="dependency-demo-status ${selected ? "ready" : "pending"}">${selected ? "已锁定 · 示意" : "待准备"}</span></td><td><div class="inline-actions">${item.kind === "sdk" ? "" : button("修改", "dependency-demo-edit", "text", `data-index="${index}" ${disabled}`)}${button("移除", "dependency-demo-remove", "text danger", `data-index="${index}" ${disabled}`)}</div></td></tr>`).join("");
  const versionRows = [...state.versions].reverse().map(version => `<tr><td><strong>env-v${version.number}</strong>${selected?.id === version.id ? ' <span class="badge">当前选择</span>' : ""}</td><td>${version.declarations.length ? version.declarations.map(item => `${escapeHTML(item.name)}==${escapeHTML(item.version)}`).join("<br>") : "仅平台基础环境"}</td><td>${dateTime(version.createdAt)}</td><td>${binding?.environmentId === version.id ? `<span class="dependency-demo-status ready">模拟绑定 ${escapeHTML(shortId(binding.revision))}</span>` : '<span class="muted">未绑定</span>'}</td><td>${button("恢复到草稿", "dependency-demo-restore", "text", `data-version="${version.id}" ${build || selected?.id === version.id ? "disabled" : ""}`)}</td></tr>`).join("");
  return `<section class="dependency-panel dependency-declaration">
    <div class="dependency-intro"><div><h3>Python 依赖</h3><p>声明需要的 Python 包或厂商 SDK，由平台准备环境，并随连接器版本锁定。</p></div><span class="dependency-status">交互示意</span></div>
    <div class="dependency-demo-banner">${icon("info")}<p>当前仅演示交互：不会下载、上传或安装依赖，也不会改变实际调试、发布与同步。声明和版本记录保存在当前浏览器。</p></div>
    ${ui.dependencyDemoStorageWarning ? notice("浏览器存储不可用，本次修改仅保留在当前会话，刷新后可能丢失。", "warning") : ""}
    <div class="dependency-overview"><div class="dependency-overview-item"><small>平台基础环境</small><strong>Python 3.11 · 连接器 SDK</strong><p>示意基线，由平台统一维护</p></div><div class="dependency-overview-item"><small>依赖管理范围</small><strong>当前连接器</strong><p>租户共享 SDK 目录，各连接器独立锁定版本</p></div><div class="dependency-overview-item"><small>草稿环境</small><strong>${selected ? `env-v${selected.number}` : "尚未生成版本"}</strong><p><span class="dependency-demo-status ${build ? "preparing" : selected ? "ready" : "pending"}" role="status">${statusLabel}</span></p></div></div>
    <section class="dependency-declaration-card"><div class="dependency-card-heading"><div><h3>依赖声明 <span class="badge">${state.declarations.length}</span></h3><p>填写包名与固定版本，或从租户目录选择厂商 SDK。间接依赖由平台解析。</p></div><div class="actions">${button("添加 Python 包", "dependency-demo-add", "", disabled, "plus")}${button("选择厂商 SDK", "dependency-demo-library", "", disabled, "folder")}</div></div>
    ${packageRows ? `<div class="table-wrap"><table class="data-table dependency-declaration-table"><thead><tr><th>包名称</th><th>版本</th><th>来源</th><th>状态</th><th>操作</th></tr></thead><tbody>${packageRows}</tbody></table></div>` : '<p class="dependency-empty">尚未声明额外依赖。使用 Python 标准库时，可直接采用平台基础环境。</p>'}
    <div class="dependency-declaration-footer"><span class="muted small-text">修改依赖后生成新环境版本，已有版本快照保持不变。</span>${button(build ? "正在准备…" : "准备环境（示意）", "dependency-demo-prepare", "primary", disabled, build ? "" : "play")}</div>
    <div class="dependency-build-steps" aria-label="环境准备过程">${steps.map((label, index) => `<div class="dependency-build-step ${build?.step === index ? "active" : selected || build?.step > index ? "complete" : ""}"><span>${selected || build?.step > index ? icon("check") : index + 1}</span><strong>${label}</strong></div>`).join("")}</div>
    <p class="muted small-text">此流程未验证包是否存在、版本兼容性或间接依赖解析结果。</p></section>
    <section class="dependency-declaration-card"><div class="dependency-card-heading"><div><h3>环境版本与发布绑定</h3><p>每个版本保存一份固定依赖清单；升级创建新版本，回退时恢复历史清单。</p></div></div>
    <div class="dependency-snapshot-summary"><div><strong>${selected ? `草稿选择 env-v${selected.number}` : "请先准备环境"}</strong><p class="muted small-text">${binding ? `模拟发布绑定：${escapeHTML(shortId(binding.revision))} → env-v${binding.number}。修改草稿不会改变此绑定。` : "尚无模拟发布绑定。此处的操作独立于页面顶部的真实发布。"}</p></div>${button("模拟发布绑定", "dependency-demo-bind", "", !selected || build || ui.dirty ? 'disabled title="请先保存代码并准备示意环境"' : "")}</div>
    ${versionRows ? `<div class="table-wrap"><table class="data-table dependency-version-table"><thead><tr><th>环境版本</th><th>锁定的直接依赖</th><th>生成时间</th><th>模拟发布绑定</th><th>操作</th></tr></thead><tbody>${versionRows}</tbody></table></div>` : '<p class="dependency-empty">准备环境后，这里会生成可恢复的版本快照。</p>'}</section>
    <div class="dependency-actual-link"><span class="muted small-text">需要实际安装依赖并调试代码？</span>${button("进入现有本地安装", "dependency-demo-actual", "text", "", "arrow-right")}</div>
  </section>`;
}

function dependencyDemoPackageDialog(index = null, kind = "public") {
  const item = index === null ? {} : dependencyDemoState().declarations[index];
  if (!item) throw new Error("依赖声明已变化，请重新打开。");
  const upload = kind === "sdk";
  dialog(upload ? "上传厂商 SDK（示意）" : index === null ? "添加 Python 包" : "修改 Python 包", `<div class="dependency-package-form">${field("包名称", `<input class="input" id="dependency-demo-name" aria-label="依赖包名称" maxlength="120" value="${escapeHTML(item.name || "")}" placeholder="${upload ? "例如 vendor-sdk" : "例如 requests"}">`, "填写安装包名称，可能与 import 名称不同。")}${field("固定版本", `<input class="input" id="dependency-demo-version" aria-label="依赖包版本" maxlength="80" value="${escapeHTML(item.version || "")}" placeholder="例如 2.32.5">`, "填写具体版本，便于重复构建与回退。")}${upload ? '<div class="dependency-package-file"><label for="dependency-demo-file">SDK 安装包</label><input class="input" id="dependency-demo-file" type="file" accept=".whl,.tar.gz" aria-label="厂商 SDK 安装包"><p class="muted small-text">选择 .whl 或 .tar.gz。示意仅记录文件名与大小，不读取文件内容或上传文件。</p></div>' : ""}</div><p id="dependency-demo-error" class="dependency-form-error" role="alert" hidden></p>${notice(upload ? "保存后进入当前浏览器的租户 SDK 目录，并添加到此连接器声明；其他连接器也可选择该版本。" : "平台将按声明准备依赖和间接依赖。本次仅保存声明，不会访问包仓库。")}`, `${button("取消", "close-modal")}${button(upload ? "保存到目录并添加" : "保存声明", "dependency-demo-submit", "primary")}`);
  Object.assign(ui.modal, { type: "dependency-declaration", dependencySourceId: ui.source.id, dependencyIndex: index, dependencyKind: kind });
}

function dependencyDemoLibraryDialog() {
  const packages = dependencyDemoLibrary();
  dialog("租户 SDK 目录（示意）", `<p class="muted small-text">同一租户的连接器可复用 SDK 文件，各自选择并锁定版本。本 Demo 的目录仅保存在当前浏览器。</p><div class="dependency-tenant-packages">${packages.length ? packages.map((item, index) => `<label class="dependency-tenant-package"><input type="radio" name="dependency-demo-sdk" value="${index}" ${index === 0 ? "checked" : ""}><span><strong>${escapeHTML(item.name)}</strong><small>${escapeHTML(item.filename)} · ${escapeHTML(dependencySize(item.size))}</small></span><code>${escapeHTML(item.version)}</code></label>`).join("") : '<p class="dependency-empty">目录中还没有 SDK，请先选择一个厂商安装包。</p>'}</div><p id="dependency-demo-error" class="dependency-form-error" role="alert" hidden></p>`, `${button("上传 SDK", "dependency-demo-upload", "", "", "plus")}<span class="spacer"></span>${button("取消", "close-modal")}${button("添加所选版本", "dependency-demo-select-sdk", "primary", packages.length ? "" : "disabled")}`, true);
  Object.assign(ui.modal, { type: "dependency-sdk-library", dependencySourceId: ui.source.id });
}

function dependencyDemoNormalize(name) {
  return name.toLowerCase().replace(/[-_.]+/g, "-");
}

function dependencyDemoAddDeclaration(item, index = null) {
  const sourceId = ui.modal?.dependencySourceId;
  if (!sourceId || ui.source?.id !== sourceId) throw new Error("当前连接器已变化，请重新打开依赖声明。");
  const state = dependencyDemoState(sourceId);
  if (state.declarations.some((entry, entryIndex) => entryIndex !== index && dependencyDemoNormalize(entry.name) === dependencyDemoNormalize(item.name))) throw new Error("已声明同名依赖，请先修改或移除原声明。");
  if (index === null) state.declarations.push(item);
  else state.declarations[index] = item;
  state.selectedVersion = null;
  dependencyDemoSave(sourceId);
  closeDialog();
  dependencyDemoRefresh(sourceId);
  toast("依赖声明已保存到浏览器，尚未安装任何包。");
}

function dependencyDemoSubmit() {
  const name = document.getElementById("dependency-demo-name").value.trim();
  const version = document.getElementById("dependency-demo-version").value.trim();
  if (!/^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$/.test(name)) throw new Error("请填写有效的 Python 包名称，例如 requests 或 vendor-sdk。");
  if (!/^[0-9][A-Za-z0-9.!+_-]*$/.test(version)) throw new Error("请填写具体版本，例如 2.32.5；不要填写 >=、* 或 latest。");
  const kind = ui.modal.dependencyKind;
  const item = { name, version, kind };
  if (kind === "sdk") {
    const file = document.getElementById("dependency-demo-file").files[0];
    if (!file || !/\.(whl|tar\.gz)$/i.test(file.name)) throw new Error("请选择 .whl 或 .tar.gz 格式的 SDK 安装包。");
    Object.assign(item, { filename: file.name, size: file.size });
    const state = dependencyDemoState();
    if (state.declarations.some(entry => dependencyDemoNormalize(entry.name) === dependencyDemoNormalize(name))) throw new Error("已声明同名依赖，请先移除原声明，再选择 SDK 版本。");
    const library = dependencyDemoLibrary();
    const existing = library.find(entry => dependencyDemoNormalize(entry.name) === dependencyDemoNormalize(name) && entry.version === version);
    if (existing && existing.filename !== item.filename) throw new Error("目录中该包的相同版本已对应其他文件，请使用新版本号。");
    if (!existing) library.push({ ...item });
    dependencyDemoWrite("tenant-sdk-library", library);
  }
  dependencyDemoAddDeclaration(item, ui.modal.dependencyIndex);
}

function dependencyDemoPrepare() {
  const sourceId = ui.source.id;
  if (dependencyDemoBuilds.has(sourceId)) return;
  const state = dependencyDemoState(sourceId);
  const declarations = JSON.parse(JSON.stringify(state.declarations));
  const build = { step: 0 };
  state.selectedVersion = null;
  dependencyDemoBuilds.set(sourceId, build);
  dependencyDemoSave(sourceId);
  dependencyDemoRefresh(sourceId);
  function advance() {
    build.step += 1;
    if (build.step < 4) {
      dependencyDemoRefresh(sourceId);
      setTimeout(advance, 450);
      return;
    }
    const number = Math.max(0, ...state.versions.map(version => version.number)) + 1;
    const snapshot = { id: `env-${number}`, number, createdAt: new Date().toISOString(), declarations };
    state.versions.push(snapshot);
    state.selectedVersion = snapshot.id;
    dependencyDemoBuilds.delete(sourceId);
    dependencyDemoSave(sourceId);
    dependencyDemoRefresh(sourceId);
    if (ui.source?.id === sourceId) toast(`已生成 env-v${number} 示意快照，未实际安装或检查依赖。`);
  }
  setTimeout(advance, 450);
}

function dependencyDemoAction(name, element) {
  try {
    if (name === "dependency-demo-actual" || name === "dependency-demo-declarations") {
      ui.dependencyDemoActual = name === "dependency-demo-actual" ? ui.source.id : null;
      sourcePage();
      return;
    }
    if (name === "dependency-demo-submit") return dependencyDemoSubmit();
    if (name === "dependency-demo-select-sdk") {
      const selected = modalRoot.querySelector('input[name="dependency-demo-sdk"]:checked');
      const item = selected && dependencyDemoLibrary()[Number(selected.value)];
      if (!item) throw new Error("请选择一个 SDK 版本。");
      return dependencyDemoAddDeclaration({ ...item });
    }
    if (dependencyDemoBuilds.has(ui.source.id)) throw new Error("请等待示意环境准备结束。");
    if (name === "dependency-demo-add") return dependencyDemoPackageDialog();
    if (name === "dependency-demo-edit") return dependencyDemoPackageDialog(Number(element.dataset.index));
    if (name === "dependency-demo-upload") return dependencyDemoPackageDialog(null, "sdk");
    if (name === "dependency-demo-library") return dependencyDemoLibraryDialog();
    if (name === "dependency-demo-prepare") return dependencyDemoPrepare();
    const state = dependencyDemoState();
    if (name === "dependency-demo-remove") {
      state.declarations.splice(Number(element.dataset.index), 1);
      state.selectedVersion = null;
    }
    if (name === "dependency-demo-restore") {
      const snapshot = state.versions.find(version => version.id === element.dataset.version);
      if (!snapshot) throw new Error("该环境版本不存在。");
      state.declarations = JSON.parse(JSON.stringify(snapshot.declarations));
      state.selectedVersion = snapshot.id;
      toast(`已将 env-v${snapshot.number} 恢复到示意草稿，实际运行环境保持原状。`);
    }
    if (name === "dependency-demo-bind") {
      const snapshot = state.versions.find(version => version.id === state.selectedVersion);
      if (!snapshot || ui.dirty) throw new Error("请先保存代码并准备示意环境。");
      state.binding = { environmentId: snapshot.id, number: snapshot.number, revision: ui.source.revision };
      toast("已记录模拟发布绑定，页面顶部的真实发布状态保持原状。");
    }
    dependencyDemoSave();
    sourcePage();
  } catch (error) {
    const target = document.getElementById("dependency-demo-error");
    if (!target) throw error;
    target.textContent = error.message;
    target.hidden = false;
  }
}

document.addEventListener("change", event => {
  if (event.target.id !== "dependency-demo-file") return;
  const file = event.target.files[0];
  if (!file) return;
  const match = /^(.+?)-([0-9][^-]*)-.*\.whl$/i.exec(file.name) || /^(.+)-([0-9][A-Za-z0-9.!+_-]*)\.tar\.gz$/i.exec(file.name);
  if (!match) return;
  const name = document.getElementById("dependency-demo-name");
  const version = document.getElementById("dependency-demo-version");
  if (!name.value) name.value = match[1].replace(/_/g, "-");
  if (!version.value) version.value = match[2];
});
