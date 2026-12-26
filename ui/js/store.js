/**
 * Single in-memory store. Server truth lives in `server`, `classes`, `attempts` and is only replaced
 * from API responses or events. `ui` holds view state that is never persisted, except the theme.
 */

export const THEME_KEY = "neu-ui-theme";
export const TABS = ["plan", "catalog", "log", "settings"];
export const DARK_QUERY = "(prefers-color-scheme: dark)";
export const ROW_LIMIT = 80;

export function tabFromHash(hash) {
  const tab = String(hash ?? "").replace(/^#/, "");
  return TABS.includes(tab) ? tab : null;
}

export function themeFor(stored, prefersDark) {
  if (stored === "dark" || stored === "light") return stored;
  return prefersDark ? "dark" : "light";
}

export const store = {
  api: null,
  server: null,
  bootError: null,
  classes: [],
  catalogTypes: [],
  attempts: [],
  semesters: null,
  conn: "connected",
  clockOffset: 0,
  ui: {
    tab: tabFromHash(globalThis.location?.hash) || "plan",
    theme: themeFor(localStorage.getItem(THEME_KEY), !!globalThis.matchMedia?.(DARK_QUERY).matches),
    selectedItemId: null,
    hoverItemId: null,
    showAllBackups: false,
    week: "all",
    picker: null,
    previewClassId: null,
    modal: null,
    toasts: [],
    catalog: { type: "all", query: "", day: "all", onlySeats: false, noConflict: false, limit: ROW_LIMIT },
    log: { outcome: "all", action: "all" },
    login: { step: "credentials", error: null, busy: false, username: "", program: null, year: null, term: null },
    notifyResults: null,
    busy: new Set(),
    armedDelete: null,
    dragId: null,
    focusSelector: null,
    alertsExpanded: false,
    legendOpen: false,
    ttPop: null,
    secrets: {},
  },
};

let classIndex = { list: null, byId: new Map() };

export function classesById() {
  if (classIndex.list !== store.classes) classIndex = { list: store.classes, byId: new Map(store.classes.map((c) => [c.class_id, c])) };
  return classIndex.byId;
}

let renderFn = null;
let scheduled = false;
let suspended = 0;
let pending = false;

export function setRenderer(fn) {
  renderFn = fn;
}

export function requestRender() {
  if (scheduled) return;
  scheduled = true;
  requestAnimationFrame(() => {
    scheduled = false;
    if (suspended) {
      pending = true;
      return;
    }
    renderFn?.();
  });
}

/** Hold renders while a drag is in progress so the dragged row is not replaced under the pointer. */
export function suspendRender() {
  suspended += 1;
}

export function resumeRender() {
  suspended = Math.max(0, suspended - 1);
  if (!suspended && pending) {
    pending = false;
    requestRender();
  }
}

export function serverNow() {
  return Date.now() / 1000 + store.clockOffset;
}

let toastSeq = 0;
export function toast(tone, text, ms = 4500, action = null) {
  const id = ++toastSeq;
  store.ui.toasts = [...store.ui.toasts.slice(-1), { id, tone, text, action }];
  requestRender();
  setTimeout(() => {
    store.ui.toasts = store.ui.toasts.filter((t) => t.id !== id);
    requestRender();
  }, ms);
}
