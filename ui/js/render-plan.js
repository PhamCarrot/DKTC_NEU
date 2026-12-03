import { actionLabel, classGridWarnings, itemStateMeta, outcomeMeta } from "./schedule.js";
import {
  ageSpan,
  canResolvePlanItem,
  classSuffix,
  fmtClock,
  h,
  PARENT_CHILD_REASON,
  registerBlock,
  scheduleText,
  seatMeta,
  semesterKeyLabel,
  shortCid,
} from "./model.js";
import { parentChildNote, registeredWriteButton } from "./render-tabs.js";

const STATE_ORDER = [
  ["lost_seat", "mất cả 2 lớp", "Mất cả 2 lớp"],
  ["unconfirmed", "chưa rõ", "Chưa xác nhận"],
  ["stopped", "dừng", "Đã dừng"],
  ["paused", "tạm dừng", "Tạm dừng"],
  ["waiting", "chờ", "Đang chờ"],
  ["held", "giữ DP", "Đang giữ dự phòng"],
  ["done", "xong", "Hoàn thành"],
];

function optName(item, o) {
  const primary = item.options[0];
  return o.course_id === primary?.course_id ? classSuffix(o.class_id) : `${o.course_name} ${classSuffix(o.class_id)}`;
}

function optChip(m, item, o) {
  const cls = m.classById.get(o.class_id);
  const sm = seatMeta(cls);
  const held = item.held_class_id === o.class_id;
  const stopped = !!o.stopped_reason;
  const conflict = (o.conflicts || []).length > 0 || (cls && !cls.parse_ok);
  const rank = o.rank === 0 ? "Chính" : `DP${o.rank}`;
  let status;
  if (held) status = `<span class="opt-state">đang giữ</span>`;
  else if (stopped) status = `<span class="opt-state">dừng</span>`;
  else if (m.regSet.has(o.class_id)) status = `<span class="opt-state">đã ĐK</span>`;
  else status = `<span class="seat seat-${sm.tone}">${h(sm.short)}</span>${ageSpan(null, null, { hideFresh: true, cid: o.class_id, watched: true })}`;
  const tips = [`${rank}: ${o.course_name} · ${o.class_id}`, scheduleText(cls), sm.title];
  if (cls?.is_parent_child) tips.push(PARENT_CHILD_REASON);
  if (stopped) tips.push(`Dừng: ${o.stopped_reason}`);
  for (const c of o.conflicts || []) tips.push(c.label || "Trùng lịch");
  if (cls) for (const msg of classGridWarnings(cls)) tips.push(msg);
  const cls2 = ["opt-chip"];
  if (held) cls2.push("held");
  if (stopped) cls2.push("stopped");
  if (conflict && !held) cls2.push("conflict");
  if (o.rank === 0) cls2.push("primary");
  return `<span class="${cls2.join(" ")}" title="${h(tips.filter(Boolean).join("\n"))}"><span class="opt-rank">${rank}</span><span class="opt-name">${h(optName(item, o))}</span>${status}</span>`;
}

const PROBLEM_STATES = new Set(["unconfirmed", "stopped", "paused", "lost_seat"]);

