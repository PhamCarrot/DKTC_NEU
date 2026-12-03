/**
 * Pure schedule, week-range, conflict and formatting helpers.
 * Mirrors the backend contract in docs/API.md.
 */

export const DAYS = [
  { id: 2, label: "Thứ 2", short: "T2" },
  { id: 3, label: "Thứ 3", short: "T3" },
  { id: 4, label: "Thứ 4", short: "T4" },
  { id: 5, label: "Thứ 5", short: "T5" },
  { id: 6, label: "Thứ 6", short: "T6" },
  { id: 7, label: "Thứ 7", short: "T7" },
  { id: 8, label: "Chủ nhật", short: "CN" },
];

export const PERIODS = [1, 2, 3, 4, 5, 6, 7, 8, 9];
export const MAX_GRID_PERIOD = 9;
export const SESSION_BREAKS = new Set([5, 9]);

export const PERIOD_SCHEDULE = {
  1: { start: "06:45", end: "08:00", session: "morning" },
  2: { start: "08:10", end: "09:25", session: "morning" },
  3: { start: "09:35", end: "10:50", session: "morning" },
  4: { start: "11:00", end: "12:15", session: "morning" },
  5: { start: "13:00", end: "14:15", session: "afternoon" },
  6: { start: "14:25", end: "15:40", session: "afternoon" },
  7: { start: "15:50", end: "17:05", session: "afternoon" },
  8: { start: "17:15", end: "18:30", session: "afternoon" },
  9: { start: "18:40", end: "19:55", session: "evening" },
};

export const PERIOD_TIMES = Object.fromEntries(
  PERIODS.map((p) => [p, `${PERIOD_SCHEDULE[p].start}–${PERIOD_SCHEDULE[p].end}`]),
);

export const GDTC_SHIFTS = [
  { shift: 1, label: "Ca 1 GDTC", start: "07:00", end: "09:00", periods: [1, 2] },
  { shift: 2, label: "Ca 2 GDTC", start: "09:30", end: "11:30", periods: [3, 4] },
  { shift: 3, label: "Ca 3 GDTC", start: "13:30", end: "15:30", periods: [5, 6] },
  { shift: 4, label: "Ca 4 GDTC", start: "15:45", end: "17:45", periods: [7, 8] },
];

export function periodTimeRange(periods) {
  if (!Array.isArray(periods) || periods.length === 0) return null;
  const sorted = [...new Set(periods)].map(Number).sort((a, b) => a - b);
  if (sorted.some((p) => !Number.isInteger(p) || p < 1 || p > MAX_GRID_PERIOD)) return null;
  const first = PERIOD_SCHEDULE[sorted[0]];
  const last = PERIOD_SCHEDULE[sorted[sorted.length - 1]];
  if (!first || !last) return null;
  return `${first.start}–${last.end}`;
}

export function slotOutOfRange(slot) {
  const ps = slot?.periods;
  if (!Array.isArray(ps) || ps.length === 0) return true;
  return ps.some((p) => !Number.isInteger(p) || p < 1 || p > MAX_GRID_PERIOD);
}

function rawSegmentForSlot(cls, slot) {
  const raw = String(cls?.schedule_raw || "").trim();
  if (!raw) return "";
  if ((cls.slots || []).length <= 1) return raw;
  const parts = raw.split(/[;\r\n]+/).map((s) => s.trim()).filter(Boolean);
  const re = slot.day === 8
    ? /(?<!\p{L})(?:chủ\s*nhật|cn|(?:thứ|thu|t)\s*8)(?![\p{L}\p{N}])/iu
    : new RegExp(`(?<!\\p{L})(?:thứ|thu|t)\\s*${slot.day}(?![\\p{L}\\p{N}])`, "iu");
  const matched = parts.filter((s) => re.test(s));
  return matched.length === 1 ? matched[0] : "";
}

