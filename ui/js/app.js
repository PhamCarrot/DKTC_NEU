/**
 * Controller: owns the render loop, the event stream and every user action.
 * Rendering is region-based: each region gets an HTML string and is only patched when that string
 * changes, so live seat ticks do not rebuild the plan list under the pointer or close an open <select>.
 */

import { createApi } from "./api.js";
import { requestRender, resumeRender, setRenderer, store, suspendRender, toast } from "./store.js";
import { ageText, buildModel, creditScheduleMeta, shortCid } from "./model.js";
import { createActions } from "./actions.js";
import { actionLabel } from "./schedule.js";
import { renderAlerts, renderLoginTopbar, renderSidebar } from "./render-header.js";
import { renderTimetable } from "./render-timetable.js";
import { renderPlan } from "./render-plan.js";
import { renderCatalog, renderLog, renderSettings } from "./render-tabs.js";
import { renderLogin, setupStep } from "./render-login.js";
import { renderDrawer, renderModal, renderToasts } from "./render-overlays.js";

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

const KEY_ATTRS = ["act", "item", "class", "tab", "idx", "mode", "theme", "scenario", "day", "period", "state", "outcome", "type"];

function focusKey(el) {
  if (!el || el === document.body) return null;
  if (el.id) return { id: el.id };
  if (el.dataset?.act) return Object.fromEntries(KEY_ATTRS.map((k) => [k, el.dataset[k] ?? ""]));
  return null;
}