function reasonLine(m, item, expanded = false) {
  const la = item.last_attempt;
  const ctx = `mục #${item.position + 1} ${item.options[0]?.course_name || ""}`.trim();
  const btn = (act, label, tone = "") => `<button type="button" class="btn xs ${tone}" data-act="${act}" data-item="${h(item.id)}" aria-label="${h(`${label} ${ctx}`)}">${label}</button>`;
  switch (item.state) {
    case "unconfirmed": {
      if (item.requires_attempt_resolution) {
        return `<div class="plan-reason warn" data-act="noop" draggable="false"><span>Lệnh cũ thiếu chương trình học. Kiểm tra trên cổng NEU rồi xác nhận từng lệnh trong Nhật ký gửi.</span><span class="reason-actions"><button type="button" class="btn xs" data-act="tab" data-tab="log" data-item="${h(item.id)}" aria-label="${h(`Xem Nhật ký ${ctx}`)}">Xem Nhật ký</button></span></div>`;
      }
      const turn = String(m.s.gate?.turn_id ?? "");
      const turnMismatch = (item.pending_unconfirmed_turns ?? [la?.turn_id]).some((t) => t && String(t) !== turn);
      const canResolve = canResolvePlanItem(item, m.s.gate);
      const msg = turnMismatch && item.stop_reason
        ? h(item.stop_reason)
        : `Đừng đăng ký lại: lệnh ${h(actionLabel(la?.action).toLowerCase())} <span class="mono">${h(shortCid(la?.class_id))}</span> có thể đã thành công. Mục khóa tới khi đối soát xong.`;
      const actions = `${btn("sync-registered", "Đồng bộ kiểm tra")}${canResolve ? btn("resolve-unconfirmed", "Mở khóa (đã kiểm)") : ""}`;
      return `<div class="plan-reason warn" data-act="noop" draggable="false"><span title="${h(la?.reason || item.stop_reason || "")}">${msg}</span><span class="reason-actions">${actions}</span></div>`;
    }
    case "stopped":
      return `<div class="plan-reason danger" data-act="noop" draggable="false"><span title="${h(item.stop_reason || "")}">${h(item.stop_reason || "Đã dừng, cần bạn xem.")}</span>${btn("resume-item", "Tiếp tục canh")}</div>`;
    case "paused":
      return `<div class="plan-reason neutral" data-act="noop" draggable="false"><span title="${h(item.stop_reason || "")}">${h(item.stop_reason || "Tạm dừng.")}</span>${btn("resume-item", "Tiếp tục canh")}</div>`;
    case "lost_seat":
      return `<div class="plan-reason danger strong" data-act="noop" draggable="false"><span title="${h(item.stop_reason || "")}">${h(item.stop_reason || "Mất cả hai lớp khi đổi lớp.")}</span><span class="reason-actions">${btn("pick-for-item", "Tìm lớp khác cùng ca")}${btn("resume-item", "Tiếp tục canh", "primary")}</span></div>`;
    case "held": {
      const p = item.options[0];
      const pc = p && m.classById.get(p.class_id);
      const wantsUpgrade = p && (item.upgrade_same || item.upgrade_cross);
      if (expanded && pc && pc.empty > 0) {
        if (m.destructiveAllLocked) {
          return `<div class="plan-reason neutral" data-act="noop" draggable="false"><span>Lớp chính đang còn ${pc.empty} ghế. Đổi sang lớp chính trực tiếp trên portal nếu cần.</span></div>`;
        }
        if (wantsUpgrade && m.upgradeLocked) {
          return `<div class="plan-reason neutral" data-act="noop" draggable="false"><span title="${h(m.s.capabilities?.lock_reason || "Hủy và chuyển lớp đang khóa cứng trong code.")}">Lớp chính đang còn ${pc.empty} ghế. Tự đổi về chưa chạy (hủy/chuyển còn khóa); đổi tay trên portal nếu cần.</span></div>`;
        }
      }
      return "";
    }
    default:
      if (expanded && la && (la.outcome === "blocked" || la.outcome === "rejected")) {
        return `<div class="plan-reason muted" data-act="noop" draggable="false"><span title="${h(la.reason || "")}">${h(outcomeMeta(la.outcome).label)} lần gần nhất: ${h(la.reason || "")}</span></div>`;
      }
      return "";
  }
}

