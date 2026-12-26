import { PERIOD_TIMES, actionLabel, dayLabel, gdtcShiftForSlot, outcomeMeta, slotOutOfRange } from "./schedule.js";
import {
  ageSpan,
  ageText,
  classConflicts,
  dropBlock,
  fmtAge,
  fmtClock,
  fmtDateTime,
  fmtNum,
  gateMeta,
  h,
  isConflictFree,
  registerBlock,
  registrationContext,
  scheduleText,
  seatMeta,
  semesterKeyLabel,
  semesterLabel,
  shortCid,
  swapBlock,
  swapNeedsWarning,
  swapTarget,
  validateCreditSchedule,
} from "./model.js";
import { ROW_LIMIT, serverNow } from "./store.js";
import { backupSelect, moreButton, parentChildNote, registerButton, techDetails } from "./render-tabs.js";

// --- Slot picker drawer --------------------------------------------------------------

function pickerCandidates(m, p) {
  const all = m.store.classes;
  const forItem = p.forItemId ? m.itemById(p.forItemId) : null;
  switch (p.mode) {
    case "slot":
      return all.filter((c) => c.parse_ok && (c.slots || []).some((s) => s.day === p.day && s.periods?.some((n) => n >= p.period && n <= (p.periodEnd ?? p.period))));
    case "course": {
      const course = forItem?.options[0]?.course_id;
      return all.filter((c) => c.course_id === course);
    }
    case "unparsed":
      return all.filter((c) => !c.parse_ok);
    case "outside":
      return all.filter((c) => c.parse_ok && (c.slots || []).some(slotOutOfRange));
    case "gdtc-unknown":
      return all.filter((c) => c.parse_ok && (c.slots || []).some((s) => gdtcShiftForSlot(c, s)?.known === false));
    default:
      return all;
  }
}

/** A candidate for item X does not conflict with X's own held class; a class already in another item keeps its own context. */
function conflictCtx(m, cls, forItem) {
  return !m.itemOf(cls.class_id) && forItem ? { itemId: forItem.id } : {};
}

