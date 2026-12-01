import {
  DAYS,
  MAX_GRID_PERIOD,
  PERIODS,
  PERIOD_SCHEDULE,
  SESSION_BREAKS,
  dayLabel,
  formatWeeksCompact,
  gdtcShiftForSlot,
  intersectNums,
  periodTimeRange,
  slotOutOfRange,
} from "./schedule.js";
import { classConflicts, classSuffix, h, isConflictFree, seatMeta, shortCid } from "./model.js";

const KIND_ORDER = { done: 0, held: 0, registered: 0, primary: 1, backup: 2 };

/** Which classes go on the grid, and which backups stay hidden behind a corner marker. */
function collectBlocks(m) {
  const { ui } = m;
  const focus = ui.hoverItemId || ui.selectedItemId;
  const blocks = [];
  const hidden = [];
  const seen = new Set();
  for (const rc of m.registered) {
    const cls = m.classById.get(rc.class_id) || rc;
    const ref = m.itemOf(rc.class_id);
    const kind = !ref ? "registered" : ref.opt.rank === 0 ? "done" : "held";
    blocks.push({ cls, kind, item: ref?.item || null, rank: ref?.opt.rank ?? null });
    seen.add(rc.class_id);
  }
  for (const it of m.plan) {
    const p = it.options[0];
    const cls = p && m.classById.get(p.class_id);
    if (!cls || seen.has(p.class_id)) continue;
    blocks.push({ cls, kind: "primary", item: it, rank: 0 });
    seen.add(p.class_id);
  }
  for (const it of m.plan) {
    for (const o of it.options.slice(1)) {
      const cls = m.classById.get(o.class_id);
      if (!cls || seen.has(o.class_id)) continue;
      const b = { cls, kind: "backup", item: it, rank: o.rank, stopped: !!o.stopped_reason };
      if (ui.showAllBackups || it.id === focus) {
        blocks.push(b);
        seen.add(o.class_id);
      } else {
        hidden.push(b);
      }
    }
  }
  return { blocks, hidden, focus };
}

function toPieces(blocks, week) {
  const out = [];
  for (const b of blocks) {
    if (!b.cls.parse_ok) continue;
    for (const slot of b.cls.slots || []) {
      if (week !== "all" && !slot.weeks.includes(week)) continue;
      if (slotOutOfRange(slot)) continue;
      const ps = [...slot.periods].sort((a, c) => a - c);
      if (ps[0] < 1 || ps[ps.length - 1] > MAX_GRID_PERIOD) continue;
      out.push({ b, slot, day: slot.day, p0: ps[0], p1: ps[ps.length - 1], conflicts: [] });
    }
  }
  return out;
}

/** Same day + shared period + shared week = real conflict. Same cell with disjoint weeks is not one. */
function markConflicts(pieces) {
  for (let i = 0; i < pieces.length; i += 1) {
    for (let j = i + 1; j < pieces.length; j += 1) {
      const a = pieces[i];
      const c = pieces[j];
      if (a.day !== c.day || a.p1 < c.p0 || c.p1 < a.p0) continue;
      if (a.b.item && a.b.item === c.b.item) continue;
      if (a.b.kind === "backup" && c.b.kind === "backup") continue;
      if (!intersectNums(a.slot.periods, c.slot.periods).length) continue;
      const weeks = intersectNums(a.slot.weeks, c.slot.weeks);
      if (!weeks.length) continue;
      a.conflicts.push({ other: c, weeks });
      c.conflicts.push({ other: a, weeks });
    }
  }
}