function optionRow(m, item, o, idx) {
  const cls = m.classById.get(o.class_id);
  const sm = seatMeta(cls);
  const held = item.held_class_id === o.class_id;
  const n = item.options.length;
  const locked = item.state === "unconfirmed";
  const rank = o.rank === 0 ? "Chính" : `DP${o.rank}`;
  const notes = [];
  if (cls?.is_parent_child) notes.push(parentChildNote(cls));
  if (o.stopped_reason) notes.push(`<span class="opt-note danger" title="${h(o.stopped_reason)}">Dừng: ${h(o.stopped_reason)}</span>`);
  for (const c of o.conflicts || []) notes.push(`<span class="opt-note warn">${h(c.label || "Trùng lịch")}</span>`);
  if (cls && !cls.parse_ok) notes.push(`<span class="opt-note warn">Lịch không đọc được</span>`);
  else if (cls) {
    for (const msg of classGridWarnings(cls)) {
      notes.push(`<span class="opt-note warn" title="${h(msg)}">${h(msg)}</span>`);
    }
  }
  const writeBlock = cls ? registerBlock(m, cls) : null;
  const canReg = !held && !m.regSet.has(o.class_id) && cls;
  const regBtn = canReg
    ? `<button type="button" class="btn xs" data-act="register" data-class="${h(o.class_id)}" data-item="${h(item.id)}" aria-label="ĐK ngay ${h(o.class_id)}"${writeBlock ? ` disabled title="${h(writeBlock)}"` : ` title="Hỏi server trước rồi mới gửi"`}>ĐK ngay</button>`
    : "";
  const dis = (cond, why) => (cond ? ` disabled title="${h(why)}"` : "");
  return `
    <div class="opt-row${held ? " held" : ""}${o.stopped_reason ? " stopped" : ""}">
      <span class="opt-rank">${rank}${held ? `<span class="opt-held">đang giữ</span>` : ""}</span>
      <span class="opt-main" title="${h(`${o.class_id} · ${o.course_name}\n${scheduleText(cls)}${cls?.professor ? ` · ${cls.professor}` : ""}`)}">
        <span class="opt-line1"><span class="mono">${h(shortCid(o.class_id))}</span>${o.course_id !== item.options[0].course_id ? ` <span class="opt-course">${h(o.course_name)}</span>` : ""} <span class="opt-sched">${h(scheduleText(cls))}</span></span>
        ${notes.length ? `<span class="opt-notes">${notes.join("")}</span>` : ""}
      </span>
      <span class="opt-seat"><span class="seat seat-${sm.tone}" title="${h(sm.title)}">${h(sm.long)}</span>${ageSpan(null, null, { cid: o.class_id, hideFresh: true, watched: true })}</span>
      <span class="opt-tools">
        <button type="button" class="rank-btn" data-act="opt-up" data-item="${h(item.id)}" data-idx="${idx}" aria-label="Đưa ${h(o.class_id)} lên hạng trên"${dis(idx === 0 || locked, idx === 0 ? "Đã ở hạng cao nhất" : "Mục đang khóa")}>↑</button>
        <button type="button" class="rank-btn" data-act="opt-down" data-item="${h(item.id)}" data-idx="${idx}" aria-label="Đưa ${h(o.class_id)} xuống hạng dưới"${dis(idx === n - 1 || locked, idx === n - 1 ? "Đã ở hạng thấp nhất" : "Mục đang khóa")}>↓</button>
        ${idx > 0 ? `<button type="button" class="rank-btn" data-act="opt-remove" data-item="${h(item.id)}" data-idx="${idx}" aria-label="Gỡ dự phòng ${h(o.class_id)}"${dis(held || locked, held ? "Đang giữ lớp này trên portal, không gỡ được" : "Mục đang khóa")}>×</button>` : `<span class="rank-btn-spacer"></span>`}
        <span class="action-divider" aria-hidden="true"></span>
        ${regBtn}
      </span>
    </div>`;
}

