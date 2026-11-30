/**
 * Derived view model: built once per render pass from the store. Pure functions only; nothing here
 * talks to the API or touches the DOM.
 */

import {
  classesOverlap,
  dayLabel,
  escHtml,
  formatPeriodsCompact,
  formatTimeMs,
  formatWeeksCompact,
} from "./schedule.js";
import { serverNow } from "./store.js";

export const h = escHtml;
export { formatTimeMs };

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

export function slotText(slot) {
  return `${dayLabel(slot.day)} · ${formatPeriodsCompact(slot.periods)} · ${formatWeeksCompact(slot.weeks)} · ${slot.room}`;
}

export function scheduleText(cls) {
  if (!cls) return "";
  if (!cls.parse_ok) return `Không đọc được: “${cls.schedule_raw}”`;
  return (cls.slots || []).map(slotText).join("; ");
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
export function ageSpan(ts, staleAfter, { hideFresh = false, prefix = "", cid = null, latest = false } = {}) {
  const attrs = [
    `class="age"`,
    cid ? `data-cid="${h(cid)}"` : latest ? "data-latest" : `data-age-ts="${ts ?? ""}"`,
    `data-stale-after="${staleAfter ?? ""}"`,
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
  if (!g) return { tone: "neutral", text: "Cổng: chưa rõ" };
  if (g.status === "open" && probe?.active) {
    return { tone: "warn", text: `Cổng mở? · thăm dò ${probe.attempts}/${probe.max_attempts}` };
  }
  switch (g.status) {
    case "open":
      return { tone: "ok", text: `Cổng mở · đợt ${g.turn_id}` };
    case "closed":
      return { tone: "neutral", text: "Cổng đóng (quota 204)" };
    case "not_open_yet":
      return { tone: "warn", text: `Có quota đợt ${g.turn_id} · chưa mở` };
    case "unknown":
      return { tone: "warn", text: "Không đọc được quota" };
    case "semester_mismatch":
      return { tone: "danger", text: `Lệch học kỳ · cổng ${g.term_id}` };
    case "turn_changed": {
      const d = g.change_details || {};
      return { tone: "danger", text: `Đổi đợt ${d.previous_turn_id ?? "?"}→${d.observed_turn_id ?? g.turn_id} · khóa tự động` };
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
  for (const rc of registered) if (!classById.has(rc.class_id)) classById.set(rc.class_id, rc);
  const regSet = new Set(registered.map((c) => c.class_id));
  const plan = s.plan || [];
  const optIndex = new Map();
  for (const it of plan) for (const o of it.options) optIndex.set(o.class_id, { item: it, opt: o });
  const watched = new Set(optIndex.keys());

  const hl = s.health || {};
  const live = hl.status === "watching" || hl.status === "throttled";
  const interval = live ? hl.actual_interval_s || hl.target_interval_s || 1 : 30;
  const staleWatched = live ? Math.max(2 * interval, 2) + 0.5 : 2 * 30 + 5;

  const inFlightCourses = new Set(store.attempts.filter((a) => a.outcome == null).map((a) => a.course_id));

  const gateReason = gateBlockReason(s);
  const botReason = botBlockReason(s, store.conn);
  const caps = s.capabilities || {};
  const register = !caps.register_enabled
    ? { ok: false, reason: "Đăng ký đang bị tắt ở server." }
    : { ok: !gateReason && !botReason, reason: gateReason || botReason };
  const drop = !caps.drop_enabled
    ? { ok: false, locked: true, reason: caps.lock_reason }
    : { ok: !gateReason && !botReason, reason: gateReason || botReason };
  const transfer = !caps.transfer_enabled
    ? { ok: false, locked: true, reason: caps.lock_reason }
    : { ok: !gateReason && !botReason, reason: gateReason || botReason };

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
    write: { register, drop, transfer },
    upgradeLocked: !caps.drop_enabled || !caps.transfer_enabled,
    inFlightCourses,
    staleAfter(cls) {
      return cls && watched.has(cls.class_id) ? staleWatched : null;
    },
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

/**
 * Conflicts of `cls` against registered classes and other items' primaries.
 * Unreadable schedules are never reported as "no conflict" (invariant 12).
 */
export function classConflicts(m, cls, { itemId } = {}) {
  const out = [];
  if (!cls) return out;
  const ownItemId = itemId ?? m.itemOf(cls.class_id)?.item.id ?? null;
  if (!cls.parse_ok) {
    out.push({ tone: "warn", kind: "unparsed", label: "Lịch không đọc được: không kiểm được trùng. Bot tự động sẽ không gửi lớp này." });
  }
  for (const rc of m.registered) {
    if (rc.class_id === cls.class_id) continue;
    const rref = m.itemOf(rc.class_id);
    if (ownItemId && rref?.item.id === ownItemId) continue;
    if (rc.course_id === cls.course_id) {
      out.push({ tone: "danger", kind: "same_course", label: `Đã đăng ký môn này ở lớp ${shortCid(rc.class_id)}` });
      continue;
    }
    if (!rc.parse_ok) {
      if (cls.parse_ok) out.push({ tone: "warn", kind: "unparsed_other", label: `Không kiểm được với ${rc.course_name}: lịch lớp đó không đọc được` });
      continue;
    }
    if (!cls.parse_ok) continue;
    const ov = classesOverlap(cls, rc);
    if (ov.overlap) {
      out.push({ tone: "danger", kind: "vs_registered", weeks: ov.weeks, label: `Trùng lớp đã ĐK ${rc.course_name} (${shortCid(rc.class_id)}) ${formatWeeksCompact(ov.weeks)}` });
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
    }
  }
  return out;
}

export function itemTitle(item) {
  return item?.options?.[0]?.course_name || "(mục trống)";
}
