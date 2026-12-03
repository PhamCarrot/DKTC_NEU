/**
 * Transport adapter. The UI talks only to this object; each method maps to one endpoint of
 * docs/API.md. Events arrive through subscribe() with the SSE event
 * names of the contract, plus two adapter-level events:
 *   "_conn"  {status: "connected" | "reconnecting"}  (EventSource open/error)
 *   "resync" (server asked for a fresh snapshot; the HTTP adapter emits this for `stream_gap`)
 */

export class ApiError extends Error {
  constructor(status, code, message, details = null) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export function readMutationToken() {
  return document.querySelector('meta[name="neu-mutation-token"]')?.content || "";
}

/** Server-sent events that the UI consumes. See docs/API.md. */
const SSE_EVENTS = ["seat", "seat_batch", "attempt", "plan", "gate", "health", "credits", "registered", "alert", "catalog", "session", "stream_gap"];

/**
 * HTTP and EventSource adapter for Flask (docs/API.md).
 * Mutating requests carry X-NEU-Token. Errors become ApiError
 * with the server's {error, code, details}.
 */
export class HttpApi {
  constructor(token) {
    this.token = token;
    this._listeners = new Set();
    this._es = null;
    this._conn = "reconnecting";
    this._refreshing = null;
  }

  _refreshToken() {
    if (!this._refreshing) {
      this._refreshing = (async () => {
        try {
          const res = await fetch("/", { cache: "no-store", credentials: "same-origin" });
          const found = (await res.text()).match(/<meta[^>]*name="neu-mutation-token"[^>]*content="([^"]*)"/);
          const fresh = found?.[1] || "";
          if (res.ok && fresh && !fresh.startsWith("%%") && fresh !== this.token) {
            this.token = fresh;
            return true;
          }
        } catch {
          return false;
        }
        return false;
      })().finally(() => {
        this._refreshing = null;
      });
    }
    return this._refreshing;
  }

  async _req(method, path, body, retried = false) {
    const headers = { Accept: "application/json" };
    const opts = { method, headers, cache: "no-store", credentials: "same-origin" };
    const usedToken = this.token;
    if (method !== "GET") headers["X-NEU-Token"] = usedToken;
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    let res;
    try {
      res = await fetch(path, opts);
    } catch {
      throw new ApiError(0, "network", "Không kết nối được bot. Kiểm tra cửa sổ DKTC_NEU còn chạy không.");
    }
    const text = await res.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = null;
      }
    }
    if (!res.ok) {
      const stale = !retried && method !== "GET" && res.status === 403 && data?.code === "invalid_token";
      if (stale && (this.token !== usedToken || (await this._refreshToken()))) return this._req(method, path, body, true);
      throw new ApiError(res.status, data?.code || `http_${res.status}`, data?.error || `Server trả HTTP ${res.status}.`, data?.details || null);
    }
    return data ?? { ok: true };
  }

  _dispatch(ev) {
    for (const fn of this._listeners) fn(ev);
  }

  _setConn(status) {
    if (this._conn === status) return;
    this._conn = status;
    this._dispatch({ id: null, type: "_conn", data: { status } });
  }

  _open() {
    const es = new EventSource("/api/events");
    this._es = es;
    es.onopen = () => this._setConn("connected");
    // The browser reconnects by itself and sends Last-Event-ID; the server answers stream_gap when it cannot replay.
    es.onerror = () => this._setConn("reconnecting");
    for (const name of SSE_EVENTS) {
      es.addEventListener(name, (e) => {
        let data = null;
        try {
          data = e.data ? JSON.parse(e.data) : null;
        } catch {
          return;
        }
        this._setConn("connected");
        this._dispatch({ id: e.lastEventId || null, type: name, data });
      });
    }
  }

  subscribe(fn) {
    this._listeners.add(fn);
    if (!this._es) this._open();
    fn({ id: null, type: "_conn", data: { status: this._conn } });
    return () => this._listeners.delete(fn);
  }

  // --- Session ---------------------------------------------------------------
  getSession() { return this._req("GET", "/api/session"); }
  login(body) { return this._req("POST", "/api/session", body); }
  logout() { return this._req("DELETE", "/api/session"); }
  unlockAuth() { return this._req("POST", "/api/session/unlock"); }
  setProgram(studyProgramId) { return this._req("PUT", "/api/session/program", { study_program_id: studyProgramId }); }

  // --- Semester --------------------------------------------------------------
  getSemesters() { return this._req("GET", "/api/semesters"); }
  setSemester({ year_study, term_id }) { return this._req("PUT", "/api/semester", { year_study, term_id }); }

  // --- Snapshot & catalog ----------------------------------------------------
  getState() { return this._req("GET", "/api/state"); }
  getClasses() { return this._req("GET", "/api/classes"); }
  getCourseClasses(courseId) {
    return this._req("GET", `/api/classes?course_id=${encodeURIComponent(courseId)}&include_hidden=1`);
  }
  refreshClasses() { return this._req("POST", "/api/classes/refresh"); }

  // --- Plan ------------------------------------------------------------------
  addPlanItem(body) { return this._req("POST", "/api/plan/items", body); }
  patchPlanItem(itemId, patch) { return this._req("PATCH", `/api/plan/items/${encodeURIComponent(itemId)}`, patch); }
  deletePlanItem(itemId) { return this._req("DELETE", `/api/plan/items/${encodeURIComponent(itemId)}`); }
  resumePlanItem(itemId) { return this._req("POST", `/api/plan/items/${encodeURIComponent(itemId)}/resume`); }
  resolveUnconfirmed(itemId, resolution = "paused") {
    return this._req("POST", `/api/plan/items/${encodeURIComponent(itemId)}/resolve-unconfirmed`, { resolution });
  }
  resolveUnconfirmedAttempt(attemptId, resolution) {
    return this._req("POST", `/api/attempts/${encodeURIComponent(attemptId)}/resolve-unconfirmed`, { resolution });
  }
  reorderPlan(itemIds) { return this._req("POST", "/api/plan/order", { item_ids: itemIds }); }

  // --- Sync, gate, bot, alerts -----------------------------------------------
  syncRegistered() { return this._req("POST", "/api/registered/sync"); }
  botRetry() { return this._req("POST", "/api/bot/retry"); }
  gateAcknowledge() { return this._req("POST", "/api/gate/acknowledge"); }
  getAlerts() { return this._req("GET", "/api/alerts"); }
  dismissAlert(id) { return this._req("DELETE", `/api/alerts/${encodeURIComponent(id)}`); }

  // --- Manual actions --------------------------------------------------------
  precheck(body) { return this._req("POST", "/api/actions/precheck", body); }
  register(body) { return this._req("POST", "/api/actions/register", body); }
  drop(body) { return this._req("POST", "/api/actions/drop", body); }
  swap(body) { return this._req("POST", "/api/actions/swap", body); }

  // --- Log, settings, notify -------------------------------------------------
  getAttempts() { return this._req("GET", "/api/attempts"); }
  async patchSettings(patch) {
    const res = await this._req("PATCH", "/api/settings", patch);
    this._dispatch({ id: null, type: "settings", data: res.settings });
    return res;
  }
  setCreditSchedule(body) { return this._req("PUT", "/api/credit-schedule", body); }
  clearCreditSchedule() { return this._req("DELETE", "/api/credit-schedule"); }
  testNotify() { return this._req("POST", "/api/notify/test"); }
}

export function createApi() {
  return new HttpApi(readMutationToken());
}
