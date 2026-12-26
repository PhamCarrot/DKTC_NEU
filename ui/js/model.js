/**
 * Derived view model: built once per render pass from the store. Pure functions only; nothing here
 * talks to the API or touches the DOM.
 */

import {
  classGridWarnings,
  classesOverlap,
  dayLabel,
  escHtml,
  formatPeriodsCompact,
  formatTimeMs,
  formatWeeksCompact,
  gdtcShiftForSlot,
  periodTimeRange,
  slotOutOfRange,
} from "./schedule.js";
import { serverNow } from "./store.js";

export const DEFAULT_ROUND1_CAP = 18;
export const DEFAULT_ROUND2_CAP = 25;

export function parseVnDateTime(localStr) {
  const s = String(localStr || "").trim();
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(s)) return null;
  const ms = Date.parse(`${s}:00+07:00`);
  return Number.isFinite(ms) ? ms / 1000 : null;
}

export function fmtVnDateTime(localStr) {
  const m = String(localStr || "").trim().match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/);
  if (!m) return String(localStr || "");
  return `${m[4]}:${m[5]} ngày ${m[3]}/${m[2]}`;
}

export function creditScheduleMeta(s, nowSec = serverNow()) {
  const schedule = s?.credits?.schedule || null;
  const r1At = schedule?.round1_at || schedule?.round1At || null;
  const r2At = schedule?.round2_at || schedule?.round2At || null;
  const round1Ts = r1At ? parseVnDateTime(r1At) : null;
  const round2Ts = r2At ? parseVnDateTime(r2At) : null;
  const valid = round1Ts != null && round2Ts != null && round2Ts > round1Ts;
  if (!valid) {
    return {
      valid: false,
      activeCap: DEFAULT_ROUND1_CAP,
      round1Cap: DEFAULT_ROUND1_CAP,
      round2Cap: DEFAULT_ROUND2_CAP,
      schedule: null,
      round1Ts: null,
      round2Ts: null,
      phase: "default",
      round1Label: null,
      round2Label: null,
    };
  }
  const inRound2 = nowSec >= round2Ts;
  const inRound1 = nowSec >= round1Ts && !inRound2;
  return {
    valid: true,
    activeCap: inRound2 ? DEFAULT_ROUND2_CAP : DEFAULT_ROUND1_CAP,
    round1Cap: DEFAULT_ROUND1_CAP,
    round2Cap: DEFAULT_ROUND2_CAP,
    schedule: { round1At: r1At, round2At: r2At },
    round1Ts,
    round2Ts,
    phase: inRound2 ? "round2" : inRound1 ? "round1" : "before_round1",
    round1Label: fmtVnDateTime(r1At),
    round2Label: fmtVnDateTime(r2At),
  };
}

export function buildCreditView(s) {
  const semKey = s?.semester?.semester_key || null;
  const scheduleMeta = creditScheduleMeta(s);
  const c = s?.credits || {};
  const used = c.used ?? null;
  const planned = Number(c.planned_total) || 0;
  const serverCap = c.cap ?? null;
  const cap = serverCap != null && (serverCap === DEFAULT_ROUND2_CAP || c.cap_source === "registered_over_18" || !scheduleMeta.valid)
    ? serverCap
    : used != null && used > DEFAULT_ROUND1_CAP
      ? DEFAULT_ROUND2_CAP
      : scheduleMeta.activeCap;
  const usedOver = used != null && used > cap;
  const plannedOver = planned > cap;
  const overCap = usedOver || plannedOver;
  const parts = [used != null ? `${used}/${cap} TC` : `Kế hoạch ${planned}/${cap} TC`];
  if (used != null && planned !== used) parts.push(`lịch ${planned}`);
  if (scheduleMeta.valid && scheduleMeta.phase !== "round2" && !overCap) {
    parts.push(`25 TC từ ${scheduleMeta.round2Label}`);
  }
  let warningText = "";
  if (overCap) {
    const subj = usedOver ? `Đã ĐK ${used}` : `Lịch ${planned}`;
    if (cap === DEFAULT_ROUND1_CAP && scheduleMeta.valid) {
      warningText = `${subj} vượt mức ${DEFAULT_ROUND1_CAP} TC đợt 1 · mở ${DEFAULT_ROUND2_CAP} TC lúc ${scheduleMeta.round2Label}.`;
    } else if (cap === DEFAULT_ROUND1_CAP) {
      warningText = `${subj} vượt mức ${DEFAULT_ROUND1_CAP} TC · đặt lịch nếu có đợt ${DEFAULT_ROUND2_CAP} TC.`;
    } else {
      warningText = `${subj} vượt mức ${DEFAULT_ROUND2_CAP} TC đợt 2.`;
    }
  }
  return {
    semKey,
    used,
    planned,
    cap,
    serverCap: c.cap ?? null,
    usedOver,
    plannedOver,
    overCap,
    summaryText: parts.join(" · "),
    warningText,
    scheduleMeta,
  };
}

