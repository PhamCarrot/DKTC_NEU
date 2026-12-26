import { DAYS, actionLabel, attemptTurnActive, outcomeMeta, triggerLabel } from "./schedule.js";
import { ROW_LIMIT } from "./store.js";
import {
  ageSpan,
  attemptResolutionButtons,
  classConflicts,
  dropBlock,
  fmtClock,
  formatTimeMs,
  h,
  isConflictFree,
  PARENT_CHILD_REASON,
  registerBlock,
  scheduleText,
  seatMeta,
  shortCid,
  swapBlock,
} from "./model.js";

// --- Shared bits ---------------------------------------------------------------

export function backupSelect(m, cls, idSuffix) {
  const items = m.plan.filter((it) => !it.options.some((o) => o.class_id === cls.class_id) && it.state !== "unconfirmed");
  if (!items.length) return "";
  return `<label class="sr-only" for="bk-${h(idSuffix)}">Thêm ${h(cls.class_id)} làm dự phòng cho mục</label>
    <select id="bk-${h(idSuffix)}" class="input sm backup-select" data-change="add-backup-to" data-class="${h(cls.class_id)}">
      <option value="">Dự phòng cho…</option>
      ${items.map((it) => `<option value="${h(it.id)}">#${it.position + 1} ${h(it.options[0]?.course_name || "")}</option>`).join("")}
    </select>`;
}

export function registerButton(m, cls, { itemId = null, compact = false, conflicts = classConflicts(m, cls) } = {}) {
  if (m.regSet.has(cls.class_id)) return `<span class="badge done">Đã ĐK</span>`;
  const reason = registerBlock(m, cls);
  const risky = conflicts.some((c) => c.tone === "danger") || cls.empty === 0;
  const label = compact ? "ĐK ngay" : "Đăng ký ngay";
  const tone = risky ? " warn" : "";
  const title = reason || (risky ? "Có trùng lịch hoặc hết ghế. Bot sẽ kiểm tra trước khi gửi." : "Hỏi server trước xem lớp còn chỗ, rồi mới gửi lệnh thật.");
  const text = `${label}${risky && !reason ? " (rủi ro)" : ""}`;
  return `<button type="button" class="btn xs${tone}" data-act="register" data-class="${h(cls.class_id)}"${itemId ? ` data-item="${h(itemId)}"` : ""}${reason ? " disabled" : ""} title="${h(title)}" aria-label="${h(`${text} ${cls.class_id}`)}">${text}</button>`;
}

export function parentChildNote(cls) {
  return cls?.is_parent_child ? `<span class="opt-note warn" title="${h(PARENT_CHILD_REASON)}">Lớp cha–con · ĐK trên portal</span>` : "";
}

export function registeredWriteButton(m, act, cls, label, lockedLabel, itemId) {
  const isDrop = act === "drop";
  const locked = m.write.drop.locked && (isDrop || m.write.transfer.locked);
  const reason = locked ? null : isDrop ? dropBlock(m, cls) : swapBlock(m, cls);
  const title = locked ? "Khóa cứng trong code với cổng NEU. Bấm để xem giải thích." : reason;
  const tone = locked ? " locked" : isDrop ? " danger-outline" : "";
  return `<button type="button" class="btn xs${tone}" data-act="${act}" data-class="${h(cls.class_id)}"${itemId ? ` data-item="${h(itemId)}"` : ""}${reason ? " disabled" : ""}${title ? ` title="${h(title)}"` : ""} aria-label="${h(`${locked ? lockedLabel : label} ${cls.class_id}`)}">${locked ? lockedLabel : label}</button>`;
}

function planRef(m, cid, where = "") {
  const ref = m.itemOf(cid);
  if (!ref) return "";
  const r = ref.opt.rank === 0 ? "chính" : `DP${ref.opt.rank}`;
  return `<button type="button" class="link-btn" data-act="show-item" data-item="${h(ref.item.id)}" aria-label="${h(`#${ref.item.position + 1} ${r} ${cid}${where}`)}">#${ref.item.position + 1} ${r}</button>`;
}

// --- Catalog & registered ----------------------------------------------------------