export function gdtcShiftForSlot(cls, slot) {
  if (!cls || cls.regist_type !== "GDTC" || !slot) return null;
  const ps = [...new Set(slot.periods || [])].map(Number).sort((a, b) => a - b);
  const byPeriods = GDTC_SHIFTS.find(
    (s) => s.periods.length === ps.length && s.periods.every((p, idx) => p === ps[idx]),
  );
  if (byPeriods) return { known: true, ...byPeriods };
  const rawMatch = rawSegmentForSlot(cls, slot).match(/(?<!\p{L})ca\s*([1-4])(?![\p{L}\p{N}])/iu);
  if (rawMatch) {
    const byShift = GDTC_SHIFTS.find((s) => s.shift === Number(rawMatch[1]));
    if (byShift) return { known: true, ...byShift };
  }
  return { known: false };
}

export function classGridWarnings(cls) {
  if (!cls || !cls.parse_ok) return [];
  const out = [];
  const slots = cls.slots || [];
  if (slots.some((s) => slotOutOfRange(s))) {
    out.push("Tiết ngoài khung 1–9: không xếp lên lưới tuần.");
  }
  if (slots.some((s) => gdtcShiftForSlot(cls, s)?.known === false)) {
    out.push("Ca GDTC chưa nhận diện được: kiểm tra giờ thực tế trước khi chọn.");
  }
  return out;
}

export function expandRange(start, end) {
  const out = [];
  for (let i = start; i <= end; i += 1) out.push(i);
  return out;
}

export function attemptInContext(attempt, { semester, session }) {
  return Boolean(attempt.program_id && attempt.semester_key
    && attempt.program_id === session?.active_study_program_id && attempt.semester_key === semester?.semester_key);
}

export function attemptTurnActive(attempt, context) {
  const { gate } = context;
  return gate?.status === "open" && !!attempt.turn_id && String(attempt.turn_id) === String(gate.turn_id)
    && attemptInContext(attempt, context);
}

/**
 * Format a sorted integer array like [31,32,33,34,35,36,37,39,40,41,42,43,44,45]
 * into compact Vietnamese notation: "T31-37,39-45".
 */
export function formatWeeksCompact(weeks) {
  if (!Array.isArray(weeks) || weeks.length === 0) return "";
  const sorted = [...new Set(weeks)].sort((a, b) => a - b);
  const parts = [];
  let start = sorted[0];
  let prev = sorted[0];
  for (let i = 1; i < sorted.length; i += 1) {
    if (sorted[i] === prev + 1) {
      prev = sorted[i];
    } else {
      parts.push(start === prev ? `${start}` : `${start}-${prev}`);
      start = sorted[i];
      prev = sorted[i];
    }
  }
  parts.push(start === prev ? `${start}` : `${start}-${prev}`);
  return `T${parts.join(",")}`;
}

export function periodGroups(periods) {
  const groups = [];
  for (const n of [...new Set(periods || [])].sort((a, b) => a - b)) {
    const last = groups.at(-1);
    if (last?.at(-1) === n - 1) last.push(n);
    else groups.push([n]);
  }
  return groups;
}

export function formatPeriodsCompact(periods) {
  const labels = periodGroups(periods).map((g) => g.length === 1 ? g[0] : `${g[0]}-${g.at(-1)}`);
  return labels.length ? `tiết ${labels.join(",")}` : "";
}

export function dayLabel(day) {
  return DAYS.find((d) => d.id === day)?.label || `Thứ ${day}`;
}

export function formatSlotShort(slot) {
  if (!slot) return "";
  return `${dayLabel(slot.day)}, ${formatPeriodsCompact(slot.periods)}, ${formatWeeksCompact(slot.weeks)}, ${slot.room}`;
}

/**
 * Return intersection of two numeric arrays (sorted).
 */
export function intersectNums(a, b) {
  if (!Array.isArray(a) || !Array.isArray(b)) return [];
  const setB = new Set(b);
  return [...new Set(a.filter((x) => setB.has(x)))].sort((x, y) => x - y);
}

/**
 * True ONLY when same day AND overlapping periods AND overlapping weeks.
 */
export function slotsOverlap(slotA, slotB) {
  if (!slotA || !slotB || slotA.day !== slotB.day) return { overlap: false, weeks: [] };
  const p = intersectNums(slotA.periods, slotB.periods);
  if (p.length === 0) return { overlap: false, weeks: [] };
  const w = intersectNums(slotA.weeks, slotB.weeks);
  if (w.length === 0) return { overlap: false, weeks: [] };
  return { overlap: true, weeks: w };
}