function clustersByDay(pieces) {
  const byDay = new Map();
  for (const pc of pieces) {
    if (!byDay.has(pc.day)) byDay.set(pc.day, []);
    byDay.get(pc.day).push(pc);
  }
  const lanes = [];
  for (const [day, list] of byDay) {
    list.sort((a, c) => a.p0 - c.p0 || a.p1 - c.p1);
    let cur = null;
    for (const pc of list) {
      if (cur && pc.p0 <= cur.hi) {
        cur.items.push(pc);
        cur.hi = Math.max(cur.hi, pc.p1);
      } else {
        cur = { day, lo: pc.p0, hi: pc.p1, items: [pc] };
        lanes.push(cur);
      }
    }
  }
  for (const lane of lanes) {
    lane.items.sort(
      (a, c) =>
        KIND_ORDER[a.b.kind] - KIND_ORDER[c.b.kind] ||
        (a.b.item?.position ?? -1) - (c.b.item?.position ?? -1) ||
        (a.b.rank ?? 0) - (c.b.rank ?? 0),
    );
  }
  return lanes;
}

function who(pc) {
  const b = pc.b;
  if (!b.item) return `${b.cls.course_name} (đã ĐK, ngoài lịch chính)`;
  const pos = `#${b.item.position + 1}`;
  const role = b.kind === "backup" ? `dự phòng ${b.rank}` : b.kind === "held" ? `đang giữ DP${b.rank}` : b.kind === "done" ? "đã ĐK lớp chính" : "lớp chính";
  return `${pos} ${b.cls.course_name} (${role})`;
}

function tagFor(pc) {
  const b = pc.b;
  if (!b.item) return { text: "Đã ĐK", tone: "" };
  const pos = `#${b.item.position + 1}`;
  const st = b.item.state;
  const tone = st === "lost_seat" || st === "stopped" ? "danger" : st === "unconfirmed" ? "warn" : st === "paused" ? "neutral" : "";
  if (b.kind === "backup" || b.kind === "held") return { text: `${pos} DP${b.rank}`, tone };
  return { text: pos, tone: b.kind === "primary" ? tone : "" };
}

function blockHtml(pc, lane, m, focus) {
  const { b, slot } = pc;
  const cls = b.cls;
  const sm = seatMeta(cls);
  const kindCls = {
    registered: "is-registered",
    done: "is-registered",
    held: "is-held",
    primary: "is-primary",
    backup: "is-backup",
  }[b.kind];
  const tag = tagFor(pc);
  const gdtc = gdtcShiftForSlot(cls, slot);
  if (gdtc && !gdtc.known) {
    tag.text = `${tag.text} Ca?`;
    if (tag.tone !== "danger") tag.tone = "warn";
  }
  const conflictWeeks = [...new Set(pc.conflicts.flatMap((c) => c.weeks))].sort((a, c) => a - c);
  const partial = pc.p0 !== lane.lo || pc.p1 !== lane.hi ? `t${pc.p0}-${pc.p1} ` : "";
  const weeksLabel = h(partial + formatWeeksCompact(conflictWeeks.length ? conflictWeeks : slot.weeks));
  const label = conflictWeeks.length ? `<span class="tt-wk-pre">Trùng </span>${weeksLabel}` : weeksLabel;
  const focused = b.item && b.item.id === focus;
  const timeRange = periodTimeRange(slot.periods);
  const slotTimeDesc = gdtc?.known
    ? `Ca ${gdtc.shift} GDTC (${gdtc.start}–${gdtc.end}, tiết ${pc.p0}-${pc.p1})`
    : gdtc
      ? `tiết ${pc.p0}-${pc.p1} (ca GDTC chưa nhận diện được)`
      : `tiết ${pc.p0}-${pc.p1}${timeRange ? ` (${timeRange})` : ""}`;
  const subText = gdtc?.known
    ? `Ca ${gdtc.shift} · ${gdtc.start}–${gdtc.end} · ${slot.room}`
    : gdtc
      ? `Ca GDTC chưa rõ · ${slot.room}`
      : `${classSuffix(cls.class_id)} · ${slot.room}`;
  const lines = [
    `${cls.course_name} · ${cls.class_id}`,
    `${dayLabel(slot.day)}, ${slotTimeDesc}, tuần ${formatWeeksCompact(slot.weeks).slice(1)}, ${slot.room}`,
    `Ghế: ${sm.title}`,
    b.item ? who(pc) : "Đã đăng ký trên portal, không thuộc lịch chính",
    ...(gdtc && !gdtc.known ? ["Cảnh báo: Ca GDTC chưa nhận diện được."] : []),
    ...pc.conflicts.map((c) => `Trùng với ${who(c.other)}, tuần ${formatWeeksCompact(c.weeks).slice(1)}`),
  ];
  const attrs = [
    `data-act="block"`,
    `data-class="${h(cls.class_id)}"`,
    b.item ? `data-item="${h(b.item.id)}"` : "",
    `data-day="${slot.day}"`,
    `data-period="${pc.p0}"`,
  ].join(" ");
  const classes = ["tt-block", kindCls];
  if (conflictWeeks.length) classes.push("is-conflict");
  if (focused) classes.push("is-focused");
  if (b.stopped) classes.push("is-stopped");
  if (b.item && b.kind === "primary") classes.push(`st-${b.item.state}`);
  return `<button type="button" class="${classes.join(" ")}" ${attrs} title="${h(lines.join("\n"))}">
    <span class="tt-block-top"><span class="tt-block-tag ${tag.tone}">${h(tag.text)}</span><span class="tt-block-title">${h(cls.course_name)}</span></span>
    <span class="tt-block-meta"><span class="tt-wk${conflictWeeks.length ? " conflict" : ""}">${label}</span><span class="tt-seat seat-${sm.tone}">${h(sm.short)}</span></span>
    <span class="tt-block-sub">${h(subText)}</span>
  </button>`;
}