export function moreButton(act, shown, total) {
  return `<div class="list-more"><span class="muted">Đang hiện ${shown}/${total} lớp khớp bộ lọc.</span><button type="button" class="btn xs" data-act="${act}">Hiện thêm ${Math.min(ROW_LIMIT, total - shown)} lớp</button></div>`;
}

export function techDetails(parts, key, summary = "Chi tiết kỹ thuật") {
  const text = parts.filter(Boolean).join(" · ");
  return text ? `<details class="tech-details" data-open-key="${h(key)}"><summary>${h(summary)}</summary><span class="mono">${h(text)}</span></details>` : "";
}

function registeredSection(m) {
  const rs = m.s.registered_sync || {};
  const rows = m.registered;
  const prov = [
    `Đọc lần cuối ${fmtClock(rs.last_attempt_at)}`,
    rs.valid ? `${rs.row_count} dòng hợp lệ` : `không hợp lệ${rs.error ? `: ${rs.error}` : ""}`,
  ].filter(Boolean);
  const total = rows.reduce((sum, c) => sum + (Number(c.credits) || 0), 0);
  const hideReal = m.destructiveAllLocked;
  const body = rows.length
    ? `<div class="table-wrap" data-scroll-key="registered-table"><table class="data-table">
        <thead><tr><th>Mã lớp</th><th>Môn</th><th>Loại</th><th class="num">TC</th><th>Lịch</th><th>Trong lịch chính</th>${hideReal ? "" : `<th class="col-real">Gửi thật</th>`}</tr></thead>
        <tbody>${rows
          .map((c) => {
            const cls = m.classById.get(c.class_id) || c;
            const ref = m.itemOf(c.class_id);
            return `<tr${cls.parse_ok ? "" : ` class="row-unparsed"`}>
              <td class="mono">${h(c.class_id)}</td>
              <td>${h(c.course_name)}${cls.is_parent_child ? `<div class="cell-notes">${parentChildNote(cls)}</div>` : ""}</td>
              <td>${c.regist_type ? `<span class="type-tag">${h(c.regist_type)}</span>` : `<span class="muted">—</span>`}</td>
              <td class="num">${h(c.credits)}</td>
              <td>${h(scheduleText(cls))}</td>
              <td>${planRef(m, c.class_id, " (lớp đã đăng ký)") || `<span class="muted">ngoài lịch</span>`}</td>
              ${hideReal ? "" : `<td class="col-real"><span class="action-sep">
                ${registeredWriteButton(m, "swap", cls, "Đổi lớp…", "Đổi lớp (khóa)", ref?.item.id)}
                ${registeredWriteButton(m, "drop", cls, "Hủy lớp…", "Hủy (khóa)", ref?.item.id)}
              </span></td>`}
            </tr>`;
          })
          .join("")}</tbody>
      </table></div>${hideReal ? `<p class="section-note muted">Hủy hoặc đổi lớp đã đăng ký làm trực tiếp trên portal.</p>` : ""}`
    : `<p class="section-empty">${rs.valid ? "Portal trả 0 lớp đã đăng ký (đọc hợp lệ khi cổng mở)." : "Chưa đọc được danh sách đã đăng ký, nên không coi là 0 lớp."}</p>`;
  return `
  <section class="section-block">
    <div class="section-head">
      <h2>Lớp đã đăng ký trên portal</h2>
      <span class="muted">${h(prov.join(" · "))}${rows.length ? ` · ${total} TC` : ""}</span>
      ${techDetails([rs.http_status != null ? `HTTP ${rs.http_status}` : ""], "registered-sync")}
      <span class="sum-spacer"></span>
      <button type="button" class="btn xs" data-act="sync-registered"${m.ui.busy.has("sync") ? " disabled" : ""}>${m.ui.busy.has("sync") ? "Đang đồng bộ…" : "Đồng bộ ngay"}</button>
    </div>
    ${body}
  </section>`;
}