export function classesOverlap(clsA, clsB) {
  if (!clsA || !clsB || !clsA.parse_ok || !clsB.parse_ok) return { overlap: false, weeks: [], uncertain: false };
  const weeks = new Set();
  let uncertain = false;
  const uncertainShift = (cls, slot) => {
    const shift = gdtcShiftForSlot(cls, slot);
    return shift && (!shift.known || formatPeriodsCompact(slot.periods) !== formatPeriodsCompact(shift.periods));
  };
  for (const sa of clsA.slots || []) {
    for (const sb of clsB.slots || []) {
      const res = slotsOverlap(sa, sb);
      if (res.overlap) res.weeks.forEach((w) => weeks.add(w));
      else if (sa.day === sb.day && intersectNums(sa.weeks, sb.weeks).length
               && (uncertainShift(clsA, sa) || uncertainShift(clsB, sb))) uncertain = true;
    }
  }
  const sorted = [...weeks].sort((a, b) => a - b);
  return { overlap: sorted.length > 0, weeks: sorted, uncertain };
}

export function formatTimeMs(unixSec) {
  if (unixSec == null) return "chưa có";
  const d = new Date(unixSec * 1000);
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  const ss = String(d.getSeconds()).padStart(2, "0");
  const ms = String(d.getMilliseconds()).padStart(3, "0");
  return `${hh}:${mm}:${ss}.${ms}`;
}

export function formatAge(ageSeconds) {
  if (ageSeconds == null || Number.isNaN(ageSeconds)) return "không rõ tuổi";
  if (ageSeconds < 2) return "vừa xong";
  if (ageSeconds < 60) return `${Math.round(ageSeconds)}s trước`;
  const min = Math.floor(ageSeconds / 60);
  return `${min}p trước`;
}

export function itemStateMeta(item) {
  const rank = item.held_rank != null ? item.held_rank : 1;
  switch (item.state) {
    case "waiting":
      return { label: "Đang chờ", cls: "waiting" };
    case "held":
      return { label: `Giữ DP #${rank}`, cls: "held" };
    case "done":
      return { label: "Hoàn thành", cls: "done" };
    case "unconfirmed":
      return { label: "Chưa xác nhận · Khóa", cls: "unconfirmed" };
    case "stopped":
      return { label: "Đã dừng", cls: "stopped" };
    case "paused":
      return { label: "Tạm dừng", cls: "paused" };
    case "lost_seat":
      return { label: "Mất cả 2 lớp", cls: "lost_seat" };
    default:
      return { label: String(item.state || "?"), cls: "paused" };
  }
}

export function outcomeMeta(outcome) {
  if (outcome == null) return { code: "inflight", label: "Đang gửi", cls: "inflight" };
  switch (outcome) {
    case "verified":
      return { code: "verified", label: "Đã xác nhận", cls: "verified" };
    case "rejected":
      return { code: "rejected", label: "Bị từ chối", cls: "rejected" };
    case "blocked":
      return { code: "blocked", label: "Bot chặn", cls: "blocked" };
    case "unconfirmed":
      return { code: "unconfirmed", label: "Chưa rõ", cls: "unconfirmed" };
    default:
      return { code: String(outcome), label: `Kết quả khác: ${outcome}`, cls: "blocked" };
  }
}

export function actionLabel(action) {
  switch (action) {
    case "regist": return "Đăng ký";
    case "remove": return "Hủy lớp";
    case "transfer": return "Chuyển lớp";
    default: return action || "?";
  }
}

export function triggerLabel(trigger) {
  switch (trigger) {
    case "manual": return "Thao tác tay";
    case "seat": return "Ghế mở";
    case "gate": return "Mở cổng";
    case "upgrade": return "Đổi về chính";
    case "rollback": return "Đăng ký lại lớp cũ";
    case "retry": return "Thử lại sau đối soát";
    default: return trigger || "?";
  }
}

export function escHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}
