/**
 * Render loop and local keyboard, focus, pointer and drag interactions.
 * Rendering is region-based: each region gets an HTML string and is only patched when that string
 * changes, so live seat ticks do not rebuild the plan list under the pointer or close an open <select>.
 */

import { createApi } from "./api.js";
import { ROW_LIMIT, DARK_QUERY, THEME_KEY, requestRender, resumeRender, setRenderer, store, suspendRender, tabFromHash, themeFor, classesById } from "./store.js";
import { ageText, buildModel, creditScheduleMeta, h, swapTarget } from "./model.js";
import { createActions } from "./actions.js";
import { fillResults } from "./results.js";
import { createSync } from "./sync.js";
import { unlockAudio } from "./notifications.js";
import { renderAlerts, renderLoginTopbar, renderSidebar } from "./render-header.js";
import { renderTimetable, renderTimetableLayer } from "./render-timetable.js";
import { renderPlan } from "./render-plan.js";
import { catalogResults, renderCatalog, renderLog, renderSettings } from "./render-tabs.js";
import { renderLogin, setupStep } from "./render-login.js";
import { pickerResults, renderDrawer, renderModal, renderToasts } from "./render-overlays.js";

const api = createApi();
store.api = api;
const ui = store.ui;

const appEl = document.getElementById("app");
const drawerRoot = document.getElementById("drawer-root");
const modalRoot = document.getElementById("modal-root");
const toastRoot = document.getElementById("toast-root");
const $ = (id) => document.getElementById(id);

// --- Region patching ---------------------------------------------------------------------

const lastHtml = new WeakMap();
let generation = 0;
let restoringFocus = false;

const KEY_ATTRS = ["act", "change", "key", "alert", "id", "item", "class", "tab", "idx", "mode", "theme",
                   "scenario", "day", "period", "periodEnd", "state", "outcome", "type", "resolution"];

function focusKey(el) {
  if (!el || el === document.body) return null;
  if (el.id) return { domId: el.id };
  if (el.dataset?.act || el.dataset?.change) return Object.fromEntries(KEY_ATTRS.map((k) => [k, el.dataset[k] ?? ""]));
  return null;
}

function findByKey(root, key) {
  if (key.domId) return document.getElementById(key.domId);
  const [attr, match] = key.act ? ["act", key.act] : ["change", key.change];
  for (const el of root.querySelectorAll(`[data-${attr}="${CSS.escape(match)}"]`)) {
    if (KEY_ATTRS.every((k) => (el.dataset[k] ?? "") === key[k])) return el;
  }
  return null;
}

function patch(el, html) {
  if (!el) return false;
  const prev = lastHtml.get(el);
  if (prev && prev.gen === generation && prev.html === html) return false;
  const active = document.activeElement;
  const inside = active && active !== document.body && el.contains(active);
  const key = inside ? focusKey(active) : null;
  let sel = null;
  if (inside && typeof active.selectionStart === "number") sel = [active.selectionStart, active.selectionEnd];
  const scrolls = [...el.querySelectorAll("[data-scroll-key]")].map((e) => [e.dataset.scrollKey, e.scrollTop, e.scrollLeft]);
  const draft = new Map([...el.querySelectorAll("input[data-draft]")].map((input) => [input.id, input.value]));
  const opened = new Set([...el.querySelectorAll("details[data-open-key][open]")].map((d) => d.dataset.openKey));
  el.innerHTML = html;
  for (const d of el.querySelectorAll("details[data-open-key]")) {
    if (opened.has(d.dataset.openKey)) d.open = true;
  }
  for (const input of el.querySelectorAll("input[data-draft]")) {
    if (draft.has(input.id)) input.value = draft.get(input.id);
  }
  lastHtml.set(el, { gen: generation, html });
  for (const [k, top, left] of scrolls) {
    const e = el.querySelector(`[data-scroll-key="${CSS.escape(k)}"]`);
    if (e) {
      e.scrollTop = top;
      e.scrollLeft = left;
    }
  }
  if (key) {
    const e = findByKey(el, key);
    if (e) {
      restoringFocus = true;
      e.focus({ preventScroll: true });
      restoringFocus = false;
      if (sel && typeof e.setSelectionRange === "function") {
        try {
          e.setSelectionRange(sel[0], sel[1]);
        } catch {
          /* input types without selection */
        }
      }
    }
  }
  return true;
}

