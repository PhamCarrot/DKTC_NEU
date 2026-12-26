import { classesById, requestRender, store, toast } from "./store.js";
import { shortCid } from "./model.js";
import { actionLabel } from "./schedule.js";
import { announce } from "./notifications.js";

export function createSync(api) {
  const ui = store.ui;
  let resyncing = null;
  let resyncAgain = false;
  // Real backend only: events that arrive while a snapshot is in flight are held and replayed after it lands
  // when they are newer than the snapshot (state.last_event_id), so a slow GET /api/state cannot erase them.
  let heldEvents = null;

  function eventSeq(id) {
    const match = /^([^:]+):([0-9]+)$/.exec(String(id ?? ""));
    if (!match) return null;
    const seq = Number(match[2]);
    return Number.isSafeInteger(seq) ? { epoch: match[1], seq } : null;
  }

  function replay(events, cursor, retry = true) {
    const gap = events.findLastIndex((ev) => ev.type === "stream_gap");
    const boundary = eventSeq(events[gap]?.id);
    if (retry && boundary && (!cursor || boundary.epoch !== cursor.epoch || boundary.seq > cursor.seq)) {
      heldEvents = events.slice(gap);
      resyncAgain = true;
      return;
    }
    for (const ev of events) {
      if (ev.type === "stream_gap") continue;
      const next = eventSeq(ev.id);
      if (!cursor || !ev.id || (next?.epoch === cursor.epoch && next.seq > cursor.seq)) onEvent(ev);
    }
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
      heldEvents ??= [];
      try {
        const state = await api.getState();
        const auth = state.session?.authenticated;
        const sameContext = store.server?.semester?.semester_key === state.semester?.semester_key
          && store.server?.session?.active_study_program_id === state.session?.active_study_program_id;
        const [semesterResult, classesResult, attemptsResult] = await Promise.allSettled([
          api.getSemesters(), auth ? api.getClasses() : null, auth ? api.getAttempts() : null,
        ]);
        store.bootError = null;
        store.server = state;
        if (auth && classesResult.status === "rejected") {
          toast("warn", `Không tải được danh mục: ${classesResult.reason?.message || "Lỗi đọc dữ liệu"}`);
        }
        if (semesterResult.status === "fulfilled") store.semesters = semesterResult.value;
        if (!auth || !sameContext || classesResult.status === "fulfilled") {
          store.classes = classesResult.value?.classes ?? [];
          store.catalogTypes = classesResult.value?.catalog_types ?? state.catalog_types ?? [];
        }
        if (!auth || !sameContext || attemptsResult.status === "fulfilled") {
          store.attempts = attemptsResult.value?.attempts ?? state.recent_attempts ?? [];
        }
        store.clockOffset = state.server_time - Date.now() / 1000;
        pruneUi();
        const held = heldEvents || [];
        heldEvents = null;
        replay(held, eventSeq(state.last_event_id));
      } catch (err) {
        const held = heldEvents || [];
        heldEvents = null;
        if (store.server) {
          replay(held, eventSeq(store.server.last_event_id), false);
          toast("danger", `Không tải được trạng thái: ${err.message}`);
        } else {
          store.bootError = err.message;
        }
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

  let catalogRequest = 0;

  function refreshClasses() {
    const request = ++catalogRequest;
    const snapshot = store.server;
    api.getClasses().then((result) => {
      if (request !== catalogRequest || snapshot !== store.server) return;
      const current = classesById();
      for (const row of result.classes) {
        const live = current.get(row.class_id);
        if (live?.updated_at > row.updated_at) {
          const { empty, current: count, max, updated_at } = live;
          Object.assign(row, { empty, current: count, max, updated_at });
        }
      }
      store.classes = result.classes;
      store.catalogTypes = result.catalog_types;
      pruneUi();
      requestRender();
    }).catch((err) => {
      if (request === catalogRequest && snapshot === store.server) toast("danger", err.message);
    });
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
    if (a.manually_resolved) return;
    const what = `${actionLabel(a.action)} ${shortCid(a.class_id)}`;
    const status = { verified: "Đã xác nhận", rejected: "Portal từ chối", unconfirmed: "Chưa xác nhận" }[a.outcome];
    if (status) announce(`${what}: ${status}`);
    if (a.trigger === "manual" || a.outcome == null) return;
    if (a.outcome === "verified") toast("ok", `${what}: đã xác nhận, danh sách lớp đã đăng ký có lớp này.`);
    else if (a.outcome === "rejected") toast("danger", `${what}: portal từ chối. ${a.reason || ""}`);
    else if (a.outcome === "unconfirmed") toast("warn", `${what}: chưa rõ kết quả, đang đối soát. Đừng đăng ký lại.`);
  }

  function onSeat(d) {
    let changed = false;
    let opened = false;
    const modal = ui.modal;
    const rows = new Set([classesById().get(d.class_id), modal?.cls, modal?.from, ...(modal?.extraClasses ?? [])]);
    for (const c of rows) {
      if (!c || c.class_id !== d.class_id || (c.updated_at && d.updated_at < c.updated_at)) continue;
      changed ||= c.empty !== d.empty || c.current !== d.current || c.max !== d.max;
      opened ||= c.empty === 0 && d.empty > 0;
      Object.assign(c, { empty: d.empty, current: d.current, max: d.max, updated_at: d.updated_at, age_seconds: 0, stale: false });
    }
    if (opened && store.server?.plan?.some((item) => item.options.some((o) => o.class_id === d.class_id))) {
      announce(`Có ghế: ${d.class_id}`, `Còn ${d.empty} chỗ.`);
    }
    if (changed) requestRender();
  }

  let alertRevision = 0;

  function onAlert(d) {
    const rev = ++alertRevision;
    const snapshot = store.server;
    const list = snapshot.alerts || [];
    if (d.op === "upsert" && d.alert) store.server.alerts = [d.alert, ...list.filter((a) => a.id !== d.alert.id)];
    else if (d.op === "delete") store.server.alerts = list.filter((a) => a.id !== d.id);
    else api.getAlerts().then((r) => {
      if (snapshot !== store.server || rev !== alertRevision) return;
      snapshot.alerts = r.alerts;
      requestRender();
    }).catch((err) => {
      if (snapshot === store.server && rev === alertRevision) toast("danger", err.message);
    });
  }

  function onEvent(ev) {
    if (ev.type === "_conn") {
      store.conn = ev.data.status;
      if (store.conn === "connected") resync();
      requestRender();
      return;
    }
    if (ev.type === "resync") {
      resync();
      return;
    }
    if (ev.type === "stream_gap") {
      toast("warn", "Kết nối bị gián đoạn và mất một đoạn sự kiện. Đang tải lại toàn bộ trạng thái.");
      if (heldEvents && ev.id) heldEvents.push(ev);
      else resync();
      return;
    }
    if (heldEvents && ev.id) {
      heldEvents.push(ev);
      return;
    }
    if (!store.server) return;
    const s = store.server;
    const incoming = eventSeq(ev.id);
    const current = eventSeq(s.last_event_id);
    if (incoming && current) {
      if (incoming.epoch !== current.epoch) {
        resync();
        if (heldEvents) heldEvents.push(ev);
        return;
      }
      if (incoming.seq <= current.seq) return;
    }
    if (ev.id) s.last_event_id = ev.id;
    switch (ev.type) {
      case "seat":
        onSeat(ev.data);
        return;
      case "seat_batch":
        for (const row of ev.data.classes) onSeat({ ...row, updated_at: ev.data.updated_at });
        return;
      case "attempt":
        if (store.attempts.find((a) => a.attempt_id === ev.data.attempt_id)?.outcome !== ev.data.outcome) {
          announceAttempt(ev.data);
        }
        upsertAttempt(ev.data);
        break;
      case "plan":
        if (ev.data.items) s.plan = ev.data.items;
        else if (ev.data.item) s.plan = s.plan.map((i) => (i.id === ev.data.item.id ? ev.data.item : i));
        pruneUi();
        break;
      case "session":
        s.session = ev.data;
        resync();
        break;
      case "catalog":
        s.catalog_types = ev.data.catalog_types;
        refreshClasses();
        break;
      case "gate":
        if (ev.data.status === "open" && s.gate?.status !== "open") announce("Cổng đăng ký mở");
        s.gate = ev.data;
        break;
      case "health":
        s.health = ev.data;
        break;
      case "settings":
        s.settings = ev.data;
        break;
      case "credits":
        s.credits = ev.data;
        break;
      case "registered":
        s.registered = ev.data.registered;
        s.registered_sync = ev.data.registered_sync;
        break;
      case "alert":
        if (ev.data.op === "upsert" && ["lost_seat", "auth_locked", "circuit_open"].includes(ev.data.alert?.kind)
            && !s.alerts?.some((alert) => alert.id === ev.data.alert.id)) announce(ev.data.alert.title, ev.data.alert.message);
        onAlert(ev.data);
        break;
      default:
        return;
    }
    requestRender();
  }

  let logRequest = 0;

  function refreshLog() {
    const revision = ++logRequest;
    const snapshot = store.server;
    if (ui.tab === "log") {
      const before = store.attempts;
      api.getAttempts().then((r) => {
        if (revision !== logRequest || snapshot !== store.server) return;
        const incoming = new Map(r.attempts.map((a) => [a.attempt_id, a]));
        for (const attempt of store.attempts) {
          if (!before.includes(attempt)) incoming.set(attempt.attempt_id, attempt);
        }
        store.attempts = [...incoming.values()];
        requestRender();
      }).catch((err) => {
        if (revision === logRequest && snapshot === store.server) toast("danger", err.message);
      });
    }
  }

  function start() {
    api.subscribe(onEvent);
    setTimeout(() => {
      if (!store.server && !store.bootError && !resyncing) resync();
    }, 1000);
  }

  return { start, resync, refreshLog };
}
