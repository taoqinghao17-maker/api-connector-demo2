"use strict";

(() => {
  const controls = new WeakMap();
  let active = null;
  let serial = 0;
  let scheduled = false;

  function closeDropdown(restoreFocus = false) {
    if (!active) return;
    const current = active;
    active = null;
    current.popup.remove();
    current.control.trigger.setAttribute("aria-expanded", "false");
    current.control.trigger.removeAttribute("aria-activedescendant");
    if (restoreFocus && current.control.trigger.isConnected) current.control.trigger.focus();
  }

  function displayLabel(select) {
    const explicit = select.getAttribute("aria-label");
    if (explicit) return explicit;
    const labels = [...(select.labels || [])].map(label => {
      const copy = label.cloneNode(true);
      copy.querySelectorAll("select, .fdc-select").forEach(control => control.remove());
      return copy.textContent.replace(/\s+/g, " ").trim();
    });
    return labels.filter(Boolean).join(" ") || "请选择";
  }

  function optionGroup(option) {
    return option.parentElement?.tagName === "OPTGROUP" ? option.parentElement : null;
  }

  function syncControl(select, control) {
    const selected = select.options[select.selectedIndex];
    const caption = selected?.label || "请选择";
    const label = displayLabel(select);
    if (control.caption.textContent !== caption) control.caption.textContent = caption;
    if (control.trigger.getAttribute("aria-label") !== label) control.trigger.setAttribute("aria-label", label);
    if (control.trigger.disabled !== select.disabled) control.trigger.disabled = select.disabled;
    control.trigger.title = caption;
    control.wrapper.classList.toggle("is-placeholder", !select.value);
  }

  function enhanceSelect(select) {
    let control = controls.get(select);
    if (control) { syncControl(select, control); return control; }
    const hadFocus = document.activeElement === select;
    const wrapper = document.createElement("span");
    wrapper.className = "fdc-select";
    const trigger = document.createElement("button");
    trigger.type = "button";
    trigger.className = "fdc-select-trigger";
    trigger.id = `${select.id || `dropdown-${++serial}`}-trigger`;
    trigger.setAttribute("role", "combobox");
    trigger.setAttribute("aria-haspopup", "listbox");
    trigger.setAttribute("aria-expanded", "false");
    trigger.setAttribute("aria-controls", `${trigger.id}-options`);
    const caption = document.createElement("span");
    caption.className = "fdc-select-caption";
    const arrow = document.createElement("span");
    arrow.className = "fdc-select-arrow";
    arrow.setAttribute("aria-hidden", "true");
    trigger.append(caption, arrow);
    select.before(wrapper);
    wrapper.append(select, trigger);
    select.classList.add("fdc-native-select");
    select.setAttribute("aria-hidden", "true");
    select.tabIndex = -1;
    control = { wrapper, trigger, caption };
    controls.set(select, control);
    syncControl(select, control);
    trigger.addEventListener("click", event => {
      event.preventDefault();
      if (active?.select === select) closeDropdown();
      else openDropdown(select, control);
    });
    trigger.addEventListener("keydown", event => {
      if (!["ArrowDown", "ArrowUp", "Home", "End", "Enter", " "].includes(event.key) || select.disabled) return;
      event.preventDefault();
      event.stopPropagation();
      openDropdown(select, control);
      if (event.key === "Home") setActiveOption(0);
      else if (event.key === "End") setActiveOption(active.options.length - 1);
    });
    select.addEventListener("focus", () => control.trigger.focus());
    select.addEventListener("click", event => {
      event.preventDefault();
      if (!select.disabled) openDropdown(select, control);
    });
    if (hadFocus) trigger.focus({ preventScroll: true });
    return control;
  }

  function setActiveOption(index) {
    if (!active?.options.length) return;
    active.index = Math.max(0, Math.min(index, active.options.length - 1));
    active.options.forEach((item, position) => item.node.classList.toggle("is-active", position === active.index));
    const current = active.options[active.index].node;
    active.control.trigger.setAttribute("aria-activedescendant", current.id);
    current.scrollIntoView({ block: "nearest" });
  }

  function positionDropdown() {
    if (!active) return;
    if (!active.control.trigger.isConnected) { closeDropdown(); return; }
    const rect = active.control.trigger.getBoundingClientRect();
    const width = Math.min(Math.max(rect.width, 160), window.innerWidth - 16);
    active.popup.style.width = `${width}px`;
    const below = window.innerHeight - rect.bottom - 12;
    const above = rect.top - 12;
    const upward = below < Math.min(active.popup.scrollHeight, 280) && above > below;
    const available = Math.max(40, upward ? above : below);
    const height = Math.min(280, available);
    active.popup.style.maxHeight = `${height}px`;
    active.popup.style.left = `${Math.max(8, Math.min(rect.left, window.innerWidth - width - 8))}px`;
    active.popup.style.top = upward ? "auto" : `${rect.bottom + 5}px`;
    active.popup.style.bottom = upward ? `${window.innerHeight - rect.top + 5}px` : "auto";
  }

  function chooseOption(index) {
    if (!active?.options[index]) return;
    const current = active;
    const value = current.options[index].value;
    const selectId = current.select.id;
    closeDropdown(true);
    if (current.select.value === value) return;
    current.select.value = value;
    syncControl(current.select, current.control);
    current.select.dispatchEvent(new Event("change", { bubbles: true }));
    queueMicrotask(() => {
      const replacement = selectId && document.getElementById(selectId);
      if (!replacement || replacement.tagName !== "SELECT") return;
      const control = enhanceSelect(replacement);
      if (document.activeElement === document.body || document.activeElement === replacement) control.trigger.focus({ preventScroll: true });
    });
  }

  function openDropdown(select, control) {
    if (select.disabled) return;
    closeDropdown();
    const popup = document.createElement("div");
    popup.className = "fdc-dropdown-options";
    popup.id = `${control.trigger.id}-options`;
    popup.setAttribute("role", "listbox");
    popup.setAttribute("aria-label", displayLabel(select));
    const options = [];
    const groups = new Map();
    [...select.options].forEach((option, position) => {
      const group = optionGroup(option);
      if (option.hidden || group?.hidden) return;
      const disabled = option.disabled || Boolean(group?.disabled);
      let container = popup;
      if (group) {
        if (!groups.has(group)) {
          const groupNode = document.createElement("div");
          groupNode.setAttribute("role", "group");
          groupNode.setAttribute("aria-label", group.label);
          const heading = document.createElement("div");
          heading.className = "fdc-dropdown-group-label";
          heading.setAttribute("aria-hidden", "true");
          heading.textContent = group.label;
          groupNode.append(heading);
          popup.append(groupNode);
          groups.set(group, groupNode);
        }
        container = groups.get(group);
      }
      const node = document.createElement("div");
      node.className = "fdc-dropdown-option";
      node.id = `${popup.id}-${position}`;
      node.setAttribute("role", "option");
      node.setAttribute("aria-selected", String(option.selected));
      node.setAttribute("aria-disabled", String(disabled));
      const caption = document.createElement("span");
      caption.textContent = option.label;
      const mark = document.createElement("span");
      mark.className = "fdc-dropdown-check";
      mark.textContent = option.selected ? "✓" : "";
      mark.setAttribute("aria-hidden", "true");
      node.append(caption, mark);
      container.append(node);
      node.addEventListener("pointerdown", event => event.preventDefault());
      if (disabled) return;
      const index = options.length;
      options.push({ node, value: option.value });
      node.addEventListener("pointermove", () => { if (active?.index !== index) setActiveOption(index); });
      node.addEventListener("click", () => chooseOption(index));
    });
    document.body.append(popup);
    active = { select, control, popup, options, index: -1, signature: optionSignature(select) };
    control.trigger.setAttribute("aria-expanded", "true");
    positionDropdown();
    setActiveOption(Math.max(0, options.findIndex(item => item.value === select.value)));
  }

  document.addEventListener("keydown", event => {
    if (!active) return;
    if (event.key === "Tab") { closeDropdown(); return; }
    if (!["ArrowDown", "ArrowUp", "Home", "End", "Enter", " ", "Escape"].includes(event.key)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (event.key === "Escape") closeDropdown(true);
    else if (event.key === "Enter" || event.key === " ") chooseOption(active.index);
    else if (event.key === "Home") setActiveOption(0);
    else if (event.key === "End") setActiveOption(active.options.length - 1);
    else setActiveOption(active.index + (event.key === "ArrowDown" ? 1 : -1));
  }, true);

  document.addEventListener("pointerdown", event => {
    if (active && !active.popup.contains(event.target) && !active.control.wrapper.contains(event.target)) closeDropdown();
  }, true);
  document.addEventListener("change", event => {
    if (event.target.tagName === "SELECT") {
      const control = controls.get(event.target);
      if (control) syncControl(event.target, control);
    }
  });
  window.addEventListener("resize", positionDropdown);
  document.addEventListener("scroll", event => {
    if (active && !active.popup.contains(event.target)) positionDropdown();
  }, true);

  function scanSelects() {
    scheduled = false;
    document.querySelectorAll("select:not([multiple])").forEach(enhanceSelect);
    if (active && !active.select.isConnected) closeDropdown();
    else if (active && optionSignature(active.select) !== active.signature) openDropdown(active.select, active.control);
  }

  function optionSignature(select) {
    return JSON.stringify([...select.options].map(option => {
      const group = optionGroup(option);
      return [option.value, option.label, option.disabled, option.hidden, option.selected, group?.label, group?.disabled, group?.hidden];
    }));
  }

  const observer = new MutationObserver(() => {
    if (scheduled) return;
    scheduled = true;
    queueMicrotask(scanSelects);
  });
  scanSelects();
  observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["selected", "disabled", "hidden", "value", "label", "aria-label"] });
})();