function catalogRow(m, c) {
  if (typeof c === "string") return c;
  const sm = seatMeta(c);
  const conf = classConflicts(m, c);
  const inPlan = planRef(m, c.class_id);
  const danger = conf.some((x) => x.tone === "danger");
  const rowCls = !c.parse_ok ? "row-unparsed" : danger ? "row-conflict" : "";
  return `<tr${rowCls ? ` class="${rowCls}"` : ""}>
    <td class="mono">${h(c.class_id)}</td>
    <td>${h(scheduleText(c))}<div class="cell-sub">${h(c.professor ?? "—")}</div>${conf.length || c.is_parent_child ? `<div class="cell-notes">${parentChildNote(c)}${conf.map((x) => `<span class="opt-note ${x.tone}">${h(x.label)}</span>`).join("")}</div>` : ""}</td>
    <td class="num"><span class="seat seat-${sm.tone}" title="${h(sm.title)}">${h(sm.short)}</span>${ageSpan(null, null, { cid: c.class_id, watched: m.watched.has(c.class_id) })}</td>
    <td>${inPlan || (m.regSet.has(c.class_id) ? `<span class="muted">ngoài lịch</span>` : "")}</td>
    <td class="col-plan">${inPlan ? "" : `<span class="action-sep"><button type="button" class="btn xs" data-act="add-item" data-class="${h(c.class_id)}" aria-label="+ Mục mới ${h(c.class_id)}">+ Mục mới</button>${backupSelect(m, c, `cat-${c.regist_type ?? ""}-${c.class_id}`)}</span>`}</td>
    <td class="col-real">${registerButton(m, c, { compact: true, conflicts: conf })}</td>
  </tr>`;
}

export function catalogResults(m) {
  const { store } = m;
  const f = m.ui.catalog;
  const q = f.query.trim().toLowerCase();
  const day = f.day === "all" ? null : Number(f.day);
  const list = store.classes.filter((c) => {
    if (f.type !== "all" && c.regist_type !== f.type) return false;
    if (f.onlySeats && !(c.empty > 0)) return false;
    if (f.noConflict && !isConflictFree(m, c)) return false;
    if (day && !(c.slots || []).some((s) => s.day === day)) return false;
    if (q && !`${c.class_id} ${c.course_name} ${c.professor} ${c.course_id}`.toLowerCase().includes(q)) return false;
    return true;
  });
  const limit = f.limit || ROW_LIMIT;
  const shown = list.slice(0, limit);
  const byCourse = new Map();
  for (const c of shown) {
    if (!byCourse.has(c.course_id)) byCourse.set(c.course_id, []);
    byCourse.get(c.course_id).push(c);
  }
  const rows = [];
  for (const group of byCourse.values()) {
    const g = group[0];
    const head = `<tr class="group-row"><td colspan="6"><strong>${h(g.course_name)}</strong> <span class="mono muted">${h(g.course_id)}</span> · ${h(g.credits)} TC · ${h(g.group_path)} · <span class="type-tag">${h(g.regist_type)}</span></td></tr>`;
    rows.push(head);
    rows.push(...group);
  }
  const more = moreButton("cat-more", shown.length, list.length);
  const renderRow = (c) => catalogRow(m, c);
  return { rows, more, query: f.query, renderRow };
}