/** Re-sync every region with state, e.g. after a rejected change left a checkbox in the wrong position. */
function invalidate() {
  generation += 1;
  requestRender();
}

let skeleton = null;
function ensureSkeleton(mode) {
  if (skeleton === mode) return;
  skeleton = mode;
  if (mode === "app") {
    appEl.innerHTML = `<aside class="sidebar"><div id="r-side" class="side-scroll"></div></aside><div class="main-col"><div id="r-alerts" class="alerts"></div><main id="r-main" class="workspace"></main></div>`;
  } else if (mode === "login") {
    appEl.innerHTML = `<header id="r-top" class="login-top"></header><main id="r-main" class="workspace login-main"></main>`;
  } else {
    appEl.innerHTML = `<main id="r-boot" class="workspace"></main>`;
  }
}

const VIEW_TITLES = { plan: "Lịch và kế hoạch", catalog: "Danh mục và lớp đã đăng ký", log: "Nhật ký gửi", settings: "Cài đặt" };
const viewTitle = (tab) => `<h1 class="sr-only">${VIEW_TITLES[tab]}</h1>`;
const PLAN_SKELETON = `${viewTitle("plan")}<div class="planner-split"><section id="r-tt" class="timetable-pane" aria-label="Lịch tuần"></section><section id="r-plan" class="plan-pane" aria-label="Lịch chính"></section></div>`;

let modalOpener = null;
let drawerOpener = null;
let hadModal = false;
let hadDrawer = false;

function searchResults(m) {
  if (store.classes.length <= ROW_LIMIT) return null;
  if (ui.tab === "catalog") return catalogResults(m);
  return ui.tab === "plan" && ui.picker ? pickerResults(m) : null;
}

function updateSearch() {
  if (!store.server || setupStep(store.server)) return;
  const m = buildModel(store);
  const results = searchResults(m);
  const root = ui.tab === "catalog" ? $("r-main") : drawerRoot;
  if (!results || !root?.querySelector("[data-results]")) return requestRender();
  fillResults(root, results, m, tickAges);
  if (ui.tab === "plan" && $("r-tt")?.querySelector(".tt-preview")) updateTimetableLayer(m);
}

