/**
 * User actions: clicks, form changes, text input and submits. Every handler goes through the API
 * adapter and lets the event stream or a resync update the store; nothing here writes server state
 * directly.
 */

import {
  THEME_KEY,
  requestRender,
  store,
  toast,
} from "./store.js";
import { buildModel, shortCid, validateCreditSchedule } from "./model.js";

export function createActions({ api, resync, invalidate }) {
  const ui = store.ui;
  const $ = (id) => document.getElementById(id);

  // --- Action helpers -------------------------------------------------------------------

  async function run(fn, busyKey) {
    if (busyKey) {
      if (ui.busy.has(busyKey)) return undefined;
      ui.busy.add(busyKey);
      requestRender();
    }
    try {
      return await fn();
    } catch (err) {
      toast("danger", err.message || String(err));
      invalidate();
      return undefined;
    } finally {
      if (busyKey) {
        ui.busy.delete(busyKey);
        requestRender();
      }
    }
  }

  const model = () => buildModel(store);
  const itemById = (id) => (store.server?.plan || []).find((i) => i.id === id) || null;
  const classById = (cid) => model().classById.get(cid) || null;

  function firstSlot(item) {
    const cls = item && classById(item.options[0]?.class_id);
    const slot = cls?.parse_ok ? cls.slots?.[0] : null;
    return slot ? { day: slot.day, period: Math.min(...slot.periods) } : null;
  }

  function openPicker(p) {
    ui.picker = { query: "", onlySeats: false, hideConflicts: false, forItemId: null, ...p, _focused: false };
    ui.previewClassId = null;
    ui.tab = "plan";
    requestRender();
  }

  function selectItem(id, { scroll = true } = {}) {
    ui.tab = "plan";
    ui.selectedItemId = id;
    ui.armedDelete = null;
    if (scroll) ui.scrollToItem = id;
    requestRender();
  }

  function reorderItems(ids) {
    return run(() => api.reorderPlan(ids));
  }

  function moveItem(id, delta) {
    const ids = store.server.plan.map((i) => i.id);
    const i = ids.indexOf(id);
    const j = i + delta;
    if (i < 0 || j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    reorderItems(ids);
  }

  function setOptions(item, classIds, message) {
    const byId = new Map(item.options.map((o) => [o.class_id, o]));
    const ref = (cid) => ({ class_id: cid, regist_type: byId.get(cid)?.regist_type || classById(cid)?.regist_type });
    const [primary, ...backups] = classIds;
    return run(async () => {
      await api.patchPlanItem(item.id, { primary: ref(primary), backups: backups.map(ref) });
      if (message) toast("ok", message);
    });
  }

  function addBackup(itemId, classId) {
    const item = itemById(itemId);
    if (!item) return;
    setOptions(item, [...item.options.map((o) => o.class_id), classId], `Đã thêm ${shortCid(classId)} làm DP${item.options.length} cho mục #${item.position + 1}. Chưa gửi gì tới portal.`);
  }

  async function openRegister(classId, itemId) {
    const cls = classById(classId);
    if (!cls) return;
    const md = { kind: "register", classId, itemId: itemId || null, phase: "checking" };
    ui.modal = md;
    requestRender();
    try {
      md.pre = await api.precheck({ class_id: classId, regist_type: cls.regist_type });
      md.phase = "ready";
    } catch (err) {
      md.phase = "error";
      md.error = err.message;
    }
    requestRender();
  }

  async function sendRegister() {
    const md = ui.modal;
    if (!md || md.kind !== "register" || md.phase === "sending") return;
    const cls = classById(md.classId);
    md.phase = "sending";
    requestRender();
    try {
      // D2: the server reuses the precheck this dialog just showed; sending after warnings is an explicit acknowledgement.
      const res = await api.register({
        class_id: md.classId,
        regist_type: cls?.regist_type,
        item_id: md.itemId,
        precheck_id: md.pre?.precheck_id || null,
        acknowledge_warnings: md.pre?.ok === false,
      });
      md.attempt = res.attempt;
      md.phase = "done";
    } catch (err) {
      md.phase = "error";
      md.error = err.message;
    }
    requestRender();
  }

  function openDrop(classId, itemId) {
    const m = model();
    if (m.write.drop.locked) {
      ui.modal = { kind: "locks" };
    } else {
      ui.modal = { kind: "drop", classId, itemId: itemId || null, phase: "confirm" };
    }
    requestRender();
  }

  async function sendDrop() {
    const md = ui.modal;
    if (!md || md.kind !== "drop" || md.phase === "sending") return;
    md.phase = "sending";
    md.error = null;
    requestRender();
    try {
      const res = await api.drop({ class_id: md.classId, regist_type: classById(md.classId)?.regist_type });
      md.attempt = res.attempt;
      md.phase = "done";
    } catch (err) {
      if (err.code === "capability_locked") ui.modal = { kind: "locks" };
      else {
        md.phase = "confirm";
        md.error = err.message;
      }
    }
    requestRender();
  }

  function openSwap(classId, itemId) {
    const m = model();
    if (m.write.drop.locked && m.write.transfer.locked) {
      ui.modal = { kind: "locks" };
      requestRender();
      return;
    }
    const item = itemId ? itemById(itemId) : m.itemOf(classId)?.item;
    const primary = item?.options[0]?.class_id;
    const toId = item && primary && primary !== classId && !m.regSet.has(primary) ? primary : null;
    ui.modal = { kind: "swap", fromId: classId, itemId: item?.id || null, toId, ack: false, phase: "choose" };
    requestRender();
  }

  async function sendSwap() {
    const md = ui.modal;
    if (!md || md.kind !== "swap" || md.phase === "sending" || !md.toId) return;
    const from = classById(md.fromId);
    const to = classById(md.toId);
    if (from.course_id !== to.course_id && !md.ack) return;
    md.phase = "sending";
    md.error = null;
    requestRender();
    try {
      const res = await api.swap({
        from_class_id: md.fromId,
        from_regist_type: from.regist_type,
        to_class_id: md.toId,
        to_regist_type: to.regist_type,
        confirm_cross_course_risk: !!md.ack,
      });
      md.attempts = res.attempts;
      md.phase = "done";
    } catch (err) {
      if (err.code === "capability_locked") ui.modal = { kind: "locks" };
      else {
        md.phase = "choose";
        md.error = err.message;
      }
    }
    requestRender();
  }

  function syncCreditSchedulePreview() {
    const md = ui.modal;
    if (!md || md.kind !== "credit-schedule") return;
    const v = validateCreditSchedule(md.round1At, md.round2At);
    const box = $("cs-preview");
    const save = $("cs-save");
    if (box) {
      box.className = `precheck-box ${v.ok ? "ok" : v.empty ? "neutral" : "danger"}`;
      const strong = document.createElement("strong");
      strong.textContent = v.ok ? "Tóm tắt áp dụng" : "Chưa lưu được";
      const span = document.createElement("span");
      span.textContent = v.ok ? v.summary : v.message;
      box.replaceChildren(strong, span);
    }
    if (save) save.disabled = !v.ok;
  }

  function updateCreditScheduleField(kind, value) {
    const md = ui.modal;
    if (!md || md.kind !== "credit-schedule") return;
    if (kind === "cs-r1") md.round1At = value;
    else md.round2At = value;
    syncCreditSchedulePreview();
  }

  function closeModal() {
    if (ui.modal?.phase === "sending") return;
    ui.modal = null;
    requestRender();
  }

  // --- Click actions --------------------------------------------------------------------

  const ACTIONS = {
    noop() {},
    tab(el) {
      ui.tab = el.dataset.tab;
      ui.modal = null;
      ui.picker = ui.tab === "plan" ? ui.picker : null;
      if (!ui.picker) ui.previewClassId = null;
      if (ui.tab === "log") api.getAttempts().then((r) => { store.attempts = r.attempts; requestRender(); });
      requestRender();
    },
    "set-theme"(el) {
      const next = el.dataset.theme === "dark" ? "dark" : "light";
      if (ui.theme === next) return;
      ui.theme = next;
      localStorage.setItem(THEME_KEY, ui.theme);
      requestRender();
    },
    "toggle-theme"() {
      ui.theme = ui.theme === "dark" ? "light" : "dark";
      localStorage.setItem(THEME_KEY, ui.theme);
      requestRender();
    },
    "toggle-auto"() {
      if (store.server.settings?.auto_register_enabled) {
        run(async () => {
          await api.patchSettings({ auto_register_enabled: false });
          toast("ok", "Đã tắt tự đăng ký. Bot vẫn canh và báo, không gửi lệnh tự động.");
        });
      } else {
        ui.modal = { kind: "auto-on" };
        requestRender();
      }
    },
    "auto-on-confirm"() {
      ui.modal = null;
      run(async () => {
        await api.patchSettings({ auto_register_enabled: true });
        toast("warn", "Đã bật tự đăng ký. Bot có thể gửi lệnh thật khi thấy ghế hoặc cổng mở.");
      });
    },
    "info-gate"() { ui.modal = { kind: "gate" }; requestRender(); },
    "info-bot"() { ui.modal = { kind: "bot" }; requestRender(); },
    "info-credits"() { ui.modal = { kind: "credits" }; requestRender(); },
    "open-credit-schedule"() {
      const semKey = store.server?.semester?.semester_key || null;
      const cur = store.server?.credits?.schedule || null;
      ui.modal = {
        kind: "credit-schedule",
        semKey,
        round1At: cur?.round1_at || "",
        round2At: cur?.round2_at || "",
        hasSaved: !!cur,
      };
      requestRender();
    },
    "credit-schedule-save"() {
      const md = ui.modal;
      if (!md || md.kind !== "credit-schedule") return;
      const r1 = $("cs-r1")?.value ?? md.round1At;
      const r2 = $("cs-r2")?.value ?? md.round2At;
      const v = validateCreditSchedule(r1, r2);
      if (!v.ok) {
        md.round1At = r1;
        md.round2At = r2;
        syncCreditSchedulePreview();
        return;
      }
      run(async () => {
        const res = await api.setCreditSchedule({ round1_at: r1, round2_at: r2 });
        if (res?.credits && store.server) store.server.credits = res.credits;
        ui.modal = null;
        toast("ok", "Đã lưu lịch đăng ký 18 → 25 tín chỉ cho học kỳ này.");
        requestRender();
      });
    },
    "credit-schedule-clear"() {
      const md = ui.modal;
      if (!md || md.kind !== "credit-schedule") return;
      run(async () => {
        const res = await api.clearCreditSchedule();
        if (res?.credits && store.server) store.server.credits = res.credits;
        ui.modal = null;
        toast("ok", "Đã xóa lịch đăng ký; dùng mức 18 tín chỉ mặc định.");
        requestRender();
      });
    },
    "info-locks"() { ui.modal = { kind: "locks" }; requestRender(); },
    "bot-retry"() {
      ui.modal = null;
      run(async () => {
        await api.botRetry();
        toast("ok", "Đã gỡ ngắt mạch. Bot thử canh lại với nhịp thấp.");
      }, "retry");
    },
    "gate-ack"() {
      ui.modal = null;
      run(async () => {
        await api.gateAcknowledge();
        toast("ok", "Đã xác nhận đợt mới. Bấm Đồng bộ đã ĐK để đọc lại lớp đã đăng ký.");
      });
    },
    "ack-mismatch"() { ui.modal = { kind: "mismatch" }; requestRender(); },
    "ack-mismatch-confirm"() {
      ui.modal = null;
      run(async () => {
        await api.gateAcknowledge();
        toast("warn", "Đã chuyển học kỳ đang soạn theo cổng. Lịch của kỳ cũ được giữ nhưng ẩn.");
        await resync();
      });
    },
    "dismiss-alert"(el) { run(() => api.dismissAlert(el.dataset.alert)); },
    relogin() {
      run(async () => {
        await api.logout();
        await resync();
      });
    },
    "resume-item"(el) {
      const item = itemById(el.dataset.item);
      run(async () => {
        await api.resumePlanItem(el.dataset.item);
        if (item) toast("ok", `Mục #${item.position + 1} tiếp tục canh.`);
      });
    },
    "resolve-unconfirmed"(el) {
      const item = itemById(el.dataset.item);
      run(async () => {
        await api.resolveUnconfirmed(el.dataset.item, "paused");
        if (item) toast("ok", `Đã mở khóa mục #${item.position + 1} sang Tạm dừng.`);
      });
    },
    "show-item"(el) {
      ui.modal = null;
      ui.picker = null;
      ui.previewClassId = null;
      selectItem(el.dataset.item);
    },
    "pick-for-item"(el) {
      const item = itemById(el.dataset.item);
      if (!item) return;
      const slot = firstSlot(item);
      openPicker(slot ? { mode: "slot", ...slot, forItemId: item.id } : { mode: "course", forItemId: item.id });
    },
    "add-backup"(el) {
      const item = itemById(el.dataset.item);
      if (!item) return;
      openPicker({ mode: "course", forItemId: item.id, ...(firstSlot(item) || {}) });
    },
    "open-slot"(el) {
      openPicker({ mode: "slot", day: Number(el.dataset.day), period: Number(el.dataset.period), forItemId: ui.picker?.forItemId || null });
    },
    "open-picker-all"() { openPicker({ mode: "all" }); },
    "open-unparsed"() { openPicker({ mode: "unparsed" }); },
    "open-outside"() { openPicker({ mode: "outside" }); },
    "open-gdtc-unknown"() { openPicker({ mode: "gdtc-unknown" }); },
    "close-drawer"() { ui.picker = null; ui.previewClassId = null; requestRender(); },
    "picker-mode"(el) {
      if (!ui.picker) return;
      const mode = el.dataset.mode;
      if (mode === "slot" && !ui.picker.day) Object.assign(ui.picker, firstSlot(itemById(ui.picker.forItemId)) || {});
      ui.picker.mode = mode;
      ui.previewClassId = null;
      requestRender();
    },
    "picker-clear-item"() {
      if (!ui.picker) return;
      ui.picker.forItemId = null;
      if (ui.picker.mode === "course") ui.picker.mode = ui.picker.day ? "slot" : "all";
      ui.previewClassId = null;
      requestRender();
    },
    block(el) {
      const id = el.dataset.item || null;
      if (id) {
        ui.selectedItemId = id;
        ui.scrollToItem = id;
      }
      openPicker({ mode: "slot", day: Number(el.dataset.day), period: Number(el.dataset.period), forItemId: id });
    },
    "select-item"(el) {
      const id = el.dataset.item;
      selectItem(ui.selectedItemId === id ? null : id, { scroll: false });
    },
    "move-up"(el) { moveItem(el.dataset.item, -1); },
    "move-down"(el) { moveItem(el.dataset.item, 1); },
    "opt-up"(el) {
      const item = itemById(el.dataset.item);
      const i = Number(el.dataset.idx);
      if (!item || i < 1) return;
      const ids = item.options.map((o) => o.class_id);
      [ids[i - 1], ids[i]] = [ids[i], ids[i - 1]];
      setOptions(item, ids, i === 1 ? `Lớp chính mới của mục #${item.position + 1}: ${shortCid(ids[0])}.` : null);
    },
    "opt-down"(el) {
      const item = itemById(el.dataset.item);
      const i = Number(el.dataset.idx);
      if (!item || i >= item.options.length - 1) return;
      const ids = item.options.map((o) => o.class_id);
      [ids[i + 1], ids[i]] = [ids[i], ids[i + 1]];
      setOptions(item, ids, i === 0 ? `Lớp chính mới của mục #${item.position + 1}: ${shortCid(ids[0])}.` : null);
    },
    "opt-remove"(el) {
      const item = itemById(el.dataset.item);
      const i = Number(el.dataset.idx);
      if (!item || i < 1) return;
      const removed = item.options[i].class_id;
      setOptions(item, item.options.filter((_, k) => k !== i).map((o) => o.class_id), `Đã gỡ dự phòng ${shortCid(removed)}.`);
    },
    "set-mode"(el) {
      const mode = el.dataset.mode;
      run(async () => {
        await api.patchPlanItem(el.dataset.item, { mode });
        if (mode === "notify") toast("ok", "Mục chuyển sang Chỉ báo: bot canh và báo, không gửi lệnh.");
      });
    },
    "delete-item"(el) {
      const id = el.dataset.item;
      if (ui.armedDelete === id) {
        ui.armedDelete = null;
        const item = itemById(id);
        run(async () => {
          await api.deletePlanItem(id);
          toast("ok", `Đã gỡ mục #${(item?.position ?? 0) + 1} khỏi lịch. Lớp đã đăng ký trên portal (nếu có) không bị hủy.`);
        });
      } else {
        ui.armedDelete = id;
        requestRender();
        setTimeout(() => {
          if (ui.armedDelete === id) {
            ui.armedDelete = null;
            requestRender();
          }
        }, 4000);
      }
    },
    "add-item"(el) {
      const cid = el.dataset.class;
      const cls = classById(cid);
      run(async () => {
        const res = await api.addPlanItem({ class_id: cid, regist_type: cls?.regist_type });
        const item = res.item;
        toast("ok", `Đã thêm mục #${item.position + 1}: ${cls?.course_name || cid}. Chưa gửi gì tới portal.`);
        ui.selectedItemId = item.id;
        ui.scrollToItem = item.id;
        if (ui.picker) ui.picker.forItemId = item.id;
        requestRender();
      });
    },
    "add-backup-for"(el) { addBackup(el.dataset.item, el.dataset.class); },
    register(el) { openRegister(el.dataset.class, el.dataset.item); },
    "register-send"() { sendRegister(); },
    drop(el) { openDrop(el.dataset.class, el.dataset.item); },
    "drop-send"() { sendDrop(); },
    swap(el) { openSwap(el.dataset.class, el.dataset.item); },
    "swap-send"() { sendSwap(); },
    "sync-registered"() {
      run(async () => {
        const res = await api.syncRegistered();
        const rs = res.registered_sync;
        toast(rs.valid ? "ok" : "warn", rs.valid ? `Đã đồng bộ: ${rs.row_count} lớp đã đăng ký.` : `Chưa đọc được lớp đã đăng ký: ${rs.error || "không rõ lý do"}.`);
      }, "sync");
    },
    "refresh-classes"() {
      run(async () => {
        await api.refreshClasses();
        await resync();
        toast("ok", "Đã kéo lại danh mục. Loại đọc lỗi vẫn được đánh dấu riêng.");
      }, "refresh");
    },
    "cat-type"(el) { ui.catalog.type = el.dataset.type; requestRender(); },
    "log-outcome"(el) { ui.log.outcome = el.dataset.outcome; requestRender(); },
    "jump-state"(el) {
      const item = (store.server.plan || []).find((i) => i.state === el.dataset.state);
      if (item) selectItem(item.id);
    },
    logout() { ui.modal = { kind: "logout" }; requestRender(); },
    "logout-confirm"() {
      ui.modal = null;
      run(async () => {
        await api.logout();
        ui.login = { ...ui.login, step: "credentials", error: null, busy: false };
        await resync();
      });
    },
    "unlock-auth"() {
      run(async () => {
        await api.unlockAuth();
        ui.login.error = null;
        await resync();
      });
    },
    "notify-test"() {
      run(async () => {
        const res = await api.testNotify();
        ui.notifyResults = res.results;
        requestRender();
      }, "notify");
    },
    "notify-permission"() {
      if (typeof Notification === "undefined") return;
      Notification.requestPermission().then(() => invalidate());
    },
    "save-secret"(el) {
      const key = el.dataset.key;
      const input = $(key);
      const value = input?.value.trim();
      if (!value) {
        toast("warn", "Ô đang trống, chưa lưu gì.");
        return;
      }
      run(async () => {
        await api.patchSettings({ [key]: value });
        if (input) input.value = "";
        toast("ok", "Đã lưu vào Windows Credential Manager. Giá trị không được hiển thị lại.");
      });
    },
    "clear-secret"(el) {
      run(async () => {
        await api.patchSettings({ [el.dataset.key]: null });
        toast("ok", "Đã xóa bí mật đã lưu.");
      });
    },
    "dismiss-toast"(el) {
      ui.toasts = ui.toasts.filter((t) => String(t.id) !== el.dataset.id);
      requestRender();
    },
    "close-modal"() { closeModal(); },
    "modal-backdrop"(el, e) { if (e.target === el) closeModal(); },
  };

  document.addEventListener("click", (e) => {
    const el = e.target.closest("[data-act]");
    if (!el || el.disabled) return;
    const control = e.target.closest("input, select, textarea, label, option");
    if (control && control !== el && el.contains(control)) return;
    const fn = ACTIONS[el.dataset.act];
    if (fn) fn(el, e);
  });

  // --- Change / input / submit ----------------------------------------------------------

  const CHANGES = {
    "set-semester"(el) {
      const [year_study, term_id] = el.value.split("|");
      run(async () => {
        await api.setSemester({ year_study, term_id });
        ui.week = "all";
        await resync();
        toast("ok", `Đang soạn lịch cho ${term_id} · ${year_study}.`);
      });
    },
    "set-week"(el) { ui.week = el.value === "all" ? "all" : Number(el.value); requestRender(); },
    "toggle-backups"(el) { ui.showAllBackups = el.checked; requestRender(); },
    "upgrade-same"(el) { run(() => api.patchPlanItem(el.dataset.item, { upgrade_same: el.checked })); },
    "upgrade-cross"(el) { run(() => api.patchPlanItem(el.dataset.item, { upgrade_cross: el.checked })); },
    "add-backup-to"(el) {
      const itemId = el.value;
      el.value = "";
      if (itemId) addBackup(itemId, el.dataset.class);
    },
    "cat-day"(el) { ui.catalog.day = el.value; requestRender(); },
    "cat-seats"(el) { ui.catalog.onlySeats = el.checked; requestRender(); },
    "cat-noconf"(el) { ui.catalog.noConflict = el.checked; requestRender(); },
    "picker-seats"(el) { if (ui.picker) { ui.picker.onlySeats = el.checked; ui.previewClassId = null; requestRender(); } },
    "picker-noconf"(el) { if (ui.picker) { ui.picker.hideConflicts = el.checked; ui.previewClassId = null; requestRender(); } },
    "cs-r1"(el) { updateCreditScheduleField("cs-r1", el.value); },
    "cs-r2"(el) { updateCreditScheduleField("cs-r2", el.value); },
    "log-action"(el) { ui.log.action = el.value; requestRender(); },
    "swap-to"(el) {
      if (ui.modal?.kind !== "swap") return;
      ui.modal.toId = el.value || null;
      ui.modal.ack = false;
      requestRender();
    },
    "swap-ack"(el) { if (ui.modal?.kind === "swap") { ui.modal.ack = el.checked; requestRender(); } },
    "setting-num"(el) {
      const v = Number(el.value);
      const min = Number(el.min);
      const max = Number(el.max);
      if (!Number.isInteger(v) || v < min || v > max) {
        toast("warn", `Giá trị phải là số nguyên từ ${min} tới ${max}.`);
        invalidate();
        return;
      }
      run(() => api.patchSettings({ [el.dataset.key]: v }));
    },
    "setting-bool"(el) { run(() => api.patchSettings({ [el.dataset.key]: el.checked })); },
    "setting-chat"(el) {
      const v = el.value.trim();
      if (!v) return;
      run(async () => {
        await api.patchSettings({ telegram_chat_id: v });
        el.value = "";
        toast("ok", "Đã lưu chat ID.");
      });
    },
    "set-program"(el) {
      run(async () => {
        await api.setProgram(el.value);
        await resync();
        toast("ok", "Đã đổi chương trình đào tạo. Danh mục được kéo theo chương trình mới.");
      });
    },
  };

  document.addEventListener("change", (e) => {
    const el = e.target.closest("[data-change]");
    if (el) CHANGES[el.dataset.change]?.(el);
  });

  document.addEventListener("input", (e) => {
    const el = e.target;
    const kind = el.dataset?.input;
    if (kind === "cat-query") {
      ui.catalog.query = el.value;
      requestRender();
    } else if (kind === "picker-query" && ui.picker) {
      ui.picker.query = el.value;
      ui.previewClassId = null;
      requestRender();
    } else if (kind === "cs-r1" || kind === "cs-r2") {
      updateCreditScheduleField(kind, el.value);
    }
  });

  document.addEventListener("submit", (e) => {
    const form = e.target.closest("form[data-submit]");
    if (!form) return;
    e.preventDefault();
    const kind = form.dataset.submit;
    const L = ui.login;
    const fd = new FormData(form);
    if (kind === "login") {
      const username = String(fd.get("username") || "").trim();
      const password = String(fd.get("password") || "");
      L.username = username;
      if (!username || !password) {
        L.error = "Nhập đủ mã sinh viên và mật khẩu.";
        requestRender();
        return;
      }
      L.busy = true;
      L.error = null;
      requestRender();
      api
        .login({ username, password })
        .then(() => resync())
        .catch((err) => {
          L.error = err.message;
          return resync();
        })
        .finally(() => {
          L.busy = false;
          invalidate();
        });
    } else if (kind === "choose-program") {
      const id = String(fd.get("program") || "");
      L.program = id;
      run(async () => {
        await api.setProgram(id);
        await resync();
      });
    } else if (kind === "choose-semester") {
      const year_study = String(fd.get("year"));
      const term_id = String(fd.get("term"));
      run(async () => {
        await api.setSemester({ year_study, term_id });
        await resync();
        toast("ok", `Đang soạn lịch cho ${term_id} · ${year_study}. Bấm một ô trên lưới để bắt đầu.`);
      });
    } else if (kind === "credit-schedule") {
      ACTIONS["credit-schedule-save"]();
    }
  });

  return { ACTIONS, closeModal, moveItem, reorderItems, selectItem };
}