function expandedHtml(m, item) {
  const locked = item.state === "unconfirmed";
  const backups = item.options.slice(1);
  const hasCross = backups.some((o) => o.course_id !== item.options[0].course_id);
  const heldCls = item.held_class_id ? m.classById.get(item.held_class_id) : null;
  const lockNote = m.upgradeLocked
    ? `<span class="lock-note" title="${h(m.s.capabilities?.lock_reason || "Hủy và chuyển lớp đang khóa cứng trong code.")}">chưa chạy: hủy/chuyển lớp đang khóa</span>`
    : "";
  const upgrade = m.destructiveAllLocked
    ? backups.length
      ? ""
      : `<span class="muted">Chưa có dự phòng.</span>`
    : backups.length
      ? `<label class="upgrade-flag"><input type="checkbox" data-change="upgrade-same" data-item="${h(item.id)}"${item.upgrade_same ? " checked" : ""}${locked ? " disabled" : ""}> Tự đổi về chính: cùng môn</label>
         ${hasCross ? `<label class="upgrade-flag danger-flag" title="Bot hủy lớp đang giữ rồi đăng ký lớp chính. Có thể mất cả hai lớp."><input type="checkbox" data-change="upgrade-cross" data-item="${h(item.id)}"${item.upgrade_cross ? " checked" : ""}${locked ? " disabled" : ""}> khác môn (có thể mất cả 2)</label>` : ""}
         ${lockNote}`
      : `<span class="muted">Chưa có dự phòng.</span>`;

  const real = [];
  if (heldCls && !m.destructiveAllLocked) {
    real.push(registeredWriteButton(m, "swap", heldCls, "Đổi lớp…", "Đổi lớp (khóa)", item.id));
    real.push(registeredWriteButton(m, "drop", heldCls, "Hủy lớp đang giữ…", "Hủy lớp (khóa)", item.id));
  }
  return `
  ${reasonLine(m, item, true)}
  <div class="plan-expand" data-act="noop" draggable="false">
    <div class="opt-table">${item.options.map((o, i) => optionRow(m, item, o, i)).join("")}</div>
    <div class="plan-controls">
      <div class="seg-toggle" role="group" aria-label="Chế độ của mục">
        <button type="button" class="${item.mode === "auto" ? "active" : ""}" data-act="set-mode" data-mode="auto" data-item="${h(item.id)}" aria-pressed="${item.mode === "auto"}"${locked ? " disabled" : ""}>Tự động</button>
        <button type="button" class="${item.mode === "notify" ? "active" : ""}" data-act="set-mode" data-mode="notify" data-item="${h(item.id)}" aria-pressed="${item.mode === "notify"}"${locked ? " disabled" : ""}>Chỉ báo</button>
      </div>
      ${upgrade}
    </div>
    <div class="plan-actions">
      <div class="action-group plan">
        <span class="group-label">Kế hoạch</span>
        <button type="button" class="btn xs" data-act="add-backup" data-item="${h(item.id)}"${locked ? " disabled" : ""}>+ Dự phòng</button>
        <button type="button" class="btn xs" data-act="pick-for-item" data-item="${h(item.id)}">Lớp khác cùng ca</button>
        <button type="button" class="btn xs ghost${m.ui.armedDelete === item.id ? " armed" : ""}" data-act="delete-item" data-item="${h(item.id)}"${locked ? " disabled" : ""}>${m.ui.armedDelete === item.id ? "Bấm lần nữa để gỡ" : "Gỡ khỏi lịch"}</button>
      </div>
      ${real.length ? `<div class="action-group real"><span class="group-label">Gửi thật</span>${real.join("")}</div>` : ""}
    </div>
  </div>`;
}

const CALM_STATES = new Set(["waiting", "done", "paused"]);
const ATTENTION_STATES = new Set(["lost_seat", "unconfirmed", "stopped"]);

function isRedundantOutcome(item, la) {
  if (!la || la.outcome == null) return false;
  switch (item.state) {
    case "done":
    case "held":
      return la.outcome === "verified";
    case "unconfirmed":
      return la.outcome === "unconfirmed";
    case "lost_seat":
      return la.outcome === "rejected";
    case "stopped":
      return la.outcome === "blocked" || la.outcome === "rejected";
    default:
      return false;
  }
}