function laneHtml(lane, col, m, focus) {
  const n = lane.items.length;
  const visible = n > 3 ? lane.items.slice(0, 2) : lane.items;
  const more = n - visible.length;
  const density = Math.min(visible.length + (more ? 1 : 0), 3);
  const moreBtn = more
    ? `<button type="button" class="tt-more" data-act="open-slot" data-day="${lane.day}" data-period="${lane.lo}">+${more} lớp nữa</button>`
    : "";
  return `<div class="tt-lane d${density}" style="grid-column:${col};grid-row:${lane.lo + 1} / ${lane.hi + 2}">${visible
    .map((pc) => blockHtml(pc, lane, m, focus))
    .join("")}${moreBtn}</div>`;
}

export function weekOptions(classes) {
  const weeks = new Set();
  for (const c of classes) for (const s of c.slots || []) for (const w of s.weeks) weeks.add(w);
  return [...weeks].sort((a, b) => a - b);
}

export function renderTimetable(m) {
  const { ui, store } = m;
  const week = ui.week;
  const { blocks, hidden, focus } = collectBlocks(m);
  const pieces = toPieces(blocks, week);
  markConflicts(pieces);
  const lanes = clustersByDay(pieces);

  const busyDays = new Set();
  for (const c of [...store.classes, ...m.registered]) {
    for (const s of c.slots || []) {
      if (!slotOutOfRange(s)) busyDays.add(s.day);
    }
  }
  const colOf = new Map(DAYS.map((d, i) => [d.id, i + 2]));
  const cols = DAYS.map((d) => (busyDays.has(d.id) ? "minmax(84px, 1fr)" : "minmax(34px, 0.3fr)")).join(" ");

  const head = [`<div class="tt-corner">Tiết</div>`]
    .concat(
      DAYS.map(
        (d) => `<div class="tt-day-head${busyDays.has(d.id) ? "" : " is-empty"}" style="grid-column:${colOf.get(d.id)}"${busyDays.has(d.id) ? "" : ` title="Không có lớp nào vào ${h(d.label)}"`}>${h(busyDays.has(d.id) ? d.label : d.short)}</div>`,
      ),
    )
    .join("");

  const sel = ui.picker?.mode === "slot" ? ui.picker : null;
  const cells = [];
  for (const p of PERIODS) {
    const brk = SESSION_BREAKS.has(p) ? " session-break" : "";
    const t = PERIOD_SCHEDULE[p];
    cells.push(
      `<div class="tt-period${brk}" style="grid-row:${p + 1}" title="Tiết ${p} · ${h(t.start)}–${h(t.end)}"><span class="tt-p-num">${p}</span><small>${h(t.start)}</small><small>${h(t.end)}</small></div>`,
    );
    for (const d of DAYS) {
      const first = p === 1 && d.id === 2;
      cells.push(
        `<button type="button" class="tt-cell${brk}${busyDays.has(d.id) ? "" : " is-empty-day"}" style="grid-column:${colOf.get(d.id)};grid-row:${p + 1}" data-act="open-slot" data-day="${d.id}" data-period="${p}" tabindex="${first ? 0 : -1}" aria-label="${h(d.label)}, tiết ${p} (${h(t.start)}–${h(t.end)}): xem các lớp học vào ca này"></button>`,
      );
    }
  }

  const hiddenByCell = new Map();
  for (const pc of toPieces(hidden, week)) {
    const key = `${pc.day}:${pc.p0}`;
    if (!hiddenByCell.has(key)) hiddenByCell.set(key, []);
    hiddenByCell.get(key).push(pc);
  }
  const marks = [...hiddenByCell.values()].map((list) => {
    const pc = list[0];
    const tip = `${list.length} lớp dự phòng ẩn ở ca này:\n${list.map((x) => `#${x.b.item.position + 1} DP${x.b.rank} ${x.b.cls.course_name} (${shortCid(x.b.cls.class_id)})`).join("\n")}\nRê chuột lên mục ở cột phải để hiện.`;
    return `<span class="tt-dp-mark" style="grid-column:${colOf.get(pc.day)};grid-row:${pc.p0 + 1}" title="${h(tip)}" aria-label="${h(tip)}"></span>`;
  });

  const selHtml = sel
    ? `<div class="tt-sel" style="grid-column:${colOf.get(sel.day)};grid-row:${sel.period + 1}" aria-hidden="true"></div>`
    : "";

  let previewHtml = "";
  const previewCls = ui.picker && ui.previewClassId ? m.classById.get(ui.previewClassId) : null;
  if (previewCls && previewCls.parse_ok) {
    const forItem = ui.picker.forItemId ? m.itemById(ui.picker.forItemId) : null;
    const ctx = !m.itemOf(previewCls.class_id) && forItem ? { itemId: forItem.id } : {};
    const pConfs = classConflicts(m, previewCls, ctx);
    const hasConflict = !isConflictFree(m, previewCls, ctx);
    const warnText = pConfs.some((c) => c.kind === "vs_registered" || c.kind === "vs_primary")
      ? "Trùng lịch"
      : pConfs.some((c) => c.kind === "same_course")
        ? "Trùng môn"
        : "Chưa kiểm được";
    previewHtml = (previewCls.slots || [])
      .filter((s) => (week === "all" || s.weeks.includes(week)) && !slotOutOfRange(s) && colOf.has(s.day))
      .map((s) => {
        const ps = [...s.periods].sort((a, c) => a - c);
        const p0 = ps[0];
        const p1 = ps[ps.length - 1];
        return `<div class="tt-preview${hasConflict ? " is-conflict" : ""}" data-preview-class="${h(previewCls.class_id)}" style="grid-column:${colOf.get(s.day)};grid-row:${p0 + 1} / ${p1 + 2}" aria-hidden="true">
          <span class="tt-preview-head"><span class="tt-preview-title">${h(previewCls.course_name)}</span>${hasConflict ? `<span class="tt-preview-warn">${h(warnText)}</span>` : ""}</span>
          <span class="tt-preview-sub">${h(shortCid(previewCls.class_id))} · ${h(formatWeeksCompact(s.weeks))}</span>
        </div>`;
      })
      .join("");
  }

  const weeks = weekOptions(store.classes);
  const allKnown = [...m.classById.values()];
  const unparsed = allKnown.filter((c) => !c.parse_ok);
  const outside = allKnown.filter((c) => c.parse_ok && (c.slots || []).some(slotOutOfRange));
  const gdtcUnknown = allKnown.filter((c) => c.parse_ok && (c.slots || []).some((s) => gdtcShiftForSlot(c, s)?.known === false));
  const anyHidden = hidden.length > 0;
  const focusItem = focus ? m.itemById(focus) : null;

  const chipStrip = (items, cls, title, heading, act) => {
    if (!items.length) return "";
    return `<div class="unparsed-strip ${cls}" role="note" title="${h(title)}">
      <strong>${h(heading)} (${items.length})</strong>
      ${items
        .map((c) => {
          const ref = m.itemOf(c.class_id);
          return `<button type="button" class="unparsed-chip" data-act="${act}" title="${h(c.schedule_raw)}">${ref ? `<span class="mono">#${ref.item.position + 1}</span>` : ""}${h(c.course_name)} <span class="mono">${h(shortCid(c.class_id))}</span></button>`;
        })
        .join("")}
    </div>`;
  };

  return `
  <div class="pane-bar">
    <div class="pane-bar-group">
      <h2 class="pane-title">Lịch tuần</h2>
      <label class="sr-only" for="week-select">Lọc theo tuần</label>
      <select id="week-select" class="week-select" data-change="set-week">
        <option value="all"${week === "all" ? " selected" : ""}>Mọi tuần</option>
        ${weeks.map((w) => `<option value="${w}"${week === w ? " selected" : ""}>Tuần ${w}</option>`).join("")}
      </select>
      <label class="toggle-inline" title="${focusItem && !ui.showAllBackups ? `Đang hiện dự phòng của mục #${focusItem.position + 1}` : "Rê chuột lên một mục để hiện dự phòng của mục đó"}"><input type="checkbox" id="show-all-dp" data-change="toggle-backups"${ui.showAllBackups ? " checked" : ""}> Hiện mọi dự phòng</label>
    </div>
  </div>
  <div class="grid-scroll" data-scroll-key="grid">
    <div class="tt-grid" style="grid-template-columns:52px ${cols}">
      ${head}${cells.join("")}${lanes.map((l) => laneHtml(l, colOf.get(l.day), m, focus)).join("")}${marks.join("")}${selHtml}${previewHtml}
    </div>
  </div>
  <div class="grid-foot">
    <div class="legend" aria-label="Chú giải">
      <span class="legend-item"><span class="swatch reg"></span>Đã ĐK</span>
      <span class="legend-item"><span class="swatch primary"></span>Chính</span>
      <span class="legend-item"><span class="swatch held"></span>Giữ DP</span>
      <span class="legend-item"><span class="swatch backup"></span>Dự phòng</span>
      <span class="legend-item"><span class="swatch conflict"></span>Trùng tuần</span>
      ${anyHidden && !ui.showAllBackups ? `<span class="legend-item" title="Ô có lớp dự phòng đang ẩn"><span class="swatch corner"></span>DP ẩn</span>` : ""}
    </div>
    ${chipStrip(unparsed, "", "Không xếp được lên lưới và luôn bị coi là có thể trùng", "Lịch không đọc được", "open-unparsed")}
    ${chipStrip(outside, "outside-strip", "Lớp có tiết ngoài khung 1–9 nên không hiện trên lưới tuần, vẫn giữ đầy đủ để bạn xem và chọn", "Ngoài khung 1–9", "open-outside")}
    ${chipStrip(gdtcUnknown, "outside-strip gdtc-unknown-strip", "Ca GDTC chưa nhận diện được từ dữ liệu tiết; vẫn giữ lớp để bạn kiểm tra", "Ca GDTC chưa rõ", "open-gdtc-unknown")}
  </div>`;
}
