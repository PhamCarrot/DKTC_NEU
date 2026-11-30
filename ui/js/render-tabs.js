import { DAYS, actionLabel, outcomeMeta, triggerLabel } from "./schedule.js";
import {
  ageSpan,
  classConflicts,
  classWriteBlock,
  fmtClock,
  formatTimeMs,
  h,
  scheduleText,
  seatMeta,
  semesterLabel,
  shortCid,
} from "./model.js";
import { semesterOptions } from "./render-header.js";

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

export function registerButton(m, cls, { itemId = null, compact = false } = {}) {
  if (m.regSet.has(cls.class_id)) return `<span class="badge done">Đã ĐK</span>`;
  const block = classWriteBlock(m, cls);
  const reason = !m.write.register.ok ? m.write.register.reason : block;
  const conflicts = classConflicts(m, cls);
  const risky = conflicts.some((c) => c.tone === "danger") || cls.empty === 0;
  const label = compact ? "ĐK ngay" : "Đăng ký ngay";
  const tone = risky ? " warn" : "";
  const title = reason || (risky ? "Có trùng lịch hoặc hết ghế. Server sẽ được hỏi trước khi gửi." : "Hỏi server (CheckExitsRegist) trước, rồi mới gửi lệnh thật.");
  return `<button type="button" class="btn xs${tone}" data-act="register" data-class="${h(cls.class_id)}"${itemId ? ` data-item="${h(itemId)}"` : ""}${reason ? " disabled" : ""} title="${h(title)}">${label}${risky && !reason ? " (rủi ro)" : ""}</button>`;
}

function lockedButton(m, act, cls, label, lockedLabel, extra = "") {
  const w = act === "drop" ? m.write.drop : m.write.drop.locked && m.write.transfer.locked ? m.write.transfer : { locked: false };
  if (w.locked) {
    return `<button type="button" class="btn xs locked" data-act="${act}" data-class="${h(cls.class_id)}" ${extra} title="Khóa cứng trong code tới khi có mẫu request thật (H4/H5). Bấm để xem giải thích.">${lockedLabel}</button>`;
  }
  return `<button type="button" class="btn xs ${act === "drop" ? "danger-outline" : ""}" data-act="${act}" data-class="${h(cls.class_id)}" ${extra}>${label}</button>`;
}

function planRef(m, cid) {
  const ref = m.itemOf(cid);
  if (!ref) return "";
  const r = ref.opt.rank === 0 ? "chính" : `DP${ref.opt.rank}`;
  return `<button type="button" class="link-btn" data-act="show-item" data-item="${h(ref.item.id)}">#${ref.item.position + 1} ${r}</button>`;
}

// --- Catalog & registered ----------------------------------------------------------