export function validateCreditSchedule(round1At, round2At) {
  const r1Str = String(round1At || "").trim();
  const r2Str = String(round2At || "").trim();
  if (!r1Str || !r2Str) {
    return { ok: false, empty: true, message: "Nhập đủ hai mốc ngày giờ theo giờ Việt Nam." };
  }
  const r1 = parseVnDateTime(r1Str);
  const r2 = parseVnDateTime(r2Str);
  if (r1 == null || r2 == null) {
    return { ok: false, empty: false, message: "Mốc ngày giờ chưa hợp lệ." };
  }
  if (r2 <= r1) {
    return { ok: false, empty: false, message: "Mốc mở mức 25 tín chỉ phải sau mốc bắt đầu đăng ký." };
  }
  return {
    ok: true,
    empty: false,
    round1Ts: r1,
    round2Ts: r2,
    summary: `Đợt 1 (18 TC): từ ${fmtVnDateTime(r1Str)} đến trước ${fmtVnDateTime(r2Str)}. Đợt 2 (25 TC): từ ${fmtVnDateTime(r2Str)}.`,
  };
}

export const h = escHtml;
export { formatTimeMs };

export function canResolvePlanItem(item, gate) {
  if (item.state !== "unconfirmed" || item.requires_attempt_resolution) return false;
  if (!gate) return !!item.can_resolve_unconfirmed;
  if (gate.status !== "open") return true;
  if (item.pending_unconfirmed_turns != null) {
    return !item.pending_unconfirmed_turns.some((turn) => String(turn) === String(gate.turn_id));
  }
  const origin = item.last_attempt?.turn_id;
  return item.can_resolve_unconfirmed ?? (!!origin && !!gate.turn_id && String(origin) !== String(gate.turn_id));
}

export function attemptResolutionButtons(id) {
  const button = (resolution, label) => `<button type="button" class="btn xs" data-act="resolve-attempt" data-id="${h(id)}" data-resolution="${resolution}">${label}</button>`;
  return button("applied", "Đã kiểm: có hiệu lực") + button("not_applied", "Đã kiểm: không hiệu lực");
}

export function fmtNum(n, digits = 1) {
  if (n == null || Number.isNaN(Number(n))) return "?";
  return Number(n).toLocaleString("vi-VN", { minimumFractionDigits: 0, maximumFractionDigits: digits });
}

export function fmtAge(sec) {
  if (sec == null || !Number.isFinite(sec)) return "?";
  const s = Math.max(0, sec);
  if (s < 10) return `${fmtNum(s, 1)}s`;
  if (s < 60) return `${Math.round(s)}s`;
  if (s < 3600) return `${Math.floor(s / 60)} phút`;
  return `${Math.floor(s / 3600)} giờ`;
}

export function fmtClock(ts) {
  if (ts == null) return "chưa có";
  const d = new Date(ts * 1000);
  return [d.getHours(), d.getMinutes(), d.getSeconds()].map((x) => String(x).padStart(2, "0")).join(":");
}