function pickerRow(m, cls, p, forItem) {
  const sm = seatMeta(cls);
  const ref = m.itemOf(cls.class_id);
  const conf = classConflicts(m, cls, conflictCtx(m, cls, forItem));
  const danger = conf.some((c) => c.tone === "danger");
  const rowCls = !cls.parse_ok ? "is-unparsed" : danger ? "is-conflict" : "";
  let plan;
  if (ref) {
    plan = `<span class="muted">Đã ở mục #${ref.item.position + 1} (${ref.opt.rank === 0 ? "lớp chính" : `DP${ref.opt.rank}`})</span>
      <button type="button" class="btn xs ghost" data-act="show-item" data-item="${h(ref.item.id)}" aria-label="${h(`Xem mục #${ref.item.position + 1} ${cls.class_id}`)}">Xem mục</button>`;
  } else if (forItem) {
    plan = `<button type="button" class="btn xs primary" data-act="add-backup-for" data-item="${h(forItem.id)}" data-class="${h(cls.class_id)}"${forItem.state === "unconfirmed" ? " disabled" : ""} aria-label="${h(`Thêm làm DP${forItem.options.length} cho #${forItem.position + 1} ${cls.class_id}`)}">Thêm làm DP${forItem.options.length} cho #${forItem.position + 1}</button>
      <button type="button" class="btn xs" data-act="add-item" data-class="${h(cls.class_id)}" aria-label="${h(`Đặt làm mục mới ${cls.class_id}`)}">Đặt làm mục mới</button>`;
  } else {
    plan = `<button type="button" class="btn xs primary" data-act="add-item" data-class="${h(cls.class_id)}" aria-label="${h(`Đặt làm mục mới ${cls.class_id}`)}">Đặt làm mục mới</button>${backupSelect(m, cls, `pk-${cls.regist_type ?? ""}-${cls.class_id}`)}`;
  }
  return `<div class="picker-item ${rowCls}" data-class="${h(cls.class_id)}">
    <div class="picker-top">
      <span class="plan-course">${h(cls.course_name)}</span>
      <span class="mono">${h(cls.class_id)}</span>
      <span class="type-tag">${h(cls.regist_type ?? "—")}</span>
      <span class="muted">${h(cls.credits)} TC</span>
      <span class="sum-spacer"></span>
      <span class="seat seat-${sm.tone}" title="${h(sm.title)}">${h(sm.long)}</span>
      ${ageSpan(null, null, { cid: cls.class_id, watched: m.watched.has(cls.class_id) })}
    </div>
    <div class="picker-meta">${h(scheduleText(cls))} · ${h(cls.professor ?? "—")} · ${h(cls.group_path)}</div>
    ${conf.length || cls.is_parent_child ? `<div class="cell-notes">${parentChildNote(cls)}${conf.map((c) => `<span class="opt-note ${c.tone}">${h(c.label)}</span>`).join("")}</div>` : ""}
    <div class="picker-actions">
      <span class="action-sep"><span class="group-label">Kế hoạch</span>${plan}</span>
      <span class="action-sep"><span class="group-label">Gửi thật</span>${registerButton(m, cls, { itemId: ref?.item.id, conflicts: forItem ? undefined : conf })}</span>
    </div>
  </div>`;
}

const courseNames = new Intl.Collator("vi");

export function pickerResults(m) {
  const p = m.ui.picker;
  const forItem = p.forItemId ? m.itemById(p.forItemId) : null;
  const q = (p.query || "").trim().toLowerCase();
  let list = pickerCandidates(m, p);
  const total = list.length;
  list = list.filter((c) => {
    if (p.onlySeats && !(c.empty > 0)) return false;
    if (p.hideConflicts && !isConflictFree(m, c, conflictCtx(m, c, forItem))) return false;
    if (q && !`${c.class_id} ${c.course_name} ${c.professor}`.toLowerCase().includes(q)) return false;
    return true;
  });
  list.sort((a, b) => courseNames.compare(a.course_name || "", b.course_name || "") || a.class_id.localeCompare(b.class_id));

  const rows = list.slice(0, p.limit || ROW_LIMIT);
  const renderRow = (c) => pickerRow(m, c, p, forItem);
  const more = moreButton("picker-more", rows.length, list.length);
  return { rows, more, renderRow, total, forItem, query: p.query || "" };
}

export function renderDrawer(m, results) {
  const p = m.ui.picker;
  if (!p) return "";
  const { rows, more, renderRow, total, forItem } = results || pickerResults(m);
  const title =
    p.mode === "slot"
      ? `${dayLabel(p.day)} · tiết ${p.period}${p.periodEnd > p.period ? `–${p.periodEnd}` : PERIOD_TIMES[p.period] ? ` (${PERIOD_TIMES[p.period]})` : ""}`
      : p.mode === "course"
        ? `Các lớp của ${forItem?.options[0]?.course_name || "môn"}`
        : p.mode === "unparsed"
          ? "Lớp có lịch không đọc được"
          : p.mode === "outside"
            ? "Lớp có tiết ngoài khung 1–9"
            : p.mode === "gdtc-unknown"
              ? "Lớp GDTC chưa rõ ca"
              : "Tìm trong toàn bộ danh mục";
  const sub =
    p.mode === "slot"
      ? `${total} lớp có buổi học chạm tiết này. Hai lớp cùng ô nhưng không chung tuần nào thì không trùng.`
      : p.mode === "unparsed"
        ? "Không xếp được lên lưới. Đường tự động từ chối các lớp này; đăng ký tay vẫn được nhưng có cảnh báo."
        : p.mode === "outside"
          ? "Có tiết ngoài khung 1–9 nên không hiện trên lưới tuần, vẫn giữ đầy đủ để bạn xem và chọn."
          : p.mode === "gdtc-unknown"
            ? "Chưa khớp ca chuẩn 1–4 của GDTC; kiểm tra giờ thực tế trước khi đăng ký."
            : `${total} lớp`;
  const unparsedCount = m.store.classes.filter((c) => !c.parse_ok).length;
  const outsideCount = m.store.classes.filter((c) => c.parse_ok && (c.slots || []).some(slotOutOfRange)).length;
  const gdtcUnknownCount = m.store.classes.filter((c) => c.parse_ok && (c.slots || []).some((s) => gdtcShiftForSlot(c, s)?.known === false)).length;
  const modes = [
    ...(forItem ? [["course", "Cùng môn"]] : []),
    ...(p.day ? [["slot", "Ca này"]] : []),
    ["all", "Tất cả"],
    ...(unparsedCount ? [["unparsed", `Lịch không đọc được (${unparsedCount})`]] : []),
    ...(outsideCount ? [["outside", `Ngoài 1–9 (${outsideCount})`]] : []),
    ...(gdtcUnknownCount ? [["gdtc-unknown", `Ca GDTC chưa rõ (${gdtcUnknownCount})`]] : []),
  ];

  return `<div class="drawer-overlay">
    <aside class="drawer-panel" role="dialog" aria-modal="false" aria-labelledby="drawer-title">
      <div class="drawer-head">
        <div class="drawer-title-wrap">
          <h3 id="drawer-title">${h(title)}</h3>
          <span class="muted">${h(sub)}</span>
        </div>
        <button type="button" class="icon-btn" data-act="close-drawer" aria-label="Đóng (Esc)" title="Đóng (Esc)">×</button>
      </div>
      ${forItem ? `<div class="drawer-for">Đang chọn dự phòng cho mục <strong>#${forItem.position + 1} ${h(forItem.options[0]?.course_name || "")}</strong> (hiện có ${forItem.options.length - 1} dự phòng). <button type="button" class="link-btn" data-act="picker-clear-item">Bỏ chọn mục</button></div>` : ""}
      <div class="drawer-tools">
        <div class="seg-toggle" role="group" aria-label="Phạm vi">
          ${modes.map(([k, label]) => `<button type="button" class="${p.mode === k ? "active" : ""}" data-act="picker-mode" data-mode="${k}" aria-pressed="${p.mode === k}">${h(label)}</button>`).join("")}
        </div>
        <label class="sr-only" for="picker-q">Tìm lớp</label>
        <input id="picker-q" class="input sm" type="search" placeholder="Tìm mã lớp, môn, giảng viên" value="${results ? "" : h(p.query || "")}" data-input="picker-query">
        <label class="toggle-inline"><input type="checkbox" id="picker-seats" data-change="picker-seats"${p.onlySeats ? " checked" : ""}> Còn ghế</label>
        <label class="toggle-inline"><input type="checkbox" id="picker-noconf" data-change="picker-noconf"${p.hideConflicts ? " checked" : ""}> Không trùng lịch</label>
      </div>
      <div class="drawer-body" data-scroll-key="drawer">
        ${rows.length || results ? `<div data-results>${results ? "" : rows.map(renderRow).join("")}</div><div data-more>${results ? "" : more}</div>` : ""}
        ${!rows.length || results ? `<p class="section-empty" data-empty-results>${total ? "Không có lớp nào khớp bộ lọc." : "Không có lớp nào học vào ca này."}</p>` : ""}
      </div>
    </aside>
  </div>`;
}

// --- Modals ---------------------------------------------------------------------------

function classSummary(m, cls) {
  const sm = seatMeta(cls);
  const cid = cls.class_id;
  return `<div class="class-summary">
    <div><strong>${h(cls.course_name)}</strong> <span class="mono">${h(cls.class_id)}</span> <span class="type-tag">${h(cls.regist_type ?? "—")}</span> <span class="muted">${h(cls.credits)} TC</span></div>
    <div class="muted">${h(scheduleText(cls))} · ${h(cls.professor || "")}</div>
    <div><span class="seat seat-${sm.tone}">${h(sm.long)}</span> <span class="muted">mẫu ghế</span> ${ageSpan(null, null, { cid, watched: m.watched.has(cid) })}</div>
  </div>`;
}

function outcomeBox(a) {
  const om = outcomeMeta(a.outcome);
  const text = {
    verified: "Đọc lại danh sách lớp đã đăng ký và thấy đúng lớp trên portal.",
    rejected: "Portal từ chối lệnh này.",
    blocked: "Bot tự chặn, lệnh chưa rời máy.",
    unconfirmed: "Đã gửi nhưng chưa biết kết quả. Lệnh có thể đã thành công: đừng đăng ký lại. Bot đang đối soát bằng cách đọc lại danh sách lớp đã đăng ký.",
  }[a.outcome] || "Đang chờ kết quả.";
  const tone = { verified: "ok", rejected: "danger", blocked: "neutral", unconfirmed: "warn" }[a.outcome] || "";
  return `<div class="precheck-box ${tone}" role="status">
    <div><span class="badge ${om.cls}" data-outcome="${h(om.code)}">${h(om.label)}</span> ${h(actionLabel(a.action))} <span class="mono">${h(a.class_id)}</span></div>
    <span>${h(text)}</span>
    ${a.reason ? `<span class="verbatim">${h(a.reason)}</span>` : ""}
    ${techDetails([a.http_status != null ? `HTTP ${a.http_status}` : "", a.latency_ms != null ? `${a.latency_ms} ms` : a.fired_at ? "đã gửi" : "chưa có"], `outcome-${a.attempt_id}`)}
  </div>`;
}

function frame({ title, body, foot, danger = false, wide = false, formSubmit = null, sending = false }) {
  const footer = sending ? foot.replaceAll('data-act="close-modal"', 'data-act="close-modal" disabled') : foot;
  const inner = `<div class="modal-body" data-scroll-key="modal-body">${body}</div><div class="modal-foot">${footer}</div>`;
  return `<div class="modal-backdrop" data-act="modal-backdrop">
    <div class="modal-box${danger ? " danger-border" : ""}${wide ? " wide" : ""}" role="dialog" aria-modal="true" aria-labelledby="modal-title" data-act="noop">
      <div class="modal-head"><h3 id="modal-title">${h(title)}</h3><button type="button" class="icon-btn" data-act="close-modal"${sending ? " disabled" : ""} aria-label="Đóng (Esc)" title="Đóng (Esc)">×</button></div>
      ${formSubmit ? `<form data-submit="${h(formSubmit)}">${inner}</form>` : inner}
    </div>
  </div>`;
}

function registerModal(m, md) {
  const cls = m.classById.get(md.classId) || md.cls;
  if (!cls) return "";
  let box = "";
  let foot = `<button type="button" class="btn" data-act="close-modal" data-autofocus>Đóng</button>`;
  if (md.phase === "checking") {
    box = `<div class="precheck-box" role="status"><strong>Đang hỏi server…</strong><span>Chỉ đọc, chưa gửi gì.</span></div>`;
  } else if (md.phase === "error") {
    box = `<div class="precheck-box danger" role="alert"><strong>${md.errorStage === "write" ? "Không nhận được kết quả đăng ký" : "Không hỏi được server"}</strong><span>${h(md.error)}</span></div>`;
  } else if (md.phase === "stale" || (md.phase === "ready" && md.context !== registrationContext(m, m.classById.get(md.classId)))) {
    box = `<div class="precheck-box warn" role="status"><strong>Cần kiểm tra lại</strong>
      <span>Thông tin đăng ký đã thay đổi hoặc lần kiểm tra trước đã hết hạn. Chưa gửi lệnh.</span></div>`;
    if (!m.regSet.has(md.classId) && m.classById.has(md.classId) && !registerBlock(m, cls)) {
      foot += `<button type="button" class="btn primary" data-act="register-recheck">Kiểm tra lại</button>`;
    }
  } else if (md.phase === "ready" || md.phase === "sending") {
    const pre = md.pre;
    const lines = [];
    const sc = pre.server_check || {};
    const lc = pre.local_check || {};
    if (!pre.gate_open) lines.push(`Cổng chưa cho phép lệnh ghi: ${pre.gate_reason}`);
    if (sc.message) lines.push(`Server: ${sc.message}`);
    if (sc.is_full && !/hết chỗ|đủ sĩ số|đủ số lượng/i.test(sc.message || "")) lines.push("Server: lớp đã hết chỗ.");
    for (const c of lc.conflicts || []) lines.push(`Kiểm tra cục bộ: ${c}`);
    if (!lc.parse_ok) lines.push("Lịch lớp này không đọc được, không kiểm được trùng lịch.");
    if (lc.is_parent_child) lines.push("Lớp có lớp con thực hành/bài tập; app chặn gửi cả tay lẫn tự động.");
    if (lc.credit_note) lines.push(`Tín chỉ: ${lc.credit_note}${lc.credit_exceeded ? " (vượt trần, không thể gửi)" : ""}`);
    if (lc.empty == null) lines.push("Không rõ số ghế.");
    const issues = !pre.ok;
    const tone = !pre.gate_open ? "neutral" : sc.is_conflict || sc.is_full || lc.credit_exceeded || lc.credit_unknown ? "danger" : issues ? "warn" : "ok";
    const heading = !pre.gate_open ? "Chưa gửi được" : !issues ? "Server báo hợp lệ"
      : sc.is_conflict || sc.is_full ? "Server báo có vấn đề" : "Kiểm tra cục bộ có cảnh báo";
    box = `<div class="precheck-box ${tone}" role="status">
      <strong>${heading}</strong>
      ${lines.map((l) => `<span>${h(l)}</span>`).join("")}
    </div>`;
    const sending = md.phase === "sending";
    const reason = !sending && registerBlock(m, cls);
    if (reason) box += `<div class="precheck-box warn" role="status">${h(reason)}</div>`;
    if (pre.gate_open && !reason && !lc.credit_exceeded && !lc.credit_unknown && !lc.is_parent_child) {
      foot = issues
        ? `<button type="button" class="btn" data-act="close-modal" data-autofocus>Không gửi</button>
           <button type="button" class="btn warn" data-act="register-send"${sending ? " disabled" : ""}>${sending ? "Đang gửi…" : "Vẫn gửi đăng ký"}</button>`
        : `<button type="button" class="btn" data-act="close-modal">Không gửi</button>
           <button type="button" class="btn ok" data-act="register-send" data-autofocus${sending ? " disabled" : ""}>${sending ? "Đang gửi…" : "Gửi đăng ký thật"}</button>`;
    }
  } else if (md.phase === "done") {
    box = outcomeBox(md.attempt);
    foot = `<button type="button" class="btn" data-act="tab" data-tab="log">Xem nhật ký</button><button type="button" class="btn primary" data-act="close-modal" data-autofocus>Đóng</button>`;
  }
  return frame({
    title: "Đăng ký ngay",
    sending: md.phase === "sending",
    body: `${classSummary(m, cls)}<p class="consequence">Gửi <strong>một lệnh đăng ký thật</strong> tới portal. Trước đó bot hỏi server xem lớp còn chỗ và kiểm tra lịch cục bộ.</p>${box}`,
    foot,
  });
}

function dropModal(m, md) {
  if (md.phase === "done") {
    return frame({ title: "Kết quả hủy lớp", body: outcomeBox(md.attempt), foot: `<button type="button" class="btn primary" data-act="close-modal" data-autofocus>Đóng</button>` });
  }
  const cls = m.classById.get(md.classId) || md.cls;
  const ref = m.itemOf(cls.class_id);
  const sending = md.phase === "sending";
  const reason = !sending && (dropBlock(m, cls) || (!m.regSet.has(cls.class_id) && "Lớp này không còn trong danh sách đã đăng ký."));
  return frame({
    title: `Hủy lớp ${shortCid(cls.class_id)}?`,
    sending,
    danger: true,
    body: `${classSummary(m, cls)}
      <ul class="consequence-list">
        <li>Gửi <strong>một lệnh hủy thật</strong> tới portal. Không có hoàn tác.</li>
        <li>Ghế vừa bỏ có thể bị người khác lấy ngay.</li>
        <li>${ref ? `Mục #${ref.item.position + 1} chuyển sang Tạm dừng; bot không tự đăng ký lại lớp này.` : "Lớp này không thuộc lịch chính."}</li>
      </ul>
      ${md.error ? `<div class="precheck-box danger" role="alert">${h(md.error)}</div>` : ""}
      ${reason ? `<div class="precheck-box warn" role="status">${h(reason)}</div>` : ""}`,
    foot: `<button type="button" class="btn" data-act="close-modal" data-autofocus>Giữ lại</button>
      <button type="button" class="btn danger" data-act="drop-send"${sending || reason ? " disabled" : ""}>${sending ? "Đang hủy…" : `Hủy lớp ${h(shortCid(cls.class_id))}`}</button>`,
  });
}

function swapModal(m, md) {
  if (md.phase === "done") {
    return frame({
      title: "Kết quả đổi lớp",
      body: md.attempts.map(outcomeBox).join(""),
      foot: `<button type="button" class="btn" data-act="tab" data-tab="log">Xem nhật ký</button><button type="button" class="btn primary" data-act="close-modal" data-autofocus>Đóng</button>`,
    });
  }
  const from = m.classById.get(md.fromId) || md.from;
  const candidates = new Map();
  for (const c of [...m.store.classes, ...md.extraClasses]) {
    if (!candidates.has(c.class_id)) candidates.set(c.class_id, c);
  }
  const others = [...candidates.values()].filter((c) => c.class_id !== from.class_id && !m.regSet.has(c.class_id));
  const same = others.filter((c) => c.course_id === from.course_id);
  const cross = others.filter((c) => c.course_id !== from.course_id);
  const to = swapTarget(m, md);
  const isCross = to && to.course_id !== from.course_id;
  const needsWarning = swapNeedsWarning(m, from, to);
  const sending = md.phase === "sending";
  const reason = to && !sending && (swapBlock(m, from, to)
    || (!m.regSet.has(from.class_id) && "Lớp nguồn không còn trong danh sách đã đăng ký."));
  const opt = (c) => `<option value="${h(c.class_id)}"${md.toId === c.class_id ? " selected" : ""}>${h(c.class_id)} · ${h(c.course_name ?? "")}</option>`;
  let detail = "";
  if (to) {
    const conf = classConflicts(m, to, { itemId: md.itemId || undefined, excludeClassId: from.class_id }).filter((c) => !(c.kind === "same_course" && to.course_id === from.course_id));
    detail = `${classSummary(m, to)}
      ${conf.length ? `<div class="cell-notes">${conf.map((c) => `<span class="opt-note ${c.tone}">${h(c.label)}</span>`).join("")}</div>` : ""}
      ${isCross
        ? `<div class="precheck-box danger strong" role="alert">
            <strong>Khác môn: hủy ${h(shortCid(from.class_id))} trước, rồi mới đăng ký ${h(shortCid(to.class_id))}</strong>
            <span>Hai lệnh không nguyên tử. Nếu lớp mới bị từ chối và đăng ký lại lớp cũ cũng thất bại, bạn <strong>mất cả hai lớp</strong>. Ghế vừa bỏ có thể bị lấy ngay.</span>
            <label class="ack"><input type="checkbox" id="swap-ack" data-change="swap-ack"${md.ack ? " checked" : ""}${sending ? " disabled" : ""}> Tôi hiểu có thể mất cả hai lớp</label>
          </div>`
        : `<div class="precheck-box" role="note"><strong>Cùng môn: một lệnh chuyển lớp của portal</strong><span>Bot đọc lại danh sách đã đăng ký sau khi gửi để xác nhận lớp đã đổi.</span>
            ${needsWarning ? `<label class="ack"><input type="checkbox" id="swap-ack" data-change="swap-ack"${md.ack ? " checked" : ""}${sending ? " disabled" : ""}> Tôi đã kiểm tra cảnh báo lịch học</label>` : ""}</div>`}`;
  }
  const go = !to
    ? `<button type="button" class="btn" disabled>Chọn lớp đích</button>`
    : isCross
      ? `<button type="button" class="btn danger" data-act="swap-send"${!md.ack || sending || reason ? " disabled" : ""}>${sending ? "Đang chạy…" : `Hủy ${h(shortCid(from.class_id))} và đăng ký ${h(shortCid(to.class_id))}`}</button>`
      : `<button type="button" class="btn primary" data-act="swap-send"${sending || reason || (needsWarning && !md.ack) ? " disabled" : ""}>${sending ? "Đang chuyển…" : "Chuyển lớp"}</button>`;
  return frame({
    title: `Đổi lớp ${shortCid(from.class_id)}`,
    sending,
    danger: !!isCross,
    wide: true,
    body: `<div class="field-col" data-modal-part="swap-source"><span class="field-label">Đang giữ</span>${classSummary(m, from)}</div>
      <div class="field-col"><label class="field-label" for="swap-to">Đổi sang</label>
        <select id="swap-to" class="input" data-change="swap-to"${sending ? " disabled" : ""}>
          <option value="">Chọn lớp đích…</option>
          ${same.length ? `<optgroup label="Cùng môn: chuyển lớp (1 lệnh)">${same.map(opt).join("")}</optgroup>` : ""}
          ${cross.length ? `<optgroup label="Khác môn: hủy rồi đăng ký (có thể mất cả 2)">${cross.map(opt).join("")}</optgroup>` : ""}
        </select>
        <div data-modal-part="swap-load">${md.siblingsLoading ? `<span class="muted" role="status">Đang tải lớp cùng môn…</span>` : ""}
        ${md.siblingsError ? `<span class="opt-note warn" role="status">${h(md.siblingsError)}</span>` : ""}</div></div>
      <div class="swap-detail" data-modal-part="swap-detail">${detail}
      ${reason ? `<div class="precheck-box warn" role="status">${h(reason)}</div>` : ""}
      ${md.error ? `<div class="precheck-box danger" role="alert">${h(md.error)}</div>` : ""}</div>`,
    foot: `<button type="button" class="btn" data-act="close-modal" data-autofocus>Giữ nguyên</button>${go}`,
  });
}

function autoOnModal(m) {
  const autoItems = m.plan.filter((i) => i.mode === "auto");
  const notify = m.plan.length - autoItems.length;
  const upgrade = autoItems.filter((i) => i.options.length > 1 && (i.upgrade_same || i.upgrade_cross)).length;
  return frame({
    title: "Bật tự đăng ký?",
    body: `<p>Từ lúc bật, bot có thể gửi <strong>lệnh đăng ký thật</strong> mà không hỏi lại:</p>
      <ul class="consequence-list">
        <li>khi thấy ghế trống ở lớp của ${autoItems.length} mục chế độ Tự động;</li>
        <li>khi cổng mở, gửi toàn bộ lịch chính theo thứ tự, <strong>kể cả lần mở cổng đầu tiên</strong>;</li>
        <li>${upgrade} mục đang bật “Tự đổi về lớp chính”: bot được hủy lớp đang giữ để lấy lớp chính; ca khác môn có thể mất cả hai lớp.${m.upgradeLocked ? " Hủy và chuyển lớp đang khóa cứng nên phần này chưa chạy." : ""}</li>
      </ul>
      <p class="muted">${notify ? `${notify} mục Chỉ báo không bị gửi. ` : ""}Tắt lại chỉ cần một lần bấm.</p>`,
    foot: `<button type="button" class="btn" data-act="close-modal" data-autofocus>Để tắt</button><button type="button" class="btn ok" data-act="auto-on-confirm">Bật tự đăng ký</button>`,
  });
}

function lockModal(m) {
  return frame({
    title: "Hủy và chuyển lớp đang khóa",
    body: `<p>${h(m.s.capabilities?.lock_reason || "")}</p>
      <p>Khóa nằm trong code của bot, <strong>không bật được từ giao diện hay Cài đặt</strong>. Nó chỉ mở theo hai nấc trong các bản cập nhật được chủ dự án duyệt: thao tác tay sau khi đối chiếu hợp đồng hủy/chuyển lớp, và đường tự động sau khi có lần hủy và chuyển nhóm thật thành công trong bảng <code>evidence</code>.</p>
      <p>Trong lúc chờ: muốn hủy hay đổi lớp, làm trực tiếp trên tinchi.neu.edu.vn. Bot thấy thay đổi ở lần đồng bộ kế tiếp và chuyển mục liên quan sang Tạm dừng, không tự đăng ký lại.</p>
      <p class="muted">Công tắc “Tự đổi về lớp chính” của từng mục vẫn lưu được, nhưng chưa chạy.</p>`,
    foot: `<button type="button" class="btn primary" data-act="close-modal" data-autofocus>Đã hiểu</button>`,
  });
}

function dl(rows) {
  return `<dl class="kv">${rows.map(([k, v]) => `<dt>${h(k)}</dt><dd>${v}</dd>`).join("")}</dl>`;
}

const flag = (v) => (v === true ? "true" : v === false ? `<span class="opt-note danger">false</span>` : `<span class="muted">không có</span>`);

function gateModal(m) {
  const g = m.s.gate || {};
  const p = g.false_open_probe || {};
  return frame({
    title: "Cổng đăng ký",
    body: `<p>${h(g.reason || "")}</p>
      ${dl([
        ["Trạng thái", h(gateMeta(g).text)],
        ["Đợt", h(g.turn_id ?? "không có")],
        ["Học kỳ của quota", h(g.term_id ? `${g.term_id} · ${g.year_study}` : "không có")],
        ["Học kỳ của kế hoạch", h(semesterLabel(m.s.semester))],
        ["Mở / đóng (theo quota)", h(`${fmtDateTime(g.begin_date)} → ${fmtDateTime(g.end_date)}`)],
        ["Đọc quota lần cuối", ageSpan(null, 10, { quota: true })],
        ...(p.active ? [["Thăm dò mở giả", h(`lần ${p.attempts}/${p.max_attempts}, mục đầu danh sách. Portal: “${p.last_message}”`)]] : []),
      ])}
      <details class="tech-details" data-open-key="gate"><summary>Chi tiết kỹ thuật</summary>${dl([
        ["status", `<span class="mono">${h(g.status)}</span>`],
        ["IdDot", h(g.turn_id ?? "không có")],
        ["RegistAble / IsInsert", `${flag(g.regist_able)} / ${flag(g.is_insert)}`],
        ["IsDelete / IsTranfer", `${flag(g.is_delete)} / ${flag(g.is_transfer)}`],
        ["isChanDSSVDK", flag(g.is_chan_dssvdk)],
      ])}</details>
      <p class="muted">Lệnh ghi chỉ được gửi khi dữ liệu cổng hợp lệ, không cũ quá 10 giây, đúng học kỳ của kế hoạch và không có cờ quyền nào bị tắt.</p>`,
    foot: `<button type="button" class="btn ghost" data-act="info-bot">Chi tiết bot & kết nối</button><span class="sum-spacer"></span>${g.status === "turn_changed" ? `<button type="button" class="btn danger" data-act="gate-ack">Xác nhận đợt ${h(g.turn_id)}</button>` : ""}<button type="button" class="btn primary" data-act="close-modal" data-autofocus>Đóng</button>`,
  });
}

function botModal(m) {
  const hl = m.s.health || {};
  return frame({
    title: "Bot và kết nối",
    body: `${dl([
        ["Trạng thái", `<span class="mono">${h(hl.status)}</span>`],
        ["Nhịp mục tiêu / thực", h(`${fmtNum(hl.target_interval_s, 2)}s / ${hl.actual_interval_s == null ? "dừng" : `${fmtNum(hl.actual_interval_s, 2)}s`}`)],
        ["Request mỗi giây", h(`${fmtNum(hl.req_per_sec, 1)} (trần động ${fmtNum(hl.dynamic_cap_rps, 0)}, trần cứng ${fmtNum(hl.hard_cap_rps, 0)})`)],
        ["Đang bay", h(`${hl.in_flight} / ${hl.max_in_flight}`)],
        ["Độ trễ p50", h(`${hl.p50_ms} ms`)],
        ["403 liên tiếp", h(String(hl.consecutive_403 ?? 0))],
        ["Môn đang canh", h(String(hl.watched_courses ?? 0))],
        ["Kết nối sự kiện (SSE)", h(m.store.conn === "connected" ? "đang nhận" : "mất kết nối, đang nối lại")],
        ["Lỗi gần nhất", h(hl.last_error || "không có")],
      ])}
      <p class="muted">Cổng đóng thì bot nghỉ canh ghế, chỉ hỏi quota mỗi giây và làm mới lớp trong lịch mỗi 30 giây.</p>`,
    foot: `${hl.status === "circuit_open" ? `<button type="button" class="btn danger" data-act="bot-retry">Thử lại</button>` : ""}<button type="button" class="btn primary" data-act="close-modal" data-autofocus>Đóng</button>`,
  });
}

function creditsModal(m) {
  const c = m.s.credits || {};
  const cv = m.creditView;
  const sm = cv.scheduleMeta;
  const reasons = { rows_live: "đọc từ danh sách đã đăng ký", rows_live_empty: "đọc hợp lệ, 0 lớp", registration_closed: "cổng đóng nên chưa đọc được", rows_unavailable: "chưa đọc được" };
  const remaining = c.used != null ? cv.cap - c.used : null;
  const schedLabel = sm.valid
    ? `Đợt 1 (18 TC): từ ${sm.round1Label} · Đợt 2 (25 TC): từ ${sm.round2Label}`
    : "Chưa đặt lịch (đang áp dụng mặc định 18 TC)";
  const capNote = c.cap_source === "registered_over_18"
    ? "25 TC (tự dùng mức 25 vì portal báo đã đăng ký hơn 18 TC)"
    : `${cv.cap} TC`;
  return frame({
    title: "Tín chỉ",
    body: dl([
      ["Đã đăng ký / mức đang áp dụng", h(`${c.used ?? "?"} / ${cv.cap} TC`)],
      ["Trần tín chỉ hiệu lực", h(capNote)],
      ["Còn lại theo mức hiện tại", h(remaining == null ? "không rõ" : `${remaining} TC`)],
      ["Kế hoạch hiện tại", h(`${cv.planned} TC${cv.plannedOver ? ` (vượt mức ${cv.cap})` : ""}`)],
      ["Lịch chuyển 18 → 25 TC", h(schedLabel)],
      ["Đang giữ chỗ cho lệnh chưa rõ", h(`${c.reserved_in_flight ?? 0} TC`)],
      ["Nguồn", h(reasons[c.reason] || c.reason || "")],
    ]) + `<p class="muted">Server dùng cùng mức 18 hoặc 25 tín chỉ theo Lịch đăng ký của học kỳ (hoặc 25 nếu portal báo đã đăng ký quá 18 TC).</p>`,
    foot: `<button type="button" class="btn" data-act="open-credit-schedule">Lịch đăng ký…</button><span class="sum-spacer"></span><button type="button" class="btn primary" data-act="close-modal" data-autofocus>Đóng</button>`,
  });
}

function creditScheduleModal(m, md) {
  const v = validateCreditSchedule(md.round1At, md.round2At);
  const semText = m.s.semester ? semesterLabel(m.s.semester) : "học kỳ hiện tại";
  return frame({
    title: "Lịch đăng ký",
    formSubmit: "credit-schedule",
    body: `<p>Nhập hai mốc ngày giờ theo giờ Việt Nam cho <strong>${h(semText)}</strong>. Từ mốc 1 áp dụng <strong>18 tín chỉ</strong>; đúng mốc 2 chuyển sang <strong>25 tín chỉ</strong>.</p>
      <div class="field-row two">
        <div class="field-col">
          <label class="field-label" for="cs-r1">Bắt đầu đăng ký (18 TC)</label>
          <input id="cs-r1" class="input" type="datetime-local" value="${h(md.round1At || "")}" data-draft data-input="cs-r1" data-change="cs-r1" data-autofocus>
        </div>
        <div class="field-col">
          <label class="field-label" for="cs-r2">Mở mức 25 tín chỉ</label>
          <input id="cs-r2" class="input" type="datetime-local" value="${h(md.round2At || "")}" data-draft data-input="cs-r2" data-change="cs-r2">
        </div>
      </div>
      <div id="cs-preview" class="precheck-box ${v.ok ? "ok" : v.empty ? "neutral" : "danger"}" role="status">
        <strong>${v.ok ? "Tóm tắt áp dụng" : "Chưa lưu được"}</strong>
        <span>${h(v.ok ? v.summary : v.message)}</span>
      </div>`,
    foot: `${md.hasSaved ? `<button type="button" class="btn ghost" data-act="credit-schedule-clear">Xóa lịch</button><span class="sum-spacer"></span>` : ""}<button type="button" class="btn" data-act="close-modal">Hủy</button><button id="cs-save" type="submit" class="btn primary"${v.ok ? "" : " disabled"}>Lưu lịch</button>`,
  });
}

function logoutModal() {
  return frame({
    title: "Đăng xuất?",
    body: `<p>Bot dừng canh và không gửi lệnh nào tới khi bạn đăng nhập lại. Kế hoạch, nhật ký và cài đặt vẫn nằm ở server.</p>`,
    foot: `<button type="button" class="btn" data-act="close-modal" data-autofocus>Ở lại</button><button type="button" class="btn danger-outline" data-act="logout-confirm">Đăng xuất</button>`,
  });
}

function mismatchModal(m) {
  const g = m.s.gate || {};
  const other = `${g.term_id} · ${g.year_study}`;
  return frame({
    title: `Soạn lịch cho ${g.term_id}?`,
    body: `<p>Cổng portal đang mở <strong>${h(other)}</strong>, còn lịch chính thuộc <strong>${h(semesterLabel(m.s.semester))}</strong>. Bot đang khóa mọi lệnh ghi để không gửi nhầm kỳ.</p>
      <ul class="consequence-list">
        <li>Chuyển: ${m.plan.length} mục của ${h(semesterLabel(m.s.semester))} được giữ nguyên nhưng ẩn và không được gửi; lịch chính ${h(other)} bắt đầu trống.</li>
        <li>Giữ nguyên: không cần làm gì. Bot tiếp tục khóa cho tới khi cổng chuyển sang đúng học kỳ.</li>
      </ul>`,
    foot: `<button type="button" class="btn" data-act="close-modal" data-autofocus>Giữ ${h(m.s.semester?.term_id || "")}</button><button type="button" class="btn warn" data-act="ack-mismatch-confirm">Chuyển sang soạn ${h(g.term_id)}</button>`,
  });
}

export function renderModal(m) {
  const md = m.ui.modal;
  if (!md) return "";
  switch (md.kind) {
    case "register": return registerModal(m, md);
    case "drop": return dropModal(m, md);
    case "swap": return swapModal(m, md);
    case "auto-on": return autoOnModal(m);
    case "locks": return lockModal(m);
    case "gate": return gateModal(m);
    case "bot": return botModal(m);
    case "credits": return creditsModal(m);
    case "credit-schedule": return creditScheduleModal(m, md);
    case "logout": return logoutModal();
    case "mismatch": return mismatchModal(m);
    default: return "";
  }
}

export function renderToasts(ui) {
  return ui.toasts
    .map((t) => `<div class="toast ${t.tone}" role="${t.tone === "danger" ? "alert" : "status"}">
      <span class="toast-text">${h(t.text)}</span>
      ${t.action ? `<button type="button" class="btn xs toast-action" data-act="toast-action" data-id="${t.id}">${h(t.action.label)}</button>` : ""}
      <button type="button" class="toast-x" data-act="dismiss-toast" data-id="${t.id}" aria-label="Đóng thông báo">×</button>
    </div>`)
    .join("");
}

export { semesterKeyLabel };