function catalogSection(m, results) {
  const { ui, store } = m;
  const f = ui.catalog;
  const types = store.catalogTypes || [];
  const countBy = new Map();
  for (const c of store.classes) countBy.set(c.regist_type, (countBy.get(c.regist_type) || 0) + 1);
  const failed = types.filter((t) => !t.ok);
  const lastFetch = Math.max(0, ...types.map((t) => t.fetched_at || 0));
  const courseCount = store.classes.length
    ? new Set(store.classes.map((c) => c.course_id)).size
    : types.reduce((sum, t) => sum + (t.course_count || 0), 0);
  const emptyMessage = store.classes.length ? "Không có lớp nào khớp bộ lọc."
    : failed.length ? "Chưa tải được đầy đủ danh mục. Bấm Làm mới danh mục để thử lại."
    : m.s.gate?.status === "closed"
      ? "Cổng đang đóng và chưa trả về lớp cho học kỳ này. Khi cổng mở, ứng dụng sẽ tải lại danh mục."
      : "Cổng chưa trả về lớp cho học kỳ này. Kiểm tra học kỳ hoặc bấm Làm mới danh mục.";

  const pills = [`<button type="button" class="type-pill${f.type === "all" ? " active" : ""}" data-act="cat-type" data-type="all">Tất cả <span class="mono">${store.classes.length}</span></button>`]
    .concat(
      types.map(
        (t) => `<button type="button" class="type-pill${f.type === t.code ? " active" : ""}${t.ok ? "" : " has-error"}" data-act="cat-type" data-type="${h(t.code)}" title="${h(t.name)}${t.ok ? "" : `: ${h(t.error)}`}">${h(t.code)} <span class="mono">${t.ok ? countBy.get(t.code) || 0 : "lỗi"}</span></button>`,
      ),
    )
    .join("");

  const { rows, more, renderRow } = results || catalogResults(m);
  return `
  <section class="section-block">
    <div class="section-head">
      <h2>Danh mục lớp được phép đăng ký</h2>
      <span class="muted">${courseCount} môn · ${store.classes.length} lớp · kéo lúc ${h(fmtClock(lastFetch || null))}</span>
      <span class="sum-spacer"></span>
      <button type="button" class="btn xs" data-act="refresh-classes"${ui.busy.has("refresh") ? " disabled" : ""}>${ui.busy.has("refresh") ? "Đang kéo lại…" : "Làm mới danh mục"}</button>
    </div>
    <div class="filter-bar">
      <div class="type-pills" role="group" aria-label="Loại đăng ký">${pills}</div>
      <label class="sr-only" for="cat-q">Tìm lớp</label>
      <input id="cat-q" class="input sm" type="search" placeholder="Tìm mã lớp, tên môn, giảng viên" value="${results ? "" : h(f.query)}" data-input="cat-query">
      <label class="sr-only" for="cat-day">Lọc theo thứ</label>
      <select id="cat-day" class="input sm" data-change="cat-day">
        <option value="all">Mọi thứ</option>
        ${DAYS.map((d) => `<option value="${d.id}"${String(f.day) === String(d.id) ? " selected" : ""}>${h(d.label)}</option>`).join("")}
      </select>
      <label class="toggle-inline"><input type="checkbox" id="cat-seats" data-change="cat-seats"${f.onlySeats ? " checked" : ""}> Chỉ lớp còn ghế</label>
      <label class="toggle-inline"><input type="checkbox" id="cat-noconf" data-change="cat-noconf"${f.noConflict ? " checked" : ""}> Không trùng lịch</label>
    </div>
    ${failed.map((t) => `<div class="inline-note danger">Loại ${h(t.code)} (${h(t.name)}) đọc lỗi: ${h(t.error)}. Các loại khác không bị ảnh hưởng. Bấm Làm mới danh mục để thử lại.</div>`).join("")}
    ${rows.length || results
      ? `<div class="table-wrap" data-scroll-key="catalog-table" data-result-table><table class="data-table catalog-table">
          <thead><tr><th>Lớp</th><th>Lịch · giảng viên</th><th class="num">Trống/tối đa · mẫu</th><th>Trong lịch</th><th class="col-plan">Kế hoạch (không gửi gì)</th><th class="col-real">Gửi thật</th></tr></thead>
          <tbody data-results>${results ? "" : rows.map(renderRow).join("")}</tbody>
        </table></div><div data-more>${results ? "" : more}</div>`
      : ""}
    ${!rows.length || results ? `<p class="section-empty" data-empty-results>${emptyMessage}</p>` : ""}
  </section>`;
}

export function renderCatalog(m, results) {
  return `<div class="scroll-view" data-scroll-key="catalog">${registeredSection(m)}${catalogSection(m, results)}</div>`;
}

// --- Attempt log ---------------------------------------------------------------------

const OUTCOMES = [
  ["all", "Tất cả"],
  ["inflight", "Đang gửi"],
  ["verified", "Đã xác nhận"],
  ["rejected", "Bị từ chối"],
  ["blocked", "Bot chặn"],
  ["unconfirmed", "Chưa rõ"],
];

function outcomeKey(a) {
  return a.outcome == null ? "inflight" : a.outcome;
}