function findByKey(root, key) {
  if (key.id) return document.getElementById(key.id);
  for (const el of root.querySelectorAll(`[data-act="${CSS.escape(key.act)}"]`)) {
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
  el.innerHTML = html;
  lastHtml.set(el, { gen: generation, html });
  for (const [k, top, left] of scrolls) {
    const e = el.querySelector(`[data-scroll-key="${k}"]`);
    if (e) {
      e.scrollTop = top;
      e.scrollLeft = left;
    }
  }
  if (key) {
    const e = findByKey(el, key);
    if (e) {
      e.focus({ preventScroll: true });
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
    appEl.innerHTML = `<main class="workspace"><p class="boot">Đang tải trạng thái…</p></main>`;
  }
}

const PLAN_SKELETON = `<div class="planner-split"><section id="r-tt" class="timetable-pane" aria-label="Lịch tuần"></section><section id="r-plan" class="plan-pane" aria-label="Lịch chính"></section></div>`;

function render() {
  document.documentElement.dataset.theme = ui.theme;
  if (!store.server) {
    ensureSkeleton("boot");
    return;
  }
  const m = buildModel(store);
  const step = setupStep(store.server);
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
    patch($("r-alerts"), renderAlerts(m));
    if (ui.tab === "plan") {
      patch($("r-main"), PLAN_SKELETON);
      patch($("r-tt"), renderTimetable(m));
      patch($("r-plan"), renderPlan(m));
    } else {
      patch($("r-main"), ui.tab === "catalog" ? renderCatalog(m) : ui.tab === "log" ? renderLog(m) : renderSettings(m));
    }
  }
  patch(drawerRoot, step || ui.tab !== "plan" ? "" : renderDrawer(m));
  patch(modalRoot, step ? "" : renderModal(m));
  patch(toastRoot, renderToasts(ui));
  afterRender();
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
  const tsByCid = new Map(store.classes.map((c) => [c.class_id, c.updated_at]));
  let latest = 0;
  for (const it of store.server?.plan || []) {
    for (const o of it.options) {
      const c = store.classes.find((x) => x.class_id === o.class_id);
      if (c?.updated_at && c.empty != null) latest = Math.max(latest, c.updated_at);
    }
  }
  for (const el of root.querySelectorAll(".age")) {
    const ts = "cid" in el.dataset ? tsByCid.get(el.dataset.cid) : "latest" in el.dataset ? latest || null : parseFloat(el.dataset.ageTs);
    const sa = parseFloat(el.dataset.staleAfter);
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

// --- Server state ---------------------------------------------------------------------

let resyncing = null;
let resyncAgain = false;
// Real backend only: events that arrive while a snapshot is in flight are held and replayed after it lands
// when they are newer than the snapshot (state.last_event_id), so a slow GET /api/state cannot erase them.
let heldEvents = null;

function eventSeq(id) {
  const n = Number(String(id || "").split(":")[1]);
  return Number.isFinite(n) ? n : null;
}

function pruneUi() {
  const plan = store.server?.plan || [];
  const has = (id) => plan.some((i) => i.id === id);
  if (ui.selectedItemId && !has(ui.selectedItemId)) ui.selectedItemId = null;
  if (ui.hoverItemId && !has(ui.hoverItemId)) ui.hoverItemId = null;
  if (ui.picker?.forItemId && !has(ui.picker.forItemId)) ui.picker.forItemId = null;
  if (!ui.picker || (ui.previewClassId && !store.classes.some((c) => c.class_id === ui.previewClassId))) {
    ui.previewClassId = null;
  }
}

async function resync() {
  if (resyncing) {
    resyncAgain = true;
    return resyncing;
  }
  resyncing = (async () => {
    heldEvents = [];
    try {
      const state = await api.getState();
      const semesters = await api.getSemesters();
      let classes = [];
      let types = [];
      let attempts = [];
      if (state.session?.authenticated) {
        const c = await api.getClasses();
        classes = c.classes;
        types = c.catalog_types;
        attempts = (await api.getAttempts()).attempts;
      }
      store.server = state;
      store.semesters = semesters;
      store.classes = classes;
      store.catalogTypes = types;
      store.attempts = attempts;
      store.clockOffset = state.server_time - Date.now() / 1000;
      pruneUi();
      const held = heldEvents || [];
      heldEvents = null;
      const base = eventSeq(state.last_event_id);
      for (const ev of held) if (base == null || (eventSeq(ev.id) ?? 0) > base) onEvent(ev);
    } catch (err) {
      heldEvents = null;
      toast("danger", `Không tải được trạng thái: ${err.message}`);
    }
    requestRender();
  })().finally(() => {
    resyncing = null;
    if (resyncAgain) {
      resyncAgain = false;
      resync();
    }
  });
  return resyncing;
}

function upsertAttempt(a) {
  const merge = (list, cap) => {
    const i = list.findIndex((x) => x.attempt_id === a.attempt_id);
    if (i >= 0) list[i] = a;
    else list.unshift(a);
    return cap ? list.slice(0, cap) : list;
  };
  store.attempts = merge([...store.attempts]);
  store.server.recent_attempts = merge([...(store.server.recent_attempts || [])], 20);
}

function announceAttempt(a) {
  if (a.trigger === "manual" || a.outcome == null) return;
  const what = `${actionLabel(a.action)} ${shortCid(a.class_id)}`;
  if (a.outcome === "verified") toast("ok", `${what}: verified, readback thấy lớp.`);
  else if (a.outcome === "rejected") toast("danger", `${what}: portal từ chối. ${a.reason || ""}`);
  else if (a.outcome === "unconfirmed") toast("warn", `${what}: chưa rõ kết quả, đang đối soát. Đừng đăng ký lại.`);
}

function onSeat(d) {
  const c = store.classes.find((x) => x.class_id === d.class_id);
  if (!c) return;
  const changed = c.empty !== d.empty || c.current !== d.current || c.max !== d.max;
  Object.assign(c, { empty: d.empty, current: d.current, max: d.max, updated_at: d.updated_at, age_seconds: 0, stale: false });
  // Timestamps alone never re-render: the age ticker reads them from the store.
  if (changed) requestRender();
}

function onAlert(d) {
  const list = store.server.alerts || [];
  if (d.op === "upsert" && d.alert) store.server.alerts = [d.alert, ...list.filter((a) => a.id !== d.alert.id)];
  else if (d.op === "delete") store.server.alerts = list.filter((a) => a.id !== d.id);
  else api.getAlerts().then((r) => { store.server.alerts = r.alerts; requestRender(); });
}

function onEvent(ev) {
  if (ev.type === "_conn") {
    store.conn = ev.data.status;
    requestRender();
    return;
  }
  if (ev.type === "resync") {
    resync();
    return;
  }
  if (ev.type === "stream_gap") {
    toast("warn", "Đã nối lại với bot nhưng mất một đoạn sự kiện. Đã tải lại toàn bộ trạng thái.");
    resync();
    return;
  }
  if (heldEvents && ev.id) {
    heldEvents.push(ev);
    return;
  }
  if (!store.server) return;
  const s = store.server;
  switch (ev.type) {
    case "seat":
      onSeat(ev.data);
      return;
    case "seat_batch":
      for (const row of ev.data.classes) onSeat({ ...row, updated_at: ev.data.updated_at });
      return;
    case "attempt":
      upsertAttempt(ev.data);
      announceAttempt(ev.data);
      break;
    case "plan":
      if (ev.data.items) s.plan = ev.data.items;
      else if (ev.data.item) s.plan = s.plan.map((i) => (i.id === ev.data.item.id ? ev.data.item : i));
      pruneUi();
      break;
    case "gate":
      s.gate = ev.data;
      break;
    case "health":
      s.health = ev.data;
      break;
    case "credits":
      s.credits = ev.data;
      break;
    case "registered":
      s.registered = ev.data.registered;
      s.registered_sync = ev.data.registered_sync;
      break;
    case "alert":
      onAlert(ev.data);
      break;
    default:
      return;
  }
  requestRender();
}

const { ACTIONS, closeModal, moveItem, reorderItems, selectItem } = createActions({ api, resync, invalidate });

// --- Hover / focus link between plan rows and grid ---------------------------------------

function setHover(id) {
  if (id === ui.hoverItemId) return;
  ui.hoverItemId = id;
  requestRender();
}

function setPreview(classId) {
  const cls = classId
    ? store.classes.find((c) => c.class_id === classId) || store.server?.registered?.find((c) => c.class_id === classId)
    : null;
  const next = cls?.parse_ok ? cls.class_id : null;
  if (next === ui.previewClassId) return;
  ui.previewClassId = next;
  if (!store.server || setupStep(store.server) || ui.tab !== "plan") return;
  const tt = $("r-tt");
  if (!tt) return;
  patch(tt, renderTimetable(buildModel(store)));
  tickAges(tt);
}

document.addEventListener("mouseover", (e) => {
  if (ui.dragId) return;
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

document.addEventListener("mouseout", (e) => {
  if (!ui.picker || !ui.previewClassId) return;
  const fromItem = e.target.closest?.(".picker-item[data-class]");
  if (fromItem && !e.relatedTarget?.closest?.(".picker-item[data-class]")) {
    setPreview(null);
  }
});

document.addEventListener("focusin", (e) => {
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
  if (t.classList?.contains("plan-row")) {
    if (e.altKey && (e.key === "ArrowUp" || e.key === "ArrowDown")) {
      e.preventDefault();
      moveItem(t.dataset.item, e.key === "ArrowUp" ? -1 : 1);
      return;
    }
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      ACTIONS["select-item"](t);
      return;
    }
  }
  if (!e.altKey && !e.ctrlKey && !e.metaKey && ["1", "2", "3", "4"].includes(e.key) && store.server && !setupStep(store.server)) {
    ACTIONS.tab({ dataset: { tab: ["plan", "catalog", "log", "settings"][Number(e.key) - 1] } });
  }
});

// --- Drag and drop reorder ------------------------------------------------------------------

function clearDropMarks() {
  for (const r of document.querySelectorAll(".plan-row.drop-before, .plan-row.drop-after")) r.classList.remove("drop-before", "drop-after");
}

document.addEventListener("dragstart", (e) => {
  const row = e.target.closest?.(".plan-row");
  if (!row) return;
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

api.subscribe(onEvent);
render();
resync();