function render() {
  document.documentElement.dataset.theme = ui.theme;
  if (!store.server) {
    ensureSkeleton("boot");
    patch($("r-boot"), store.bootError
      ? `<p class="boot" role="alert">${h(store.bootError)} <button type="button" class="btn" data-act="retry-state">Thử lại</button></p>`
      : `<p class="boot">Đang tải trạng thái…</p>`);
    return;
  }
  const m = buildModel(store);
  const md = ui.modal;
  if (md?.kind === "swap" && md.phase === "choose" && md.toId
      && (md.toId === md.fromId || m.regSet.has(md.toId) || !swapTarget(m, md))) {
    md.toId = null;
    md.ack = false;
  }
  const step = setupStep(store.server);
  const results = step ? null : searchResults(m);
  const modalOpen = !step && Boolean(ui.modal);
  const drawerOpen = !step && ui.tab === "plan" && Boolean(ui.picker);
  if (modalOpen && !hadModal) modalOpener = focusKey(document.activeElement);
  if (drawerOpen && !hadDrawer) drawerOpener = focusKey(document.activeElement);
  const restore = hadModal && !modalOpen ? modalOpener : hadDrawer && !drawerOpen ? drawerOpener : null;
  hadModal = modalOpen;
  hadDrawer = drawerOpen;
  if (step) {
    ensureSkeleton("login");
    patch($("r-top"), renderLoginTopbar(m));
    patch($("r-main"), renderLogin(m));
  } else {
    ensureSkeleton("app");
    const mainEl = $("r-main");
    if (mainEl) {
      mainEl.setAttribute("role", "tabpanel");
      mainEl.setAttribute("aria-labelledby", `tab-${ui.tab}`);
    }
    patch($("r-side"), renderSidebar(m));
    patchAlerts(renderAlerts(m));
    if (ui.tab === "plan") {
      patch($("r-main"), PLAN_SKELETON);
      patch($("r-tt"), renderTimetable(m, {}));
      updateTimetableLayer(m);
      patch($("r-plan"), renderPlan(m));
    } else {
      patch($("r-main"), viewTitle(ui.tab) + (ui.tab === "catalog" ? renderCatalog(m, results) : ui.tab === "log" ? renderLog(m) : renderSettings(m)));
    }
    const hashTab = tabFromHash(location.hash);
    if (hashTab !== ui.tab) history[hashTab ? "pushState" : "replaceState"](null, "", `#${ui.tab}`);
  }
  patch(drawerRoot, step || ui.tab !== "plan" ? "" : renderDrawer(m, results));
  if (results) fillResults(drawerOpen ? drawerRoot : $("r-main"), results, m, tickAges);
  patchModal(step ? null : ui.modal, step ? "" : renderModal(m));
  appEl.inert = modalOpen;
  drawerRoot.inert = modalOpen;
  patch(toastRoot, renderToasts(ui));
  afterRender();
  if (restore && (!modalOpen || modalRoot.contains(document.activeElement))) {
    const opener = findByKey(document, restore);
    if (opener && !opener.disabled) opener.focus({ preventScroll: true });
  }
}

function patchAlerts(html) {
  const strip = $("r-alerts");
  const hadFocus = strip.contains(document.activeElement);
  if (!patch(strip, html)) return;
  fitAlerts();
  const active = document.activeElement;
  if (hadFocus && (!strip.contains(active) || !active.getClientRects().length)) {
    const buttons = [...strip.querySelectorAll("button:not(:disabled)")].filter((button) => button.getClientRects().length);
    const next = buttons.find((button) => button.dataset.act === "toggle-alerts") ?? buttons[0] ?? $("tab-" + ui.tab);
    next?.focus();
  }
}

function fitAlerts() {
  const el = $("r-alerts");
  if (!el) return;
  const top = el.scrollTop;
  el.classList.remove("is-collapsed", "is-expanded");
  if (el.querySelectorAll(".alert-row").length > 1 && el.scrollHeight > el.clientHeight + 1) {
    el.classList.add(ui.alertsExpanded ? "is-expanded" : "is-collapsed");
    el.scrollTop = ui.alertsExpanded ? top : 0;
  }
  markAlertsEnd(el);
}

function markAlertsEnd(el) {
  el.classList.toggle("at-end", el.scrollTop + el.clientHeight >= el.scrollHeight - 2);
}

window.addEventListener("resize", fitAlerts);
document.addEventListener("scroll", (e) => {
  if (e.target?.id === "r-alerts") markAlertsEnd(e.target);
}, true);
document.addEventListener("toggle", (e) => {
  if (e.target?.classList?.contains("legend-pop")) ui.legendOpen = e.target.open;
}, true);

let renderedModal = null;

