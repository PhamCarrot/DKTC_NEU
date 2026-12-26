import { attemptResolutionButtons, canResolvePlanItem, gateMeta, h } from "./model.js";
import { attemptTurnActive } from "./schedule.js";

export function semesterOptions(semesters, current) {
  const curKey = current?.semester_key || "";
  const opts = [];
  if (!curKey) opts.push(`<option value="" selected disabled>Chọn học kỳ</option>`);
  for (const year of semesters?.years || []) {
    for (const term of semesters?.terms || []) {
      const key = `${year}|${term.id}`;
      opts.push(`<option value="${h(key)}"${key === curKey ? " selected" : ""}>${h(term.id)} · ${h(year)}</option>`);
    }
  }
  return opts.join("");
}

function renderThemeControl(theme) {
  const isDark = theme === "dark";
  return `<div class="seg-toggle theme-toggle" role="group" aria-label="Giao diện">
    <button type="button" class="${!isDark ? "active" : ""}" data-act="set-theme" data-theme="light" aria-pressed="${!isDark}">Sáng</button>
    <button type="button" class="${isDark ? "active" : ""}" data-act="set-theme" data-theme="dark" aria-pressed="${isDark}">Tối</button>
  </div>`;
}

/** One status line in the sidebar. Calm states are plain text; states that need attention become a tag. */
function prop(label, meta, act, extra = "") {
  const value = meta.tone === "warn" || meta.tone === "danger"
    ? `<span class="tag ${meta.tone === "danger" ? "red" : "yellow"}">${h(meta.text)}</span>`
    : `<span class="prop-v${meta.tone === "ok" ? " is-ok" : ""}">${h(meta.text)}</span>`;
  return `<div class="prop-row">
    <button type="button" class="prop" data-act="${act}" title="Bấm để xem chi tiết">
      <span class="prop-k">${h(label)}</span>${value}
    </button>${extra}
  </div>`;
}

export function renderSidebar(m) {
  const { s, ui, store } = m;
  const sess = s.session || {};
  const gateOpen = s.gate?.status === "open";
  const auto = !m.readOnly && !!s.settings?.auto_register_enabled;
  const unconfirmed = store.attempts.filter((a) => a.outcome === "unconfirmed" && !a.reconciled).length;
  const inflight = store.attempts.filter((a) => a.outcome == null).length;
  const catalogErr = (store.catalogTypes || []).some((t) => !t.ok);
  const logCount = [
    inflight ? `<span class="tag blue" title="${inflight} lệnh đang chờ phản hồi">${inflight} đang gửi</span>` : "",
    unconfirmed ? `<span class="tag yellow" title="${unconfirmed} lần gửi chưa rõ kết quả">${unconfirmed} chưa rõ</span>` : "",
  ].join("");
  const tabs = [
    ["plan", "1", "Lịch & kế hoạch", ""],
    ["catalog", "2", "Danh mục & đã ĐK", catalogErr ? `<span class="tag red" title="Có loại đăng ký đọc lỗi">lỗi</span>` : ""],
    ["log", "3", "Nhật ký gửi", logCount],
    ["settings", "4", "Cài đặt", ""],
  ];

  return `
  <div class="side-head">
    ${m.readOnly ? `<div class="side-brand"><div class="brand">DKTC_NEU</div><span class="tag yellow" title="App đang chạy với --read-only. Mọi lệnh ghi tới portal đều bị chặn.">Chỉ đọc</span></div>` : `<div class="brand">DKTC_NEU</div>`}
    <div class="side-account" title="${h(sess.full_name || "")}">${h(sess.username || "")} · ${h(sess.full_name || "")}</div>
    <label class="sr-only" for="sem-select">Học kỳ đang soạn</label>
    <select id="sem-select" class="side-select" data-change="set-semester" title="${gateOpen ? "Không đổi được học kỳ khi cổng đang mở" : "Học kỳ đang soạn lịch"}"${gateOpen ? " disabled" : ""}>
      ${semesterOptions(store.semesters, s.semester)}
    </select>
  </div>
  <nav class="side-nav" role="tablist" aria-label="Màn hình">
    ${tabs.map(([id, key, label, extra]) => {
      const active = ui.tab === id;
      return `
      <button type="button" id="tab-${id}" role="tab" class="nav-item${active ? " active" : ""}" aria-selected="${active}" aria-controls="r-main" tabindex="${active ? 0 : -1}" data-act="tab" data-tab="${id}" title="Phím ${key}">
        <span class="nav-label">${h(label)}</span>${extra}
      </button>`;
    }).join("")}
  </nav>
  <section class="side-section" aria-label="Trạng thái">
    <div class="side-label">Trạng thái</div>
    <div class="prop-row">
      <button type="button" id="master-switch" class="prop switch-row${auto ? " on" : ""}" data-act="toggle-auto" aria-pressed="${auto}"
        title="${m.readOnly ? "Không bật được tự đăng ký ở chế độ chỉ đọc (--read-only)." : auto ? "Bấm để tắt ngay. Bot vẫn canh và báo, không gửi lệnh tự động." : "Bấm để bật. Sẽ hỏi xác nhận trước."}"${m.readOnly ? " disabled" : ""}>
        <span class="prop-k">Tự đăng ký</span>
        <span class="switch-line"><span class="switch" aria-hidden="true"><span class="switch-thumb"></span></span><span class="switch-text">${auto ? "BẬT" : "TẮT"}</span></span>
      </button>
    </div>
    ${prop("Cổng", gateMeta(s.gate), "info-gate")}
  </section>
  <div class="side-foot">
    ${renderThemeControl(ui.theme)}
  </div>`;
}