export function fmtDateTime(iso) {
  if (!iso) return "chưa có";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const dd = String(d.getDate()).padStart(2, "0");
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  return `${dd}/${mm} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

/** "CNTT1152(226)_01" -> "CNTT1152_01" for tight spots; full id stays in tables and titles. */
export function shortCid(cid) {
  return String(cid || "").replace(/\(\d+\)/, "");
}

export function classSuffix(cid) {
  const m = String(cid || "").match(/_([^_]+)$/);
  return m ? `_${m[1]}` : String(cid || "");
}

export function slotText(slot, cls = null) {
  const gdtc = cls ? gdtcShiftForSlot(cls, slot) : null;
  let periodPart;
  if (gdtc?.known) {
    periodPart = `Ca ${gdtc.shift} GDTC (${gdtc.start}–${gdtc.end} · ${formatPeriodsCompact(slot.periods)})`;
  } else if (gdtc && !gdtc.known) {
    periodPart = `${formatPeriodsCompact(slot.periods)} (ca GDTC chưa rõ)`;
  } else if (slotOutOfRange(slot)) {
    periodPart = `${formatPeriodsCompact(slot.periods)} (ngoài khung 1–9)`;
  } else {
    const range = periodTimeRange(slot.periods);
    periodPart = range ? `${formatPeriodsCompact(slot.periods)} (${range})` : formatPeriodsCompact(slot.periods);
  }
  return `${dayLabel(slot.day)} · ${periodPart} · ${formatWeeksCompact(slot.weeks)} · ${slot.room}`;
}

export function scheduleText(cls) {
  if (!cls) return "";
  if (!cls.parse_ok) return `Không đọc được: “${cls.schedule_raw}”`;
  if (!(cls.slots || []).length) return "Không có giờ học cố định";
  return (cls.slots || []).map((s) => slotText(s, cls)).join("; ");
}

export function semesterLabel(sem) {
  if (!sem) return "Chưa chọn học kỳ";
  return `${sem.term_id} · ${sem.year_study}`;
}

export function semesterKeyLabel(key) {
  const [year, term] = String(key || "").split("|");
  return term ? `${term} · ${year}` : key;
}

// --- Age / staleness -----------------------------------------------------------

export function ageText(ts, staleAfter) {
  if (ts == null) return { text: "chưa đọc", stale: true };
  const age = serverNow() - ts;
  const stale = staleAfter != null && age > staleAfter;
  return { text: stale ? `cũ ${fmtAge(age)}` : fmtAge(age), stale };
}

/**
 * Live age label. The markup carries no time-dependent values (only the class id, or "latest"),
 * so region HTML stays identical between seat heartbeats and is not re-patched under the pointer.
 * The app's ticker fills text, `stale` and `hidden` from the store right after every patch and each second.
 * `hideFresh` keeps dense rows quiet until a sample is actually old.
 */
export function ageSpan(ts, staleBase, { hideFresh = false, prefix = "", cid = null, latest = false, quota = false, watched = false } = {}) {
  const attrs = [
    `class="age"`,
    cid ? `data-cid="${h(cid)}"` : quota ? "data-quota" : latest ? "data-latest" : `data-age-ts="${h(ts ?? "")}"`,
    watched ? "data-watched" : `data-stale-base="${h(staleBase ?? "")}"`,
    hideFresh ? "data-hide-fresh hidden" : "",
    prefix ? `data-prefix="${h(prefix)}"` : "",
  ].filter(Boolean);
  return `<span ${attrs.join(" ")}></span>`;
}

// --- Status metas --------------------------------------------------------------

export function seatMeta(cls) {
  if (!cls) return { tone: "unknown", short: "?", long: "Không rõ", title: "Không có dữ liệu lớp" };
  const max = cls.max ?? "?";
  if (cls.empty == null) {
    return { tone: "unknown", short: `?/${max}`, long: `Không rõ ghế/${max}`, title: "Không đọc được số ghế. Không có nghĩa là lớp đầy." };
  }
  if (cls.empty <= 0) return { tone: "full", short: `0/${max}`, long: `Đầy 0/${max}`, title: `Hết ghế (sĩ số tối đa ${max})` };
  return { tone: "ok", short: `${cls.empty}/${max}`, long: `Còn ${cls.empty}/${max}`, title: `${cls.empty} ghế trống, sĩ số tối đa ${max}` };
}

export function gateMeta(g) {
  const probe = g?.false_open_probe;
  if (!g) return { tone: "neutral", text: "Chưa rõ cổng" };
  if (g.status === "open" && probe?.active) {
    return { tone: "warn", text: `Cổng mở? · thăm dò ${probe.attempts}/${probe.max_attempts}` };
  }
  switch (g.status) {
    case "open":
      return { tone: "ok", text: `Cổng mở · đợt ${g.turn_id}` };
    case "closed":
      return { tone: "neutral", text: "Cổng đóng" };
    case "not_open_yet":
      return { tone: "warn", text: `Đợt ${g.turn_id} · chưa mở` };
    case "unknown":
      return { tone: "warn", text: "Không đọc được cổng" };
    case "semester_mismatch":
      return { tone: "danger", text: `Lệch học kỳ · cổng ${g.term_id}` };
    case "turn_changed": {
      const d = g.change_details || {};
      return { tone: "danger", text: `Đổi đợt ${d.from_turn ?? d.previous_turn_id ?? "?"}→${d.to_turn ?? d.observed_turn_id ?? g.turn_id}` };
    }
    default:
      return { tone: "neutral", text: `Cổng: ${g.status}` };
  }
}

export function healthMeta(hl, conn) {
  if (conn !== "connected") return { tone: "danger", text: "Mất kết nối · đang nối lại" };
  if (!hl) return { tone: "neutral", text: "Bot: chưa rõ" };
  switch (hl.status) {
    case "watching":
      return { tone: "ok", text: `Canh ${fmtNum(hl.actual_interval_s, 2)}s · ${fmtNum(hl.req_per_sec, 1)}/${fmtNum(hl.dynamic_cap_rps, 0)} req/s` };
    case "idle_closed":
      return { tone: "neutral", text: "Nghỉ canh ghế · hỏi quota 1s" };
    case "throttled":
      return { tone: "warn", text: `Giãn nhịp ${fmtNum(hl.actual_interval_s, 1)}s · trần ${fmtNum(hl.dynamic_cap_rps, 0)}/${fmtNum(hl.hard_cap_rps, 0)}` };
    case "circuit_open":
      return { tone: "danger", text: `Ngắt mạch · 403 × ${hl.consecutive_403}` };
    case "auth_locked":
      return { tone: "danger", text: "Bot khóa đăng nhập" };
    default:
      return { tone: "neutral", text: `Bot: ${hl.status}` };
  }
}

export function creditsMeta(c, gate) {
  if (!c) return { tone: "neutral", text: "Tín chỉ: ?" };
  const used = `TC đã ĐK ${c.used ?? "?"}/${c.cap}`;
  if (c.planned_exceeds_cap) return { tone: "danger", text: `${used} · lịch ${c.planned_total} vượt trần` };
  const tone = c.used == null && gate?.status === "open" ? "warn" : "neutral";
  return { tone, text: `${used} · lịch ${c.planned_total}` };
}

// --- Write permissions -----------------------------------------------------------

function gateBlockReason(s) {
  const g = s.gate;
  switch (g?.status) {
    case "open":
      return null;
    case "closed":
      return "Cổng đăng ký đang đóng (quota 204).";
    case "not_open_yet":
      return "Quota có dữ liệu nhưng portal chưa cho đăng ký.";
    case "unknown":
      return "Không đọc được quota nên mọi lệnh ghi đang bị khóa.";
    case "semester_mismatch":
      return "Cổng đang ở học kỳ khác kế hoạch.";
    case "turn_changed":
      return "Đợt đăng ký vừa đổi. Xác nhận đợt mới trước.";
    default:
      return "Chưa rõ trạng thái cổng.";
  }
}

function botBlockReason(s, conn) {
  if (conn !== "connected") return "Mất kết nối tới bot.";
  if (s.health?.status === "circuit_open") return "Bot đang ngắt mạch vì portal trả 403. Bấm Thử lại trước.";
  if (s.health?.status === "auth_locked") return "Bot không đăng nhập được portal.";
  return null;
}

// --- Model ---------------------------------------------------------------------

export function buildModel(store) {
  const s = store.server;
  const ui = store.ui;
  const classById = new Map(store.classes.map((c) => [c.class_id, c]));
  const registered = s.registered || [];
  for (const rc of registered) {
    const cls = classById.get(rc.class_id);
    classById.set(rc.class_id, cls ? { ...cls, can_delete: rc.can_delete, can_transfer: rc.can_transfer,
      is_parent_child: cls.is_parent_child || rc.is_parent_child } : rc);
  }
  const regSet = new Set(registered.map((c) => c.class_id));
  const plan = s.plan || [];
  const optIndex = new Map();
  for (const it of plan) for (const o of it.options) optIndex.set(o.class_id, { item: it, opt: o });
  const watched = new Set(optIndex.keys());

  const hl = s.health || {};
  const live = hl.status === "watching" || hl.status === "throttled";
  const interval = live ? hl.actual_interval_s || hl.target_interval_s || 1 : 30;

  const inFlightCourses = new Set(store.attempts.filter((a) => a.outcome == null).map((a) => a.course_id));

  const gateReason = gateBlockReason(s);
  const botReason = botBlockReason(s, store.conn);
  const caps = s.capabilities || {};
  const readOnly = !!caps.read_only;
  const readOnlyReason = caps.lock_reason || "Chế độ chỉ đọc (--read-only): app không gửi lệnh ghi.";
  const permission = (enabled, denial, codeLock = false) => {
    const reason = readOnly ? readOnlyReason : !enabled ? denial : gateReason || botReason || denial;
    return { ok: !reason, locked: !readOnly && !enabled && codeLock, reason };
  };
  const g = s.gate;
  const off = (v) => v === false || v === 0;
  const register = permission(caps.register_enabled, !caps.register_enabled ? "Đăng ký đang bị tắt ở server."
    : g?.allow?.regist === false ? "Đợt hiện tại tắt quyền đăng ký." : null);
  const drop = permission(caps.drop_enabled, !caps.drop_enabled ? caps.lock_reason || "Hủy lớp đang bị khóa."
    : g?.allow?.remove === false || off(g?.is_delete) ? "Đợt hiện tại tắt quyền hủy lớp (IsDelete=false)." : null, true);
  const transfer = permission(caps.transfer_enabled, !caps.transfer_enabled ? caps.lock_reason || "Chuyển nhóm đang bị khóa."
    : g?.allow?.transfer === false || off(g?.is_transfer) ? "Đợt hiện tại tắt quyền chuyển nhóm (IsTranfer=false)." : null, true);

  const m = {
    s,
    ui,
    store,
    classById,
    registered,
    regSet,
    plan,
    optIndex,
    watched,
    live,
    interval,
    creditView: buildCreditView(s),
    readOnly,
    write: { register, drop, transfer },
    upgradeLocked: caps.auto_upgrade_enabled === false || !caps.drop_enabled || !caps.transfer_enabled,
    destructiveAllLocked: !caps.drop_enabled && !caps.transfer_enabled,
    inFlightCourses,
    itemOf(classId) {
      return optIndex.get(classId) || null;
    },
    itemById(id) {
      return plan.find((i) => i.id === id) || null;
    },
  };
  return m;
}

/** Why a manual write on this class is not possible right now (item lock, course in flight). */
export function classWriteBlock(m, cls) {
  const ref = m.itemOf(cls.class_id);
  if (ref?.item.state === "unconfirmed") {
    return `Mục #${ref.item.position + 1} có lệnh chưa rõ kết quả, đang khóa tới khi đối soát xong.`;
  }
  if (m.inFlightCourses.has(cls.course_id)) return "Môn này đang có một lệnh ghi đang bay.";
  return null;
}