function patchModal(md, html) {
  const select = modalRoot.querySelector("#swap-to");
  if (md === renderedModal && md?.kind === "swap" && md.phase !== "done" && select) {
    const next = document.createElement("template");
    next.innerHTML = html;
    const nextSelect = next.content.querySelector("#swap-to");
    if (nextSelect) {
      modalRoot.querySelector(".modal-box").className = next.content.querySelector(".modal-box").className;
      const options = (el) => el.innerHTML.replace(/\sselected(?:="")?/g, "");
      const optionsChanged = options(select) !== options(nextSelect);
      if (optionsChanged) select.innerHTML = nextSelect.innerHTML;
      if ((optionsChanged || document.activeElement !== select) && select.value !== nextSelect.value) {
        select.value = nextSelect.value;
      }
      select.disabled = nextSelect.disabled;
      for (const selector of [".modal-head", "[data-modal-part=swap-source]", "[data-modal-part=swap-load]",
                             "[data-modal-part=swap-detail]", ".modal-foot"]) {
        patch(modalRoot.querySelector(selector), next.content.querySelector(selector).innerHTML);
      }
      return;
    }
  }
  renderedModal = md;
  patch(modalRoot, html);
}

function afterRender() {
  const md = ui.modal;
  if (md && md._focusedPhase !== (md.phase || "open")) {
    md._focusedPhase = md.phase || "open";
    (modalRoot.querySelector("[data-autofocus]") || modalRoot.querySelector("button"))?.focus();
  }
  if (ui.picker && !ui.picker._focused) {
    ui.picker._focused = true;
    if (ui.picker.mode !== "slot") $("picker-q")?.focus();
    else drawerRoot.querySelector(".picker-item button")?.focus();
  }
  if (ui.scrollToItem) {
    const row = document.querySelector(`.plan-row[data-item="${CSS.escape(ui.scrollToItem)}"]`);
    ui.scrollToItem = null;
    row?.scrollIntoView({ block: "nearest" });
  }
  placeTtPop();
  markLinkedRow();
  if (ui.focusSelector) {
    const target = document.querySelector(ui.focusSelector);
    ui.focusSelector = null;
    target?.focus({ preventScroll: true });
  }
  tickAges();
}

setRenderer(render);

// --- Live ages (updated in place, never via a full render) -----------------------------

function tickAges(root = document) {
  const byId = classesById();
  const extra = new Map();
  const modal = ui.modal;
  for (const cls of [modal?.cls, modal?.from, ...(modal?.extraClasses ?? [])]) {
    if (cls && !byId.has(cls.class_id)) extra.set(cls.class_id, cls);
  }
  const tsOf = (cid) => (byId.get(cid) ?? extra.get(cid))?.updated_at;
  let latest = 0;
  for (const it of store.server?.plan || []) {
    for (const o of it.options) {
      const c = byId.get(o.class_id);
      if (c?.updated_at && c.empty != null) latest = Math.max(latest, c.updated_at);
    }
  }
  for (const el of root.querySelectorAll(".age")) {
    const health = store.server?.health;
    const live = ["watching", "throttled"].includes(health?.status);
    const interval = health?.actual_interval_s || health?.target_interval_s || 1;
    const ts = "cid" in el.dataset ? tsOf(el.dataset.cid)
      : "quota" in el.dataset ? health?.quota_checked_at ?? store.server?.gate?.last_checked_at
      : "latest" in el.dataset ? latest || null : parseFloat(el.dataset.ageTs);
    const sa = "watched" in el.dataset ? (live ? Math.max(2 * interval, 2) + 0.5 : 65) : parseFloat(el.dataset.staleBase);
    const a = ageText(Number.isFinite(ts) ? ts : null, Number.isFinite(sa) ? sa : null);
    const text = (el.dataset.prefix || "") + a.text;
    if (el.textContent !== text) el.textContent = text;
    el.classList.toggle("stale", a.stale);
    if ("hideFresh" in el.dataset) el.hidden = !a.stale;
  }
}
let lastCreditSemKey = null;
let lastCreditPhase = null;
setInterval(() => {
  tickAges();
  const semKey = store.server?.semester?.semester_key || null;
  if (semKey) {
    const phase = creditScheduleMeta(store.server).phase;
    if (semKey === lastCreditSemKey && lastCreditPhase && lastCreditPhase !== phase) {
      lastCreditPhase = phase;
      requestRender();
    } else {
      lastCreditSemKey = semKey;
      lastCreditPhase = phase;
    }
  }
}, 1000);

