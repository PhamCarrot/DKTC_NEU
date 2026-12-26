/**
 * User actions: clicks, form changes, text input and submits. Every handler goes through the API
 * adapter and lets the event stream or a resync update the store; nothing here writes server state
 * directly.
 */

import {
  ROW_LIMIT,
  THEME_KEY,
  requestRender,
  store,
  toast,
} from "./store.js";
import { announce, requestBrowserPermission, unlockAudio } from "./notifications.js";
import { buildModel, dropBlock, registerBlock, registrationContext, shortCid, swapBlock, swapNeedsWarning, swapTarget, validateCreditSchedule } from "./model.js";

export function createActions({ api, resync, refreshLog, invalidate, updateSearch }) {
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
      if (err.code === "stale_options" || err.code === "stale_settings") await resync();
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
  let typingTimer = null;
  const renderSoon = () => {
    clearTimeout(typingTimer);
    typingTimer = setTimeout(updateSearch, 120);
  };
  const itemById = (id) => (store.server?.plan || []).find((i) => i.id === id) || null;
  const classById = (cid) => model().classById.get(cid) || null;

  function firstSlot(item) {
    const cls = item && classById(item.options[0]?.class_id);
    const slot = cls?.parse_ok ? cls.slots?.find((s) => s.periods?.some((p) => p >= 1 && p <= 9)) : null;
    return slot ? { day: slot.day, period: Math.min(...slot.periods.filter((p) => p >= 1 && p <= 9)) } : null;
  }

  function openPicker(p) {
    ui.picker = { query: "", onlySeats: false, hideConflicts: false, forItemId: null, ...p, limit: ROW_LIMIT, _focused: false };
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

  function expectedAuto() {
    return { expected_auto_register_enabled: store.server.capabilities?.read_only
      ? !!store.server.settings.auto_register_enabled : $("master-switch")?.getAttribute("aria-pressed") === "true" };
  }

  function setOptions(item, classIds, message, action = null) {
    const byId = new Map(item.options.map((o) => [o.class_id, o]));
    const ref = (cid) => ({ class_id: cid, regist_type: byId.get(cid)?.regist_type || classById(cid)?.regist_type });
    const [primary, ...backups] = classIds;
    return run(async () => {
      await api.patchPlanItem(item.id, {
        primary: ref(primary), backups: backups.map(ref),
        expected_options: item.options.map((o) => o.class_id), ...expectedAuto(),
      });
      if (message) toast("ok", message, action ? 8000 : undefined, action);
    });
  }

  function undoRemoval(itemId, previous, removed, heldBefore) {
    const item = itemById(itemId);
    const reason = !item ? "mục đã bị gỡ khỏi lịch"
      : item.state === "unconfirmed" ? "mục đang khóa chờ đối soát"
        : (item.held_class_id || null) !== heldBefore ? "lớp đang giữ của mục đã đổi"
          : ![previous.filter((cid) => cid !== removed).join("|"), previous.join("|")].includes(item.options.map((o) => o.class_id).join("|")) ? "thứ tự lớp của mục đã đổi"
            : null;
    if (reason) {
      toast("warn", `Không hoàn tác được: ${reason}. Thêm lại ${shortCid(removed)} bằng “+ Dự phòng” nếu cần.`);
      return;
    }
    setOptions(item, previous, `Đã khôi phục dự phòng ${shortCid(removed)} cho mục #${item.position + 1}.`);
  }

  function addBackup(itemId, classId) {
    const item = itemById(itemId);
    if (!item) return;
    run(async () => {
      const result = await api.patchPlanItem(item.id, {
        append_backup: { class_id: classId, regist_type: classById(classId)?.regist_type }, ...expectedAuto(),
      });
      const rank = result.item.options.find((o) => o.class_id === classId)?.rank;
      toast("ok", `Đã thêm ${shortCid(classId)} làm DP${rank} cho mục #${result.item.position + 1}.`);
    });
  }

  async function openRegister(classId, itemId) {
    const m = model();
    const cls = m.classById.get(classId);
    if (!cls || m.regSet.has(classId) || registerBlock(m, cls)) return;
    const md = { kind: "register", classId, cls, itemId: itemId || null, phase: "checking", context: registrationContext(m, cls) };
    ui.modal = md;
    requestRender();
    try {
      md.pre = await api.precheck({ class_id: classId, regist_type: cls.regist_type });
      md.phase = "ready";
      setTimeout(() => {
        if (ui.modal === md && md.phase === "ready") {
          md.phase = "stale";
          requestRender();
        }
      }, 30000);
    } catch (err) {
      md.phase = "error";
      md.errorStage = "precheck";
      md.error = err.message;
    }
    requestRender();
  }

  async function sendRegister() {
    const md = ui.modal;
    if (!md || md.kind !== "register" || md.phase !== "ready" || (md.pre?.local_check?.credit_exceeded || md.pre?.local_check?.credit_unknown)) return;
    const m = model();
    const cls = m.classById.get(md.classId);
    if (!cls || m.regSet.has(md.classId) || registerBlock(m, cls) || registrationContext(m, cls) !== md.context) return;
    md.phase = "sending";
    requestRender();
    try {
      // Reuse the displayed precheck and pass through the user's acknowledgement of warnings.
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
      md.errorStage = "write";
      md.error = err.message;
    }
    requestRender();
  }

  function openDrop(classId, itemId) {
    const m = model();
    const cls = m.classById.get(classId);
    if (m.write.drop.locked) {
      ui.modal = { kind: "locks" };
    } else if (cls && m.regSet.has(classId) && !dropBlock(m, cls)) {
      ui.modal = { kind: "drop", classId, cls, itemId: itemId || null, phase: "confirm" };
    } else return;
    requestRender();
  }

  async function sendDrop() {
    const md = ui.modal;
    if (!md || md.kind !== "drop" || md.phase !== "confirm") return;
    const m = model();
    const cls = m.classById.get(md.classId);
    if (!cls || !m.regSet.has(md.classId) || dropBlock(m, cls)) return;
    md.phase = "sending";
    md.error = null;
    requestRender();
    try {
      const res = await api.drop({ class_id: md.classId, regist_type: cls.regist_type });
      md.attempt = res.attempt;
      md.phase = "done";
    } catch (err) {
      if (err.code === "capability_locked" && ui.modal === md && !model().readOnly) ui.modal = { kind: "locks" };
      else {
        md.phase = "confirm";
        md.error = err.message;
      }
    }
    requestRender();
  }

  async function openSwap(classId, itemId) {
    const m = model();
    if (m.write.drop.locked && m.write.transfer.locked) {
      ui.modal = { kind: "locks" };
      requestRender();
      return;
    }
    const from = m.classById.get(classId);
    if (!from || !m.regSet.has(classId) || swapBlock(m, from)) return;
    const item = itemId ? itemById(itemId) : m.itemOf(classId)?.item;
    const primary = item?.options[0]?.class_id;
    const toId = item && primary && primary !== classId && !m.regSet.has(primary) ? primary : null;
    const siblingsLoading = from.regist_type == null || !m.store.classes.some(
      (c) => c.course_id === from.course_id && !m.regSet.has(c.class_id),
    );
    const md = { kind: "swap", fromId: classId, from, itemId: item?.id || null, toId, ack: false,
      phase: "choose", extraClasses: [], siblingsLoading, siblingsError: null };
    ui.modal = md;
    requestRender();
    if (!siblingsLoading) return;
    try {
      const res = await api.getCourseClasses(from.course_id);
      if (ui.modal !== md) return;
      md.extraClasses = res.classes || [];
    } catch (err) {
      if (ui.modal !== md) return;
      md.siblingsError = err.message || "Không tải được lớp cùng môn.";
    }
    md.siblingsLoading = false;
    requestRender();
  }

  async function sendSwap() {
    const md = ui.modal;
    if (!md || md.kind !== "swap" || md.phase !== "choose" || !md.toId) return;
    const m = model();
    const from = m.classById.get(md.fromId);
    const to = swapTarget(m, md);
    if (!from || !m.regSet.has(md.fromId) || !to || swapBlock(m, from, to)) return;
    if ((from.course_id !== to.course_id || swapNeedsWarning(m, from, to)) && !md.ack) return;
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
        acknowledge_warnings: !!md.ack,
      });
      md.attempts = res.attempts;
      md.phase = "done";
    } catch (err) {
      if (err.code === "capability_locked" && ui.modal === md && !model().readOnly) ui.modal = { kind: "locks" };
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
    "retry-state"() { store.bootError = null; requestRender(); resync(); },
    tab(el) {
      ui.tab = el.dataset.tab;
      if (globalThis.location && location.hash !== `#${ui.tab}`) history.pushState(null, "", `#${ui.tab}`);
      ui.modal = null;
      ui.picker = ui.tab === "plan" ? ui.picker : null;
      if (!ui.picker) ui.previewClassId = null;
      refreshLog();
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
    "disable-auto"() {
      run(async () => {
        await api.patchSettings({ auto_register_enabled: false });
        toast("ok", "Đã tắt tự đăng ký. Bot vẫn canh và báo, không gửi lệnh tự động.");
      });
    },
    "toggle-auto"() {
      if (store.server.capabilities?.read_only) return;
      if (store.server.settings?.auto_register_enabled) {
        ACTIONS["disable-auto"]();
      } else {
        ui.modal = { kind: "auto-on" };
        requestRender();
      }
    },
    "auto-on-confirm"() {
      if (store.server.capabilities?.read_only) return;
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
        ui.picker = null;
        ui.previewClassId = null;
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
    "resolve-attempt"(el) {
      run(async () => {
        await api.resolveUnconfirmedAttempt(el.dataset.id, el.dataset.resolution);
        toast("ok", "Đã lưu xác nhận và mở khóa lệnh.");
      }, `resolve-attempt-${el.dataset.id}`);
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
      openPicker({ mode: "slot", day: Number(el.dataset.day), period: Number(el.dataset.period),
                   periodEnd: Number(el.dataset.periodEnd || el.dataset.period), forItemId: ui.picker?.forItemId || null });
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
      ui.picker.limit = ROW_LIMIT;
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
      const previous = item.options.map((o) => o.class_id);
      const heldBefore = item.held_class_id || null;
      setOptions(item, previous.filter((_, k) => k !== i), `Đã gỡ dự phòng ${shortCid(removed)}.`,
        { label: "Hoàn tác", run: () => undoRemoval(item.id, previous, removed, heldBefore) });
    },
    "set-mode"(el) {
      const mode = el.dataset.mode;
      run(async () => {
        await api.patchPlanItem(el.dataset.item, { mode, ...expectedAuto() });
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
        const res = await api.addPlanItem({ class_id: cid, regist_type: cls?.regist_type, ...expectedAuto() });
        const item = res.item;
        toast("ok", `Đã thêm mục #${item.position + 1}: ${cls?.course_name || cid}.`);
        ui.selectedItemId = item.id;
        ui.scrollToItem = item.id;
        ui.picker = null;
        ui.previewClassId = null;
        requestRender();
      });
    },
    "add-backup-for"(el) { addBackup(el.dataset.item, el.dataset.class); },
    register(el) { openRegister(el.dataset.class, el.dataset.item); },
    "register-send"() { sendRegister(); },
    "register-recheck"() {
      const md = ui.modal;
      if (md?.kind === "register") openRegister(md.classId, md.itemId);
    },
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
    "cat-type"(el) { ui.catalog.type = el.dataset.type; ui.catalog.limit = ROW_LIMIT; requestRender(); },
    "cat-more"() { ui.catalog.limit += ROW_LIMIT; requestRender(); },
    "picker-more"() { if (ui.picker) { ui.picker.limit += ROW_LIMIT; requestRender(); } },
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
        ui.picker = null;
        ui.previewClassId = null;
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
        await unlockAudio();
        const local = announce("DKTC_NEU: Tin thử", "Thông báo từ ứng dụng đăng ký tín chỉ.");
        const res = await api.testNotify();
        ui.notifyResults = [
          { channel: "Trình duyệt", ok: local.browser, detail: local.browser ? "Đã hiển thị" : "Đang tắt hoặc chưa được cấp quyền" },
          { channel: "Âm thanh", ok: local.sound, detail: local.sound ? "Đã phát" : "Đang tắt hoặc trình duyệt chưa cho phát" },
          ...res.results.filter((r) => r.channel !== "Trình duyệt + Âm thanh"),
        ];
        requestRender();
      }, "notify");
    },
    "notify-permission"() {
      requestBrowserPermission().then(() => invalidate());
    },
    "save-secret"(el) {
      const key = el.dataset.key;
      const input = $(key === "telegram_chat_id" ? "set-chat" : key);
      const value = input?.value.trim();
      if (!value) {
        toast("warn", "Ô đang trống, chưa lưu gì.");
        return;
      }
      run(async () => {
        await api.patchSettings({ [key]: value });
        if (input?.value.trim() === value) input.value = "";
        toast("ok", key === "telegram_chat_id" ? "Đã lưu chat ID." : "Đã lưu bí mật. Giá trị không được hiển thị lại.");
      });
    },
    "clear-secret"(el) {
      run(async () => {
        await api.patchSettings({ [el.dataset.key]: null });
        toast("ok", el.dataset.key === "telegram_chat_id" ? "Đã xóa chat ID." : "Đã xóa bí mật đã lưu.");
      });
    },
    "dismiss-toast"(el) {
      ui.toasts = ui.toasts.filter((t) => String(t.id) !== el.dataset.id);
      requestRender();
    },
    "toggle-alerts"() {
      ui.alertsExpanded = !ui.alertsExpanded;
      requestRender();
    },
    "toast-action"(el) {
      const t = ui.toasts.find((x) => String(x.id) === el.dataset.id);
      ui.toasts = ui.toasts.filter((x) => x !== t);
      requestRender();
      t?.action?.run();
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
    "cat-day"(el) { ui.catalog.day = el.value; ui.catalog.limit = ROW_LIMIT; requestRender(); },
    "cat-seats"(el) { ui.catalog.onlySeats = el.checked; ui.catalog.limit = ROW_LIMIT; requestRender(); },
    "cat-noconf"(el) { ui.catalog.noConflict = el.checked; ui.catalog.limit = ROW_LIMIT; requestRender(); },
    "picker-seats"(el) { if (ui.picker) { ui.picker.onlySeats = el.checked; ui.picker.limit = ROW_LIMIT; ui.previewClassId = null; requestRender(); } },
    "picker-noconf"(el) { if (ui.picker) { ui.picker.hideConflicts = el.checked; ui.picker.limit = ROW_LIMIT; ui.previewClassId = null; requestRender(); } },
    "cs-r1"(el) { updateCreditScheduleField("cs-r1", el.value); },
    "cs-r2"(el) { updateCreditScheduleField("cs-r2", el.value); },
    "log-action"(el) { ui.log.action = el.value; requestRender(); },
    "swap-to"(el) {
      if (ui.modal?.kind !== "swap" || ui.modal.phase !== "choose") return;
      ui.modal.toId = el.value || null;
      ui.modal.ack = false;
      requestRender();
    },
    "swap-ack"(el) {
      if (ui.modal?.kind !== "swap" || ui.modal.phase !== "choose") return;
      ui.modal.ack = el.checked;
      requestRender();
    },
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
    "setting-bool"(el) {
      if (el.dataset.key === "sound_enabled" && el.checked) void unlockAudio();
      run(() => api.patchSettings({ [el.dataset.key]: el.checked }));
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
      ui.catalog.limit = ROW_LIMIT;
      renderSoon();
    } else if (kind === "picker-query" && ui.picker) {
      ui.picker.query = el.value;
      ui.picker.limit = ROW_LIMIT;
      ui.previewClassId = null;
      renderSoon();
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
    if (L.busy || ui.busy.has("setup-program") || ui.busy.has("setup-semester")) return;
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
      const id = String(fd.get("program") || "").trim();
      if (!id || id === "null") return;
      L.program = id;
      run(async () => {
        await api.setProgram(id);
        await resync();
      }, "setup-program");
    } else if (kind === "choose-semester") {
      const year_study = String(fd.get("year") || "").trim();
      const term_id = String(fd.get("term") || "").trim();
      if (!year_study || year_study === "null" || !term_id || term_id === "null") return;
      L.year = year_study;
      L.term = term_id;
      run(async () => {
        await api.setSemester({ year_study, term_id });
        await resync();
        toast("ok", `Đang soạn lịch cho ${term_id} · ${year_study}. Bấm một ô trên lưới để bắt đầu.`);
      }, "setup-semester");
    } else if (kind === "credit-schedule") {
      ACTIONS["credit-schedule-save"]();
    }
  });

  return { ACTIONS, closeModal, moveItem, reorderItems, selectItem };
}