export function renderLog(m) {
  const { ui, store } = m;
  const f = ui.log;
  const all = store.attempts;
  const counts = new Map();
  for (const a of all) counts.set(outcomeKey(a), (counts.get(outcomeKey(a)) || 0) + 1);

  const chains = new Map();
  for (const a of all) {
    const root = a.parent_attempt_id || a.attempt_id;
    if (!chains.has(root)) chains.set(root, []);
    chains.get(root).push(a);
  }
  const groups = [...chains.values()]
    .map((list) => list.sort((a, b) => (a.intent_at || 0) - (b.intent_at || 0)))
    .filter((list) => list.some((a) => (f.outcome === "all" || outcomeKey(a) === f.outcome) && (f.action === "all" || a.action === f.action)))
    .sort((a, b) => (b[b.length - 1].intent_at || 0) - (a[a.length - 1].intent_at || 0));

  const rowHtml = (a, idx, len) => {
    const om = outcomeMeta(a.outcome);
    const chained = len > 1;
    const dot = a.outcome === "verified" ? "ok" : a.outcome === "rejected" ? "danger" : a.outcome === "unconfirmed" ? "warn" : "";
    const item = a.item_id ? m.itemById(a.item_id) : null;
    const pending = a.outcome === "unconfirmed" && !a.reconciled;
    const canResolve = m.s?.gate ? !attemptTurnActive(a, m.s) : a.can_resolve_unconfirmed;
    return `<tr class="${chained ? "in-chain" : ""}${idx === len - 1 ? " chain-end" : ""}">
      <td class="chain-cell">${chained ? `<span class="chain-line${idx === 0 ? " first" : ""}${idx === len - 1 ? " last" : ""}"></span><span class="chain-dot ${dot}"></span>` : ""}<span class="mono">${h(a.fired_at ? formatTimeMs(a.fired_at) : `${formatTimeMs(a.intent_at)}`)}</span>${a.fired_at ? "" : `<div class="muted small">chưa rời máy</div>`}</td>
      <td>${h(triggerLabel(a.trigger))}</td>
      <td>${h(actionLabel(a.action))}</td>
      <td><span class="mono">${h(a.class_id)}</span><div class="muted small">${h(a.course_name)}</div></td>
      <td><span class="badge ${om.cls}" data-outcome="${h(om.code)}">${h(om.label)}</span></td>
      <td>${techDetails([a.http_status != null ? `HTTP ${a.http_status}` : "", a.latency_ms != null ? `${a.latency_ms} ms` : a.fired_at ? "đã gửi, chưa có độ trễ" : "chưa rời máy"], `log-${a.attempt_id}`, "Chi tiết")}</td>
      <td>${a.reconciled ? "Đã đối soát" : pending && canResolve ? attemptResolutionButtons(a.attempt_id)
        : pending ? `<span class="opt-note warn">Đang đối soát</span>` : ""}</td>
      <td class="msg-cell">${a.reason ? `<span class="verbatim">${h(a.reason)}</span>` : ""}</td>
      <td>${item ? `<button type="button" class="link-btn" data-act="show-item" data-item="${h(item.id)}" aria-label="${h(`#${item.position + 1} ${actionLabel(a.action)} ${a.class_id} ${formatTimeMs(a.fired_at || a.intent_at)}`)}">#${item.position + 1}</button>` : `<span class="muted">${a.item_id ? "đã gỡ" : "ngoài lịch"}</span>`}</td>
    </tr>`;
  };

  const body = groups
    .map((list) => {
      const head = list.length > 1
        ? `<tr class="group-row"><td colspan="10"><strong>Chuỗi ${list.length} bước</strong> · ${h(list.map((a) => actionLabel(a.action)).join(" → "))}${list[0].item_id && m.itemById(list[0].item_id) ? ` · mục #${m.itemById(list[0].item_id).position + 1}` : ""}</td></tr>`
        : "";
      return head + list.map((a, i) => rowHtml(a, i, list.length)).join("");
    })
    .join("");

  return `<div class="scroll-view" data-scroll-key="log">
  <section class="section-block">
    <div class="section-head">
      <h2>Nhật ký lần gửi</h2>
      <span class="muted">${all.length} lần · mới nhất trước · chuỗi đổi lớp gom theo lệnh mở đầu</span>
    </div>
    <div class="filter-bar">
      <div class="type-pills" role="group" aria-label="Lọc theo kết quả">
        ${OUTCOMES.map(([k, label]) => `<button type="button" class="type-pill${f.outcome === k ? " active" : ""}" data-act="log-outcome" data-outcome="${k}">${h(label)} <span class="mono">${k === "all" ? all.length : counts.get(k) || 0}</span></button>`).join("")}
      </div>
      <label class="sr-only" for="log-action">Lọc theo lệnh</label>
      <select id="log-action" class="input sm" data-change="log-action">
        <option value="all">Mọi lệnh</option>
        ${["regist", "remove", "transfer"].map((a) => `<option value="${a}"${f.action === a ? " selected" : ""}>${h(actionLabel(a))}</option>`).join("")}
      </select>
    </div>
    <dl class="outcome-legend">
      <div><dt><span class="badge verified">Đã xác nhận</span></dt><dd>đọc lại danh sách lớp đã đăng ký và thấy đúng lớp trên portal</dd></div>
      <div><dt><span class="badge rejected">Bị từ chối</span></dt><dd>portal từ chối, kèm nguyên văn</dd></div>
      <div><dt><span class="badge blocked">Bot chặn</span></dt><dd>bot tự chặn, lệnh chưa rời máy</dd></div>
      <div><dt><span class="badge unconfirmed">Chưa rõ</span></dt><dd>đã gửi, chưa biết kết quả. Có thể đã thành công: đừng đăng ký lại</dd></div>
    </dl>
    ${groups.length
      ? `<div class="table-wrap" data-scroll-key="log-table"><table class="data-table log-table">
          <thead><tr><th>Giờ gửi</th><th>Nguồn</th><th>Lệnh</th><th>Lớp</th><th>Kết quả</th><th>Kỹ thuật</th><th>Đối soát</th><th>Thông điệp</th><th>Mục</th></tr></thead>
          <tbody>${body}</tbody>
        </table></div>`
      : `<p class="section-empty">${all.length ? "Không có lần gửi nào khớp bộ lọc." : "Chưa có lần gửi nào. Bot ghi lại ở đây mọi lệnh đăng ký, hủy, chuyển lớp, kể cả lệnh bị tự chặn."}</p>`}
  </section>
</div>`;
}

// --- Settings ------------------------------------------------------------------------

function secretField(id, label, configured, placeholder) {
  return `<div class="field-col">
    <div class="field-row-head"><label class="field-label" for="${id}">${h(label)}</label><span class="field-help">${configured ? "Đã lưu" : "Chưa cấu hình"}</span></div>
    <div class="secret-row">
      <input id="${id}" class="input" type="password" autocomplete="off" placeholder="${h(configured ? "Đã lưu, nhập để thay" : placeholder)}" data-draft data-key="${h(id)}">
      <button type="button" class="btn" data-act="save-secret" data-key="${id}" aria-label="${h(`Lưu ${label}`)}">Lưu</button>
      ${configured ? `<button type="button" class="btn ghost" data-act="clear-secret" data-key="${id}" aria-label="${h(`Xóa ${label}`)}">Xóa</button>` : ""}
    </div>
  </div>`;
}

export function renderSettings(m) {
  const { s, ui } = m;
  const st = s.settings || {};
  const sess = s.session || {};
  const sm = m.creditView.scheduleMeta;
  const perm = typeof Notification === "undefined" ? "unsupported" : Notification.permission;
  const permText = { granted: "đã cho phép", denied: "bị chặn trong trình duyệt", default: "chưa hỏi", unsupported: "trình duyệt không hỗ trợ" }[perm];
  const results = ui.notifyResults;
  const schedSummary = sm.valid
    ? `Đợt 1 (18 TC): từ ${sm.round1Label} · Mở 25 TC: từ ${sm.round2Label}`
    : "Đang dùng mặc định 18 tín chỉ";
  const check = (id, key, val, label, help = "") => `<div class="field-row">
      <div class="field-col"><label class="field-label" for="${id}">${h(label)}</label>${help ? `<span class="field-help">${h(help)}</span>` : ""}</div>
      <input id="${id}" type="checkbox" class="check" data-change="setting-bool" data-key="${key}"${val ? " checked" : ""}>
    </div>`;

  return `<div class="scroll-view" data-scroll-key="settings">
  <div class="settings-grid">
    <section class="section-block">
      <div class="section-head"><h2>Phiên đăng nhập</h2></div>
      <div class="settings-body">
        <div class="field-row"><div class="field-col"><span class="field-label">Tài khoản</span><span class="field-help">${h(sess.username)} · ${h(sess.full_name)}</span></div>
          <button type="button" class="btn danger-outline" data-act="logout">Đăng xuất…</button></div>
        ${(sess.study_programs || []).length > 1 ? `<div class="field-row"><label class="field-label" for="set-program">Chương trình đào tạo</label>
          <select id="set-program" class="input" data-change="set-program">${sess.study_programs.map((p) => `<option value="${h(p.id)}"${p.id === sess.active_study_program_id ? " selected" : ""}>${h(p.name)}</option>`).join("")}</select></div>` : ""}
      </div>
    </section>

    <section class="section-block">
      <div class="section-head"><h2>Đăng ký</h2></div>
      <div class="settings-body">
        <div class="field-row"><div class="field-col"><span class="field-label">Lịch đăng ký (18 → 25 tín chỉ)</span><span class="field-help">${h(schedSummary)}</span></div>
          <button type="button" class="btn" data-act="open-credit-schedule">Lịch đăng ký…</button></div>
        ${check("set-precheck", "precheck_auto", st.precheck_auto, "Hỏi server trước khi tự đăng ký", "Bật: hỏi server xem lớp còn chỗ trước mỗi lệnh tự động (an toàn hơn nhưng thêm một lượt gọi). Tắt: gửi thẳng để nhanh hơn.")}
      </div>
    </section>

    <section class="section-block">
      <div class="section-head"><h2>Thông báo</h2><span class="sum-spacer"></span>
        <button type="button" class="btn xs" data-act="notify-test"${ui.busy.has("notify") ? " disabled" : ""}>${ui.busy.has("notify") ? "Đang gửi…" : "Gửi tin thử"}</button></div>
      <div class="settings-body">
        ${check("set-browser", "browser_notify_enabled", st.browser_notify_enabled, "Thông báo trình duyệt", `Quyền: ${permText}.`)}
        ${perm === "default" ? `<div><button type="button" class="btn xs" data-act="notify-permission">Xin quyền thông báo</button></div>` : ""}
        ${check("set-sound", "sound_enabled", st.sound_enabled, "Âm thanh")}
        ${secretField("telegram_bot_token", "Telegram: token bot", st.telegram?.configured, "Dán token từ BotFather")}
        <div class="field-col">
          <div class="field-row-head"><label class="field-label" for="set-chat">Telegram: chat ID</label><span class="field-help">${st.telegram?.chat_id_masked ? `Đang dùng ${h(st.telegram.chat_id_masked)}` : "Chưa có"}</span></div>
          <div class="secret-row"><input id="set-chat" class="input" type="text" inputmode="numeric" placeholder="Nhập chat ID mới" data-draft>
            <button type="button" class="btn" data-act="save-secret" data-key="telegram_chat_id" aria-label="Lưu Telegram: chat ID">Lưu</button>
            ${st.telegram?.chat_id_masked ? `<button type="button" class="btn ghost" data-act="clear-secret" data-key="telegram_chat_id" aria-label="Xóa Telegram: chat ID">Xóa</button>` : ""}</div></div>
        ${secretField("discord_webhook_url", "Discord: webhook", st.discord?.configured, "Dán URL webhook")}
        ${results ? `<ul class="notify-results">${results.map((r) => `<li class="${r.ok ? "ok" : "fail"}"><strong>${h(r.channel)}</strong>: ${r.ok ? "đã gửi" : "không gửi được"}. ${h(r.detail)}</li>`).join("")}</ul>` : ""}
      </div>
    </section>
  </div>
  <p class="settings-foot muted">Kế hoạch, nhật ký và cài đặt lưu trong SQLite trên máy này.</p>
</div>`;
}