const { start, resync, refreshLog } = createSync(api);
const { ACTIONS, closeModal, moveItem, reorderItems, selectItem } = createActions({ api, resync, refreshLog, invalidate, updateSearch });

window.addEventListener("hashchange", () => {
  const tab = tabFromHash(location.hash);
  if (tab && tab !== ui.tab && store.server && !setupStep(store.server)) ACTIONS.tab({ dataset: { tab } });
});

window.matchMedia?.(DARK_QUERY).addEventListener?.("change", (e) => {
  const next = themeFor(localStorage.getItem(THEME_KEY), e.matches);
  if (next === ui.theme) return;
  ui.theme = next;
  requestRender();
});

// --- Hover / focus link between plan rows and grid ---------------------------------------

function markLinkedRow() {
  for (const r of document.querySelectorAll(".plan-row.is-linked")) {
    if (r.dataset.item !== ui.hoverItemId) r.classList.remove("is-linked");
  }
  if (ui.hoverItemId) document.querySelector(`.plan-row[data-item="${CSS.escape(ui.hoverItemId)}"]`)?.classList.add("is-linked");
}

function updateTimetableLayer(m) {
  const tt = $("r-tt");
  const grid = tt?.querySelector(".tt-grid");
  if (!grid) return;
  const layer = renderTimetableLayer(m);
  grid.style.gridTemplateRows = layer.rows;
  tt.querySelector("#show-all-dp").parentElement.title = layer.title;
  for (const marker of tt.querySelectorAll("[data-dp-marker]")) marker.hidden = !layer.showMarker;
  for (const column of grid.querySelectorAll("[data-tt-day]")) {
    patch(column, layer.columns.get(Number(column.dataset.ttDay)));
  }
  patch(grid.querySelector("[data-tt-overlays]"), layer.overlays);
}

function setHover(id) {
  if (id === ui.hoverItemId) return;
  ui.hoverItemId = id;
  markLinkedRow();
  if (!store.server || setupStep(store.server) || ui.tab !== "plan") return;
  updateTimetableLayer(buildModel(store));
  placeTtPop();
}

function setPreview(classId) {
  const cls = classId
    ? store.classes.find((c) => c.class_id === classId) || store.server?.registered?.find((c) => c.class_id === classId)
    : null;
  const next = cls?.parse_ok ? cls.class_id : null;
  if (next === ui.previewClassId) return;
  ui.previewClassId = next;
  if (!store.server || setupStep(store.server) || ui.tab !== "plan") return;
  updateTimetableLayer(buildModel(store));
}

function placeTtPop() {
  const pop = document.getElementById("tt-pop");
  if (!pop) return;
  const block = document.querySelector(`.tt-block[data-pop="${CSS.escape(ui.ttPop || "")}"]`);
  const grid = pop.closest(".tt-grid");
  const scroller = grid?.parentElement;
  if (!block || !scroller) return;
  const g = grid.getBoundingClientRect();
  const b = block.getBoundingClientRect();
  const s = scroller.getBoundingClientRect();
  const w = pop.offsetWidth;
  const hgt = pop.offsetHeight;
  const below = b.bottom + 4 + hgt <= s.bottom || b.top - 4 - hgt < s.top;
  pop.style.top = `${(below ? b.bottom + 4 : b.top - 4 - hgt) - g.top}px`;
  pop.style.left = `${Math.max(0, Math.min(b.left - g.left, g.width - w))}px`;
}

let ttPopBy = null;

function setTtPop(key, by = null) {
  if ((key || null) === ui.ttPop) return;
  ui.ttPop = key || null;
  ttPopBy = key ? by : null;
  if (!store.server || setupStep(store.server) || ui.tab !== "plan") return;
  updateTimetableLayer(buildModel(store));
  placeTtPop();
}