export const PARENT_CHILD_REASON = "Lớp thuộc nhóm cha–con thực hành/bài tập. Thao tác trực tiếp trên portal.";

function structuralWriteBlock(m, cls) {
  return classWriteBlock(m, cls) || (cls.is_parent_child ? PARENT_CHILD_REASON : null);
}

export function registrationContext(m, cls) {
  const key = (c) => [c?.class_id, c?.course_id, c?.regist_type, c?.credits, c?.schedule_raw, c?.parse_ok, c?.is_parent_child, c?.professor];
  return JSON.stringify([m.s.session?.active_study_program_id, m.s.semester?.semester_key,
    m.s.gate?.turn_id, m.s.gate?.status, m.s.credits?.cap, key(cls), m.registered.map(key)]);
}

export function registerBlock(m, cls) {
  return m.write.register.reason || structuralWriteBlock(m, cls);
}

function registeredWriteBlock(m, cls, permission, rowAllowed, flag, action) {
  return permission.reason || structuralWriteBlock(m, cls)
    || (rowAllowed === false ? `Portal tắt quyền ${action} của lớp này (${flag}=false).` : null);
}

export function dropBlock(m, cls) {
  return registeredWriteBlock(m, cls, m.write.drop, cls.can_delete, "IsDelete", "hủy");
}