export function renderLoginTopbar(m) {
  return `<span class="brand">DKTC_NEU</span>
    ${renderThemeControl(m.ui.theme)}`;
}

function alertActions(a, m) {
  const out = [];
  switch (a.action_hint) {
    case "bot_retry":
      out.push(`<button type="button" class="btn xs danger" data-act="bot-retry">Thử lại</button>`);
      break;
    case "gate_ack":
      out.push(a.kind === "semester_mismatch"
        ? `<button type="button" class="btn xs" data-act="ack-mismatch">Soạn theo ${h(m.s.gate?.term_id || "kỳ của cổng")}…</button>`
        : `<button type="button" class="btn xs danger" data-act="gate-ack">Xác nhận đợt ${h(m.s.gate?.turn_id || "mới")}</button>`);
      break;
    case "resume_or_pick_slot": {
      const item = m.s.plan?.find((it) => it.id === a.item_id);
      if (item) {
        out.push(`<button type="button" class="btn xs ghost" data-act="show-item" data-item="${h(item.id)}">Xem mục</button>`);
        out.push(`<button type="button" class="btn xs" data-act="pick-for-item" data-item="${h(item.id)}">Tìm lớp khác cùng ca</button>`);
        if (["stopped", "paused", "lost_seat"].includes(item.state)) {
          out.push(`<button type="button" class="btn xs primary" data-act="resume-item" data-item="${h(item.id)}">Tiếp tục canh</button>`);
        }
      }
      break;
    }
    case "resolve_unconfirmed": {
      const item = m.s.plan?.find((it) => it.id === a.item_id);
      const attempt = a.attempt_id || (!a.item_id && a.id.startsWith("unconfirmed-turn-")
        ? a.id.slice("unconfirmed-turn-".length) : null);
      if (item) {
        out.push(`<button type="button" class="btn xs ghost" data-act="show-item" data-item="${h(item.id)}">Xem mục</button>`);
        if (canResolvePlanItem(item, m.s.gate)) {
          out.push(`<button type="button" class="btn xs" data-act="resolve-unconfirmed" data-item="${h(item.id)}">Mở khóa (đã kiểm)</button>`);
        }
      }
      if (attempt && (!item || item.requires_attempt_resolution)) {
        const att = m.store.attempts?.find((row) => row.attempt_id === attempt)
          ?? m.s.recent_attempts?.find((row) => row.attempt_id === attempt);
        if (!att || (att.outcome === "unconfirmed" && !att.reconciled && !attemptTurnActive(att, m.s))) {
          out.push(attemptResolutionButtons(attempt));
        }
      }
      break;
    }
    case "relogin":
      out.push(`<button type="button" class="btn xs danger" data-act="relogin">Đăng nhập lại</button>`);
      break;
    default:
      break;
  }
  if (a.dismissible) out.push(`<button type="button" class="btn xs ghost" data-act="dismiss-alert" data-alert="${h(a.id)}">Đã xử lý</button>`);
  return out.join("");
}

export function renderAlerts(m) {
  const rows = [];
  if (m.store.conn !== "connected") {
    rows.push(`
    <div class="alert-row callout red" role="alert">
      <div class="alert-row-text"><strong>Mất kết nối tới ứng dụng</strong><span class="alert-msg">Đang tự động nối lại để tiếp tục nhận cập nhật trực tiếp…</span></div>
    </div>`);
  }
  for (const a of m.s.alerts || []) {
    rows.push(`
    <div class="alert-row callout ${a.severity === "critical" ? "red" : "yellow"}" role="${a.severity === "critical" ? "alert" : "status"}">
      <div class="alert-row-text"><strong>${h(a.title)}</strong><span class="alert-msg" title="${h(a.message)}">${h(a.message)}</span></div>
      <div class="alert-row-actions">${alertActions(a, m)}</div>
    </div>`);
  }
  const armed = m.readOnly && m.s.settings?.auto_register_enabled;
  if (armed) {
    rows.push(`
    <div class="alert-row callout yellow" role="status">
      <div class="alert-row-text"><strong>Hồ sơ đang lưu Tự đăng ký BẬT</strong><span class="alert-msg">Phiên chỉ đọc không gửi lệnh. Khi mở lại với quyền ghi, bot có thể tự gửi.</span></div>
      <div class="alert-row-actions"><button type="button" class="btn xs" data-act="disable-auto">Tắt tự đăng ký đã lưu</button></div>
    </div>`);
  }
  const count = (m.s.alerts || []).length + (armed ? 1 : 0);
  const expanded = !!m.ui?.alertsExpanded;
  const more = rows.length > 1
    ? `<div class="alerts-foot"><button type="button" class="alerts-more" data-act="toggle-alerts" aria-expanded="${expanded}">${expanded ? "Thu gọn cảnh báo" : `Còn ${rows.length - 1} cảnh báo · Mở rộng`}</button></div>`
    : "";
  return `${count ? `<div class="alert-count" role="status">${count} cảnh báo</div>` : ""}${rows.join("")}${more}`;
}