document.addEventListener("mouseover", (e) => {
  if (ui.dragId) return;
  const block = e.target.closest?.(".tt-block[data-pop]");
  if (block) setTtPop(block.dataset.pop, "hover");
  else if (ui.ttPop && ttPopBy === "hover") setTtPop(null);
  if (ui.picker) {
    const pickerItem = e.target.closest?.(".picker-item[data-class]");
    if (pickerItem) {
      setPreview(pickerItem.dataset.class);
      return;
    }
  }
  const host = e.target.closest?.(".plan-row, .tt-block");
  setHover(host?.dataset.item || null);
});

document.addEventListener("mouseleave", () => {
  setHover(null);
  setTtPop(null);
});
window.addEventListener("blur", () => {
  setHover(null);
  setTtPop(null);
});

document.addEventListener("mouseout", (e) => {
  if (!ui.picker || !ui.previewClassId) return;
  const fromItem = e.target.closest?.(".picker-item[data-class]");
  if (fromItem && !e.relatedTarget?.closest?.(".picker-item[data-class]")) {
    setPreview(null);
  }
});

document.addEventListener("focusin", (e) => {
  const block = e.target.closest?.(".tt-block[data-pop]");
  if (!restoringFocus) {
    if (block && block.matches(":focus-visible")) setTtPop(block.dataset.pop, "focus");
    else if (ui.ttPop && ttPopBy === "focus" && !block) setTtPop(null);
  }
  if (ui.picker) {
    const pickerItem = e.target.closest?.(".picker-item[data-class]");
    if (pickerItem) {
      setPreview(pickerItem.dataset.class);
      return;
    }
  }
  const row = e.target.closest?.(".plan-row");
  if (row) setHover(row.dataset.item);
});

document.addEventListener("focusout", (e) => {
  if (!ui.picker || !ui.previewClassId) return;
  const fromItem = e.target.closest?.(".picker-item[data-class]");
  if (fromItem && !e.relatedTarget?.closest?.(".picker-item[data-class]")) {
    setPreview(null);
  }
});

// --- Keyboard -------------------------------------------------------------------------

function trapTab(e) {
  const box = modalRoot.querySelector(".modal-box");
  if (!box) return;
  const nodes = [...box.querySelectorAll("button, select, input, textarea, [tabindex]")].filter((n) => !n.disabled && n.tabIndex >= 0);
  if (!nodes.length) return;
  const first = nodes[0];
  const last = nodes[nodes.length - 1];
  if (e.shiftKey && document.activeElement === first) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && document.activeElement === last) {
    e.preventDefault();
    first.focus();
  } else if (!box.contains(document.activeElement)) {
    e.preventDefault();
    first.focus();
  }
}

function moveCellFocus(cell, key) {
  const day = Number(cell.dataset.day);
  const period = Number(cell.dataset.period);
  const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[key];
  const nd = day + d[0];
  const np = period + d[1];
  const next = document.querySelector(`.tt-cell[data-day="${nd}"][data-period="${np}"]`);
  if (next) {
    cell.tabIndex = -1;
    next.tabIndex = 0;
    next.focus();
  }
}