export function swapBlock(m, from, to = null) {
  const transfer = registeredWriteBlock(m, from, m.write.transfer, from.can_transfer, "IsTranfer", "chuyển nhóm");
  const cross = dropBlock(m, from) || m.write.register.reason;
  if (!to) return transfer && cross ? [...new Set([transfer, cross])].join(" ") : null;
  const direction = from.course_id === to.course_id ? transfer : cross;
  return direction || structuralWriteBlock(m, to)
    || (m.regSet.has(to.class_id) ? "Lớp đích đã được đăng ký." : null);
}

export function swapNeedsWarning(m, from, to) {
  if (!to || from.course_id !== to.course_id) return false;
  if (!to.parse_ok) return true;
  if (!to.slots?.length) return false;
  return m.registered.some((row) => row.class_id !== from.class_id && row.class_id !== to.class_id
    && (!row.parse_ok || classesOverlap(to, row).overlap));
}

export function swapTarget(m, md) {
  return m.classById.get(md.toId) || md.extraClasses.find((c) => c.class_id === md.toId);
}

/**
 * Conflicts of `cls` against registered classes and other items' primaries.
 * Unreadable schedules are never reported as "no conflict" (invariant 12).
 */
export function classConflicts(m, cls, { itemId, excludeClassId } = {}) {
  const out = [];
  if (!cls) return out;
  const ownItemId = itemId ?? m.itemOf(cls.class_id)?.item.id ?? null;
  if (!cls.parse_ok) {
    out.push({ tone: "warn", kind: "unparsed", label: "Lịch không đọc được: không kiểm được trùng. Bot tự động sẽ không gửi lớp này." });
  } else {
    for (const msg of classGridWarnings(cls)) {
      out.push({ tone: "warn", kind: "grid_warning", label: msg });
    }
  }
  for (const rc of m.registered) {
    if (rc.class_id === cls.class_id || rc.class_id === excludeClassId) continue;
    const rref = m.itemOf(rc.class_id);
    if (ownItemId && rref?.item.id === ownItemId) continue;
    if (rc.course_id === cls.course_id) {
      out.push({ tone: "danger", kind: "same_course", label: `Đã đăng ký môn này ở lớp ${shortCid(rc.class_id)}` });
      continue;
    }
    if (!rc.parse_ok) {
      if (cls.parse_ok && (cls.slots || []).length) out.push({ tone: "warn", kind: "unparsed_other", label: `Không kiểm được với ${rc.course_name}: lịch lớp đó không đọc được` });
      continue;
    }
    if (!cls.parse_ok) continue;
    const ov = classesOverlap(cls, rc);
    if (ov.overlap) {
      out.push({ tone: "danger", kind: "vs_registered", weeks: ov.weeks, label: `Trùng lớp đã ĐK ${rc.course_name} (${shortCid(rc.class_id)}) ${formatWeeksCompact(ov.weeks)}` });
    } else if (ov.uncertain) {
      out.push({ tone: "warn", kind: "uncertain_time", label: `Chưa kiểm được giờ GDTC với ${rc.course_name ?? rc.class_id}` });
    }
  }
  for (const it of m.plan) {
    if (it.id === ownItemId) continue;
    const p = it.options[0];
    if (!p || p.class_id === cls.class_id || m.regSet.has(p.class_id)) continue;
    const pc = m.classById.get(p.class_id);
    if (!pc || !pc.parse_ok || !cls.parse_ok) continue;
    const ov = classesOverlap(cls, pc);
    if (ov.overlap) {
      out.push({ tone: "warn", kind: "vs_primary", weeks: ov.weeks, label: `Trùng lớp chính #${it.position + 1} ${pc.course_name} ${formatWeeksCompact(ov.weeks)}` });
    } else if (ov.uncertain) {
      out.push({ tone: "warn", kind: "uncertain_time", label: `Chưa kiểm được giờ GDTC với mục #${it.position + 1}` });
    }
  }
  return out;
}

export const BLOCKING_CONFLICT_KINDS = new Set([
  "same_course",
  "vs_registered",
  "vs_primary",
  "unparsed",
  "unparsed_other",
  "uncertain_time",
]);

export function isConflictFree(m, cls, opts = {}) {
  if (!cls || !cls.parse_ok) return false;
  return !classConflicts(m, cls, opts).some((x) => BLOCKING_CONFLICT_KINDS.has(x.kind));
}

export function itemTitle(item) {
  return item?.options?.[0]?.course_name || "(mục trống)";
}