function registeredSection(m) {
  const rs = m.s.registered_sync || {};
  const rows = m.registered;
  const prov = [
    `Đọc lần cuối ${fmtClock(rs.last_attempt_at)}`,
    rs.http_status != null ? `HTTP ${rs.http_status}` : "",
    rs.valid ? `${rs.row_count} dòng hợp lệ` : `không hợp lệ${rs.error ? `: ${rs.error}` : ""}`,
  ].filter(Boolean);
  const total = rows.reduce((sum, c) => sum + (Number(c.credits) || 0), 0);
  const body = rows.length
    ? `<table class="data-table">
        <thead><tr><th>Mã lớp</th><th>Môn</th><th>Loại</th><th class="num">TC</th><th>Lịch</th><th>Trong lịch chính</th><th class="col-real">Gửi thật</th></tr></thead>
        <tbody>${rows
          .map((c) => {
            const cls = m.classById.get(c.class_id) || c;
            const ref = m.itemOf(c.class_id);
            return `<tr${cls.parse_ok ? "" : ` class="row-unparsed"`}>
              <td class="mono">${h(c.class_id)}</td>
              <td>${h(c.course_name)}</td>
              <td><span class="type-tag">${h(c.regist_type)}</span></td>
              <td class="num">${h(c.credits)}</td>
              <td>${h(scheduleText(cls))}</td>
              <td>${planRef(m, c.class_id) || `<span class="muted">ngoài lịch</span>`}</td>
              <td class="col-real"><span class="action-sep">
                ${lockedButton(m, "swap", cls, "Đổi lớp…", "Đổi lớp (khóa)", ref ? `data-item="${h(ref.item.id)}"` : "")}
                ${lockedButton(m, "drop", cls, "Hủy lớp…", "Hủy (khóa)", ref ? `data-item="${h(ref.item.id)}"` : "")}
              </span></td>
            </tr>`;
          })
          .join("")}</tbody>
      </table>`
    : `<p class="section-empty">${rs.valid ? "Portal trả 0 lớp đã đăng ký (đọc hợp lệ khi cổng mở)." : "Chưa đọc được danh sách đã đăng ký, nên không coi là 0 lớp."}</p>`;
  return `
  <section class="section-block">
    <div class="section-head">
      <h2>Lớp đã đăng ký trên portal</h2>
      <span class="muted">${h(prov.join(" · "))}${rows.length ? ` · ${total} TC` : ""}</span>
      <span class="sum-spacer"></span>
      <button type="button" class="btn xs" data-act="sync-registered"${m.ui.busy.has("sync") ? " disabled" : ""}>${m.ui.busy.has("sync") ? "Đang đồng bộ…" : "Đồng bộ ngay"}</button>
    </div>
    ${body}
  </section>`;
}