function rowHtml(m, item, count) {
  const meta = itemStateMeta(item);
  const sel = m.ui.selectedItemId === item.id;
  const la = item.last_attempt;
  const om = la && !isRedundantOutcome(item, la) ? outcomeMeta(la.outcome) : null;
  const pos = item.position + 1;
  const primary = item.options[0];
  const confs = primary?.conflicts || [];
  const confRefs = [...new Set(confs.map((c) => {
    if (c.with_position != null) return `#${c.with_position + 1}`;
    const ref = c.with_class_id && m.itemOf(c.with_class_id);
    return ref ? `#${ref.item.position + 1}` : "lớp đã ĐK";
  }))];
  const confBadge = confs.length
    ? `<span class="badge conflict" title="${h(confs.map((c) => c.label || "Trùng lịch").join("\n"))}">trùng ${h(confRefs.join(", "))}</span>`
    : "";
  const stateHtml = CALM_STATES.has(item.state)
    ? `<span class="state-plain st-${item.state}">${h(meta.label)}</span>`
    : `<span class="badge ${meta.cls}">${h(meta.label)}</span>`;
  const panelId = `plan-panel-${item.id}`;
  const chain = !sel && !PROBLEM_STATES.has(item.state)
    ? `<span class="opt-chain">${item.options.map((o) => optChip(m, item, o)).join(`<span class="opt-sep" aria-hidden="true">›</span>`)}</span>`
    : "";
  return `
  <div class="plan-row state-${item.state}${sel ? " is-selected" : ""}" data-item="${h(item.id)}" draggable="true">
    <div class="plan-head">
      <button type="button" class="plan-toggle" data-act="select-item" data-item="${h(item.id)}" aria-expanded="${sel}" aria-controls="${h(panelId)}"
        aria-label="Mục #${pos}: ${h(primary?.course_name || "")}, ${h(meta.label)}">
      <span class="plan-top">
        <span class="rank-num" title="Thứ tự gửi. Kéo hàng để đổi, hoặc Alt+↑/↓">#${pos}</span>
        ${stateHtml}
        <span class="plan-course" title="${h(`${primary?.course_name || ""} · ${primary?.class_id || ""}`)}">${h(primary?.course_name || "")}</span>
        ${sel ? `<span class="type-tag" title="Loại đăng ký">${h(primary?.regist_type || "")}</span>` : ""}
        ${item.mode === "notify" ? `<span class="badge mode-notify" title="Bot canh và báo, không gửi lệnh cho mục này">Chỉ báo</span>` : ""}
        ${confBadge}
        <span class="sum-spacer"></span>
        ${om ? `<span class="badge ${om.cls}" data-outcome="${h(om.code)}" title="${h(`Lần gửi gần nhất: ${om.label}${la.reason ? `: ${la.reason}` : ""}`)}">${h(om.label)}</span>` : ""}
      </span>
      ${chain}
      </button>
        ${sel ? `<span class="rank-arrows">
          <button type="button" class="rank-btn" data-act="move-up" data-item="${h(item.id)}" aria-label="Đưa mục #${pos} lên"${pos === 1 ? " disabled" : ""}>↑</button>
          <button type="button" class="rank-btn" data-act="move-down" data-item="${h(item.id)}" aria-label="Đưa mục #${pos} xuống"${pos === count ? " disabled" : ""}>↓</button>
        </span>` : ""}
    </div>
    ${sel
      ? `<div class="plan-panel" id="${h(panelId)}">${expandedHtml(m, item)}</div>`
      : `${PROBLEM_STATES.has(item.state) ? reasonLine(m, item) : ""}<div class="plan-panel" id="${h(panelId)}" hidden></div>`}
  </div>`;
}

