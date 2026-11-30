/**
 * Pure schedule, week-range, conflict and formatting helpers.
 * Mirrors the frozen backend contract in docs/API-CONTRACT.md.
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

export const PERIOD_TIMES = {
  1: "07:00",
  2: "07:55",
  3: "08:55",
  4: "09:50",
  5: "10:45",
  6: "13:00",
  7: "13:55",
  8: "14:55",
  9: "15:50",
  10: "16:45",
  11: "17:45",
  12: "18:40",
  13: "19:35",
  14: "20:30",
};

export function expandRange(start, end) {
  const out = [];
  for (let i = start; i <= end; i += 1) out.push(i);
  return out;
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

export function formatPeriodsCompact(periods) {
  if (!Array.isArray(periods) || periods.length === 0) return "";
  const sorted = [...new Set(periods)].sort((a, b) => a - b);
  return sorted.length === 1 ? `tiết ${sorted[0]}` : `tiết ${sorted[0]}-${sorted[sorted.length - 1]}`;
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
  if (!clsA || !clsB || !clsA.parse_ok || !clsB.parse_ok) return { overlap: false, weeks: [] };
  const weeks = new Set();
  for (const sa of clsA.slots || []) {
    for (const sb of clsB.slots || []) {
      const res = slotsOverlap(sa, sb);
      if (res.overlap) res.weeks.forEach((w) => weeks.add(w));
    }
  }
  const sorted = [...weeks].sort((a, b) => a - b);
  return { overlap: sorted.length > 0, weeks: sorted };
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
  if (outcome == null) return { code: "đang gửi", label: "Đang gửi…", cls: "inflight" };
  switch (outcome) {
    case "verified":
      return { code: "verified", label: "verified · Đã xác nhận", cls: "verified" };
    case "rejected":
      return { code: "rejected", label: "rejected · Portal từ chối", cls: "rejected" };
    case "blocked":
      return { code: "blocked", label: "blocked · Bot chặn", cls: "blocked" };
    case "unconfirmed":
      return { code: "unconfirmed", label: "unconfirmed · Chưa rõ", cls: "unconfirmed" };
    default:
      return { code: String(outcome), label: String(outcome), cls: "blocked" };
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