function catalogSection(m) {
  const { ui, store } = m;
  const f = ui.catalog;
  const types = store.catalogTypes || [];
  const countBy = new Map();
  for (const c of store.classes) countBy.set(c.regist_type, (countBy.get(c.regist_type) || 0) + 1);
  const q = f.query.trim().toLowerCase();
  const day = f.day === "all" ? null : Number(f.day);
  const list = store.classes.filter((c) => {
    if (f.type !== "all" && c.regist_type !== f.type) return false;
    if (f.onlySeats && !(c.empty > 0)) return false;
    if (day && !(c.slots || []).some((s) => s.day === day)) return false;
    if (q && !`${c.class_id} ${c.course_name} ${c.professor} ${c.course_id}`.toLowerCase().includes(q)) return false;
    return true;
  });
  const byCourse = new Map();
  for (const c of list) {
    if (!byCourse.has(c.course_id)) byCourse.set(c.course_id, []);
    byCourse.get(c.course_id).push(c);
  }
  const failed = types.filter((t) => !t.ok);
  const lastFetch = Math.max(0, ...types.map((t) => t.fetched_at || 0));
  const courseCount = new Set(store.classes.map((c) => c.course_id)).size;

  const pills = [`<button type="button" class="type-pill${f.type === "all" ? " active" : ""}" data-act="cat-type" data-type="all">Tất cả <span class="mono">${store.classes.length}</span></button>`]
    .concat(
      types.map(
        (t) => `<button type="button" class="type-pill${f.type === t.code ? " active" : ""}${t.ok ? "" : " has-error"}" data-act="cat-type" data-type="${h(t.code)}" title="${h(t.name)}${t.ok ? "" : `: ${t.error}`}">${h(t.code)} <span class="mono">${t.ok ? countBy.get(t.code) || 0 : "lỗi"}</span></button>`,
      ),
    )
    .join("");

  const rows = [...byCourse.values()]
    .map((group) => {
      const g = group[0];
      const head = `<tr class="group-row"><td colspan="6"><strong>${h(g.course_name)}</strong> <span class="mono muted">${h(g.course_id)}</span> · ${h(g.credits)} TC · ${h(g.group_path)} · <span class="type-tag">${h(g.regist_type)}</span></td></tr>`;
      const body = group
        .map((c) => {
          const sm = seatMeta(c);
          const conf = classConflicts(m, c);
          const inPlan = planRef(m, c.class_id);
          const danger = conf.some((x) => x.tone === "danger");
          const rowCls = !c.parse_ok ? "row-unparsed" : danger ? "row-conflict" : "";
          return `<tr${rowCls ? ` class="${rowCls}"` : ""}>
            <td class="mono">${h(c.class_id)}</td>
            <td>${h(scheduleText(c))}<div class="cell-sub">${h(c.professor)}</div>${conf.length ? `<div class="cell-notes">${conf.map((x) => `<span class="opt-note ${x.tone}">${h(x.label)}</span>`).join("")}</div>` : ""}</td>
            <td class="num"><span class="seat seat-${sm.tone}" title="${h(sm.title)}">${h(sm.short)}</span>${ageSpan(c.updated_at, m.staleAfter(c), { cid: c.class_id })}</td>
            <td>${inPlan || (m.regSet.has(c.class_id) ? `<span class="muted">ngoài lịch</span>` : "")}</td>
            <td class="col-plan">${inPlan ? "" : `<span class="action-sep"><button type="button" class="btn xs" data-act="add-item" data-class="${h(c.class_id)}">+ Mục mới</button>${backupSelect(m, c, `cat-${c.class_id}`)}</span>`}</td>
            <td class="col-real">${registerButton(m, c, { compact: true })}</td>
          </tr>`;
        })
        .join("");
      return head + body;
    })
    .join("");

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
      <input id="cat-q" class="input sm" type="search" placeholder="Tìm mã lớp, tên môn, giảng viên" value="${h(f.query)}" data-input="cat-query">
      <label class="sr-only" for="cat-day">Lọc theo thứ</label>
      <select id="cat-day" class="input sm" data-change="cat-day">
        <option value="all">Mọi thứ</option>
        ${DAYS.map((d) => `<option value="${d.id}"${String(f.day) === String(d.id) ? " selected" : ""}>${h(d.label)}</option>`).join("")}
      </select>
      <label class="toggle-inline"><input type="checkbox" id="cat-seats" data-change="cat-seats"${f.onlySeats ? " checked" : ""}> Chỉ lớp còn ghế</label>
    </div>
    ${failed.map((t) => `<div class="inline-note danger">Loại ${h(t.code)} (${h(t.name)}) đọc lỗi: ${h(t.error)}. Các loại khác không bị ảnh hưởng. Bấm Làm mới danh mục để thử lại.</div>`).join("")}
    ${list.length
      ? `<table class="data-table catalog-table">
          <thead><tr><th>Lớp</th><th>Lịch · giảng viên</th><th class="num">Trống/tối đa · mẫu</th><th>Trong lịch</th><th class="col-plan">Kế hoạch (không gửi gì)</th><th class="col-real">Gửi thật</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>`
      : `<p class="section-empty">Không có lớp nào khớp bộ lọc.</p>`}
  </section>`;
}

export function renderCatalog(m) {
  return `<div class="scroll-view" data-scroll-key="catalog">${registeredSection(m)}${catalogSection(m)}</div>`;
}

// --- Attempt log ---------------------------------------------------------------------

const OUTCOMES = [
  ["all", "Tất cả"],
  ["inflight", "Đang gửi"],
  ["verified", "verified"],
  ["rejected", "rejected"],
  ["blocked", "blocked"],
  ["unconfirmed", "unconfirmed"],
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
    return `<tr class="${chained ? "in-chain" : ""}${idx === len - 1 ? " chain-end" : ""}">
      <td class="chain-cell">${chained ? `<span class="chain-line${idx === 0 ? " first" : ""}${idx === len - 1 ? " last" : ""}"></span><span class="chain-dot ${dot}"></span>` : ""}<span class="mono">${h(a.fired_at ? formatTimeMs(a.fired_at) : `${formatTimeMs(a.intent_at)}`)}</span>${a.fired_at ? "" : `<div class="muted small">chưa rời máy</div>`}</td>
      <td>${h(triggerLabel(a.trigger))}</td>
      <td>${h(actionLabel(a.action))}</td>
      <td><span class="mono">${h(a.class_id)}</span><div class="muted small">${h(a.course_name)}</div></td>
      <td><span class="badge ${om.cls}">${h(om.label)}</span></td>
      <td class="num mono">${a.http_status ?? ""}</td>
      <td class="num mono">${a.fired_at && a.latency_ms != null ? `${a.latency_ms} ms` : ""}</td>
      <td>${a.reconciled ? "Đã đối soát" : a.outcome === "unconfirmed" ? `<span class="opt-note warn">Đang đối soát</span>` : ""}</td>
      <td class="msg-cell">${a.reason ? `<span class="verbatim">${h(a.reason)}</span>` : ""}</td>
      <td>${item ? `<button type="button" class="link-btn" data-act="show-item" data-item="${h(item.id)}">#${item.position + 1}</button>` : `<span class="muted">${a.item_id ? "đã gỡ" : "ngoài lịch"}</span>`}</td>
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
      <div><dt><span class="badge verified">verified</span></dt><dd>readback thấy đúng lớp trên portal</dd></div>
      <div><dt><span class="badge rejected">rejected</span></dt><dd>portal từ chối, kèm nguyên văn</dd></div>
      <div><dt><span class="badge blocked">blocked</span></dt><dd>bot tự chặn, lệnh chưa rời máy</dd></div>
      <div><dt><span class="badge unconfirmed">unconfirmed</span></dt><dd>đã gửi, chưa biết kết quả. Có thể đã thành công: đừng đăng ký lại</dd></div>
    </dl>
    ${groups.length
      ? `<table class="data-table log-table">
          <thead><tr><th>Giờ gửi</th><th>Nguồn</th><th>Lệnh</th><th>Lớp</th><th>Kết quả</th><th class="num">HTTP</th><th class="num">Độ trễ</th><th>Đối soát</th><th>Thông điệp (nguyên văn)</th><th>Mục</th></tr></thead>
          <tbody>${body}</tbody>
        </table>`
      : `<p class="section-empty">${all.length ? "Không có lần gửi nào khớp bộ lọc." : "Chưa có lần gửi nào. Bot ghi lại ở đây mọi lệnh đăng ký, hủy, chuyển lớp, kể cả lệnh bị tự chặn."}</p>`}
  </section>
</div>`;
}

// --- Settings ------------------------------------------------------------------------

function secretField(id, label, configured, placeholder, help) {
  return `<div class="field-col">
    <label class="field-label" for="${id}">${h(label)}</label>
    <div class="secret-row">
      <input id="${id}" class="input" type="password" autocomplete="off" placeholder="${h(configured ? "Đã lưu, nhập để thay" : placeholder)}" data-input="secret" data-key="${id}">
      <button type="button" class="btn" data-act="save-secret" data-key="${id}">Lưu</button>
      ${configured ? `<button type="button" class="btn ghost" data-act="clear-secret" data-key="${id}">Xóa</button>` : ""}
    </div>
    <span class="field-help">${configured ? "Đang lưu trong Windows Credential Manager. Giá trị cũ không bao giờ được hiển thị lại." : h(help)}</span>
  </div>`;
}

export function renderSettings(m) {
  const { s, ui, store } = m;
  const st = s.settings || {};
  const sess = s.session || {};
  const caps = s.capabilities || {};
  const gateOpen = s.gate?.status === "open";
  const perm = typeof Notification === "undefined" ? "unsupported" : Notification.permission;
  const permText = { granted: "đã cho phép", denied: "bị chặn trong trình duyệt", default: "chưa hỏi", unsupported: "trình duyệt không hỗ trợ" }[perm];
  const results = ui.notifyResults;
  const num = (id, key, val, min, max, label, help) => `<div class="field-row">
      <div class="field-col"><label class="field-label" for="${id}">${h(label)}</label><span class="field-help">${h(help)}</span></div>
      <input id="${id}" class="input num-input" type="number" min="${min}" max="${max}" step="1" value="${h(val)}" data-change="setting-num" data-key="${key}">
    </div>`;
  const check = (id, key, val, label, help) => `<div class="field-row">
      <div class="field-col"><label class="field-label" for="${id}">${h(label)}</label><span class="field-help">${h(help)}</span></div>
      <input id="${id}" type="checkbox" class="check" data-change="setting-bool" data-key="${key}"${val ? " checked" : ""}>
    </div>`;

  return `<div class="scroll-view" data-scroll-key="settings">
  <div class="settings-grid">
    <section class="section-block">
      <div class="section-head"><h2>Phiên và học kỳ</h2></div>
      <div class="settings-body">
        <div class="field-row"><div class="field-col"><span class="field-label">Tài khoản</span><span class="field-help">${h(sess.username)} · ${h(sess.full_name)} · mật khẩu lưu trong Windows Credential Manager</span></div>
          <button type="button" class="btn danger-outline" data-act="logout">Đăng xuất…</button></div>
        ${(sess.study_programs || []).length > 1 ? `<div class="field-row"><div class="field-col"><label class="field-label" for="set-program">Chương trình đào tạo</label><span class="field-help">Danh mục lớp kéo theo chương trình này.</span></div>
          <select id="set-program" class="input" data-change="set-program">${sess.study_programs.map((p) => `<option value="${h(p.id)}"${p.id === sess.active_study_program_id ? " selected" : ""}>${h(p.name)}</option>`).join("")}</select></div>` : ""}
        <div class="field-row"><div class="field-col"><label class="field-label" for="set-sem">Học kỳ đang soạn</label><span class="field-help">${gateOpen ? "Cổng đang mở nên học kỳ lấy theo quota, không đổi được." : "Khi cổng mở, bot đối chiếu với quota; lệch học kỳ thì khóa lệnh ghi."}</span></div>
          <select id="set-sem" class="input" data-change="set-semester"${gateOpen ? " disabled" : ""}>${semesterOptions(store.semesters, s.semester)}</select></div>
      </div>
    </section>

    <section class="section-block">
      <div class="section-head"><h2>Tự đăng ký và giới hạn</h2></div>
      <div class="settings-body">
        <div class="field-row"><div class="field-col"><span class="field-label">Tự đăng ký (công tắc chung)</span><span class="field-help">Bật: bot được gửi lệnh đăng ký thật cho mục ở chế độ Tự động, kể cả lần mở cổng đầu tiên. Tắt có hiệu lực ngay.</span></div>
          <button type="button" class="btn ghost switch-row${st.auto_register_enabled ? " on" : ""}" data-act="toggle-auto" aria-pressed="${!!st.auto_register_enabled}"><span class="switch-line"><span class="switch" aria-hidden="true"><span class="switch-thumb"></span></span><span class="switch-text">${st.auto_register_enabled ? "BẬT" : "TẮT"}</span></span></button></div>
        ${num("set-cap", "credit_cap", st.credit_cap, 1, 40, "Trần tín chỉ", "Bot không gửi lệnh làm tổng vượt trần khi biết số đã dùng.")}
        ${num("set-rps", "max_req_per_sec", st.max_req_per_sec, 1, 10, "Trần request mỗi giây", "Trần cứng tới portal, tối đa 10. Trần động có thể thấp hơn khi portal chậm.")}
        ${num("set-conc", "gate_concurrency", st.gate_concurrency, 1, 6, "Lệnh song song khi cổng mở", "Số lệnh đăng ký đang bay cùng lúc lúc mở cổng.")}
        ${check("set-precheck", "precheck_auto", st.precheck_auto, "Hỏi server trước ở đường tự động", "Mặc định tắt để nhanh hơn một lượt gọi. Bật nếu thấy server không tự chặn trùng lịch (H8).")}
      </div>
    </section>

    <section class="section-block">
      <div class="section-head"><h2>Thông báo</h2><span class="sum-spacer"></span>
        <button type="button" class="btn xs" data-act="notify-test"${ui.busy.has("notify") ? " disabled" : ""}>${ui.busy.has("notify") ? "Đang gửi…" : "Gửi tin thử"}</button></div>
      <div class="settings-body">
        ${check("set-browser", "browser_notify_enabled", st.browser_notify_enabled, "Thông báo trình duyệt", `Quyền: ${permText}.`)}
        ${perm === "default" ? `<div><button type="button" class="btn xs" data-act="notify-permission">Xin quyền thông báo</button></div>` : ""}
        ${check("set-sound", "sound_enabled", st.sound_enabled, "Âm thanh", "Phát âm báo khi có ghế, đăng ký xong, bị từ chối hoặc mất lớp.")}
        ${secretField("telegram_bot_token", "Telegram: token bot", st.telegram?.configured, "Dán token từ BotFather", "Chưa cấu hình.")}
        <div class="field-row"><div class="field-col"><label class="field-label" for="set-chat">Telegram: chat ID</label><span class="field-help">${st.telegram?.chat_id_masked ? `Đang dùng ${h(st.telegram.chat_id_masked)}` : "Chưa có"}</span></div>
          <input id="set-chat" class="input" type="text" inputmode="numeric" placeholder="Nhập chat ID mới" data-change="setting-chat"></div>
        ${secretField("discord_webhook_url", "Discord: webhook", st.discord?.configured, "Dán URL webhook", "Chưa cấu hình.")}
        ${results ? `<ul class="notify-results">${results.map((r) => `<li class="${r.ok ? "ok" : "fail"}"><strong>${h(r.channel)}</strong>: ${r.ok ? "đã gửi" : "không gửi được"}. ${h(r.detail)}</li>`).join("")}</ul>` : ""}
      </div>
    </section>

    <section class="section-block">
      <div class="section-head"><h2>Quyền lệnh ghi tới portal</h2><span class="muted">chỉ đọc</span></div>
      <div class="settings-body">
        <table class="data-table perm-table">
          <tbody>
            <tr><td>Đăng ký</td><td>${caps.register_enabled ? `<span class="badge done">Sẵn sàng</span>` : `<span class="badge paused">Tắt</span>`}</td><td class="muted">${h(m.write.register.ok ? "Cổng đang cho phép." : m.write.register.reason || "")}</td></tr>
            <tr><td>Hủy lớp (H4)</td><td>${caps.drop_enabled ? `<span class="badge held">Mở</span>` : `<span class="badge paused">Khóa cứng trong code</span>`}</td><td class="muted">Chưa có mẫu request hủy thật.</td></tr>
            <tr><td>Chuyển lớp (H5)</td><td>${caps.transfer_enabled ? `<span class="badge held">Mở</span>` : `<span class="badge paused">Khóa cứng trong code</span>`}</td><td class="muted">Chưa có mẫu request chuyển lớp thật.</td></tr>
          </tbody>
        </table>
        <p class="field-help">${h(caps.lock_reason || "Trạng thái quyền do backend báo.")} Không có công tắc nào trong giao diện hay trong cài đặt mở được hai quyền này. Trong lúc khóa, “Tự đổi về lớp chính” của từng mục chỉ được lưu sẵn, chưa chạy.</p>
      </div>
    </section>
  </div>
  <p class="settings-foot muted">Học kỳ: ${h(semesterLabel(s.semester))} · Kế hoạch, nhật ký và cài đặt nằm ở server (SQLite). Trình duyệt chỉ nhớ lựa chọn sáng/tối.</p>
</div>`;
}