export function renderPlan(m) {
  const { s } = m;
  const items = m.plan;
  const counts = new Map();
  for (const it of items) counts.set(it.state, (counts.get(it.state) || 0) + 1);
  const notify = items.filter((i) => i.mode === "notify").length;
  const cv = m.creditView;

  let latest = 0;
  for (const cid of m.watched) {
    const cls = m.classById.get(cid);
    if (cls?.updated_at && cls.empty != null) latest = Math.max(latest, cls.updated_at);
  }

  const summary = STATE_ORDER.filter(([st]) => counts.get(st))
    .map(([st, label, long]) => `<button type="button" class="sum-chip ${ATTENTION_STATES.has(st) ? `st-${st}` : "is-calm"}" data-act="jump-state" data-state="${st}" title="${h(long)}: ${counts.get(st)} mục. Bấm để tới mục đầu tiên.">${counts.get(st)} ${label}</button>`)
    .join("");

  const probe = s.gate?.false_open_probe;
  const banners = [];
  if (cv.overCap) {
    banners.push(`<div class="credit-warn-bar ${cv.usedOver ? "danger" : "warn"}" role="status">
      <span title="${h(cv.warningText)}">${h(cv.warningText)}</span>
      <button type="button" class="btn xs ghost" data-act="open-credit-schedule">${cv.scheduleMeta.valid ? "Sửa lịch" : "Đặt lịch…"}</button>
    </div>`);
  }
  if (s.gate?.status === "open" && probe?.active) {
    banners.push(`<div class="probe-banner" role="status">
      <span>Quota báo mở nhưng loạt đầu bị từ chối bằng thông điệp lạ. Chưa lớp nào bị dừng; bot gửi lại riêng mục #1 mỗi giây (lần ${probe.attempts}/${probe.max_attempts}). Portal trả: “${h(probe.last_message || "")}”</span>
    </div>`);
  }
  if (!s.settings?.auto_register_enabled && ["open", "not_open_yet"].includes(s.gate?.status)) {
    banners.push(`<div class="plain-banner" role="status"><span>Tự đăng ký đang TẮT: bot chỉ canh và báo, không tự gửi lệnh nào.</span>${m.readOnly ? "" : `<button type="button" class="btn xs" data-act="toggle-auto">Bật…</button>`}</div>`);
  }
  for (const o of s.plan_other_semesters || []) {
    banners.push(`<div class="plain-banner" role="note"><span>${o.item_count} mục của ${h(semesterKeyLabel(o.semester_key))} được giữ nguyên nhưng đang ẩn và không được gửi.</span></div>`);
  }

  const latestAttempt = (s.recent_attempts || [])[0];
  const foot = latestAttempt
    ? (() => {
        const om = outcomeMeta(latestAttempt.outcome);
        return `<button type="button" class="plan-foot" data-act="tab" data-tab="log" title="Mở nhật ký gửi">
          <span class="muted">Lần gửi mới nhất</span>
          <span class="mono">${h(fmtClock(latestAttempt.fired_at || latestAttempt.intent_at))}</span>
          <span>${h(actionLabel(latestAttempt.action))} <span class="mono">${h(shortCid(latestAttempt.class_id))}</span></span>
          <span class="badge ${om.cls}" data-outcome="${h(om.code)}">${h(om.label)}</span>
          <span class="plan-foot-msg"${latestAttempt.reason ? ` title="${h(latestAttempt.reason)}"` : ""}>${h(latestAttempt.reason || "")}</span>
        </button>`;
      })()
    : "";

  const list = items.length
    ? items.map((it) => rowHtml(m, it, items.length)).join("")
    : `<div class="plan-empty">
        <strong>Lịch chính đang trống</strong>
        <p>Bấm một ô trên lưới tuần để xem các lớp học vào ca đó, rồi chọn “Đặt làm mục mới”. Thứ tự các mục ở đây là thứ tự bot gửi khi cổng mở; mỗi mục có thể kèm lớp dự phòng.</p>
        <button type="button" class="btn" data-act="open-picker-all">Tìm lớp theo tên</button>
      </div>`;

  return `
  <div class="pane-bar">
    <div class="pane-bar-group">
      <h2 class="pane-title">Lịch chính</h2>
      <span class="muted" title="Thứ tự các mục là thứ tự bot gửi khi cổng mở. Kéo hàng hoặc Alt+↑/↓ để đổi.${notify ? ` ${notify} mục chỉ báo.` : ""}">${items.length} mục${latest ? ` · ghế ${ageSpan(latest, null, { latest: true })}` : ""}</span>
    </div>
    <div class="pane-bar-group">
      <button type="button" class="btn xs" data-act="sync-registered"${m.ui.busy.has("sync") ? " disabled" : ""}>${m.ui.busy.has("sync") ? "Đang đồng bộ…" : "Đồng bộ"}</button>
      <button type="button" class="btn xs primary" data-act="open-picker-all">Thêm mục</button>
    </div>
  </div>
  <div class="plan-subbar">
    <button type="button" class="credit-bar-btn${cv.overCap ? " over" : ""}" data-act="info-credits" title="Bấm để xem chi tiết tín chỉ và lịch chuyển 18 → 25">${h(cv.summaryText)}</button>
    ${items.length ? `<div class="plan-summary" aria-label="Số mục theo trạng thái">${summary}</div>` : ""}
  </div>
  ${banners.join("")}
  <div class="plan-list" data-scroll-key="plan">${list}</div>
  ${foot}`;
}