document.addEventListener("keydown", (e) => {
  const t = e.target;
  const typing = t.matches?.("input, select, textarea");
  if (e.key === "Escape") {
    if (ui.ttPop) setTtPop(null);
    if (ui.modal) closeModal();
    else if (ui.picker) {
      ui.picker = null;
      ui.previewClassId = null;
      requestRender();
    } else if (ui.selectedItemId && !typing) selectItem(null, { scroll: false });
    return;
  }
  if (e.key === "Tab" && ui.modal) {
    trapTab(e);
    return;
  }
  if (ui.modal || typing) return;
  if (t.matches?.('.side-nav [role="tab"]') && ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) {
    e.preventDefault();
    const order = ["plan", "catalog", "log", "settings"];
    const cur = Math.max(0, order.indexOf(t.dataset.tab));
    const idx =
      e.key === "Home"
        ? 0
        : e.key === "End"
          ? order.length - 1
          : (cur + (e.key === "ArrowDown" || e.key === "ArrowRight" ? 1 : -1) + order.length) % order.length;
    const nextTab = order[idx];
    ui.focusSelector = `#tab-${nextTab}`;
    ACTIONS.tab({ dataset: { tab: nextTab } });
    return;
  }
  if (t.closest?.(".theme-toggle") && (e.key === "ArrowLeft" || e.key === "ArrowRight")) {
    e.preventDefault();
    const next = ui.theme === "dark" ? "light" : "dark";
    ui.focusSelector = `.theme-toggle [data-theme="${next}"]`;
    ACTIONS["set-theme"]({ dataset: { theme: next } });
    return;
  }
  if (t.classList?.contains("tt-cell") && e.key.startsWith("Arrow")) {
    e.preventDefault();
    moveCellFocus(t, e.key);
    return;
  }
  if (t.classList?.contains("plan-toggle") && e.altKey && (e.key === "ArrowUp" || e.key === "ArrowDown")) {
    e.preventDefault();
    moveItem(t.dataset.item, e.key === "ArrowUp" ? -1 : 1);
    return;
  }
  if (!e.altKey && !e.ctrlKey && !e.metaKey && ["1", "2", "3", "4"].includes(e.key) && store.server && !setupStep(store.server)) {
    ACTIONS.tab({ dataset: { tab: ["plan", "catalog", "log", "settings"][Number(e.key) - 1] } });
  }
});

// --- Drag and drop reorder ------------------------------------------------------------------

function clearDropMarks() {
  for (const r of document.querySelectorAll(".plan-row.drop-before, .plan-row.drop-after")) r.classList.remove("drop-before", "drop-after");
}

let selectPlanText = false;
document.addEventListener("pointerdown", (e) => {
  selectPlanText = Boolean(e.target.closest?.(".plan-expand, .plan-reason"));
});

document.addEventListener("dragstart", (e) => {
  const row = e.target.closest?.(".plan-row");
  if (!row) return;
  if (selectPlanText || ui.dragId) {
    e.preventDefault();
    return;
  }
  ui.dragId = row.dataset.item;
  e.dataTransfer.effectAllowed = "move";
  e.dataTransfer.setData("text/plain", ui.dragId);
  row.classList.add("dragging");
  suspendRender();
});

document.addEventListener("dragover", (e) => {
  if (!ui.dragId) return;
  const row = e.target.closest?.(".plan-row");
  if (!row) return;
  e.preventDefault();
  const r = row.getBoundingClientRect();
  const after = e.clientY > r.top + r.height / 2;
  clearDropMarks();
  if (row.dataset.item !== ui.dragId) row.classList.add(after ? "drop-after" : "drop-before");
});

document.addEventListener("drop", (e) => {
  if (!ui.dragId) return;
  const row = e.target.closest?.(".plan-row");
  e.preventDefault();
  if (!row || row.dataset.item === ui.dragId) return;
  const after = row.classList.contains("drop-after");
  const ids = store.server.plan.map((i) => i.id).filter((id) => id !== ui.dragId);
  const at = ids.indexOf(row.dataset.item) + (after ? 1 : 0);
  ids.splice(at, 0, ui.dragId);
  reorderItems(ids);
});

document.addEventListener("dragend", () => {
  if (!ui.dragId) return;
  ui.dragId = null;
  clearDropMarks();
  for (const r of document.querySelectorAll(".plan-row.dragging")) r.classList.remove("dragging");
  resumeRender();
});

// --- Boot ---------------------------------------------------------------------------------

window.addEventListener("pointerdown", unlockAudio, { passive: true });
window.addEventListener("keydown", unlockAudio);
render();
start();
