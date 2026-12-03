import { h } from "./model.js";

/** Login is a 3-step setup: credentials, study program (only if >1), semester (only if none chosen). */
export function setupStep(s) {
  const sess = s.session || {};
  if (!sess.authenticated) return "credentials";
  if ((sess.study_programs || []).length > 1 && !sess.active_study_program_id) return "program";
  if (!s.semester) return "semester";
  return null;
}

function steps(current, s) {
  const multi = (s.session?.study_programs || []).length > 1 || current === "program";
  const list = [["credentials", "Đăng nhập"], ...(multi ? [["program", "Chương trình đào tạo"]] : []), ["semester", "Học kỳ soạn lịch"]];
  const idx = list.findIndex(([k]) => k === current);
  return `<ol class="setup-steps">${list
    .map(([k, label], i) => `<li class="${i < idx ? "done" : i === idx ? "current" : ""}"${i === idx ? ` aria-current="step"` : ""}><span class="mono">${i + 1}</span>${h(label)}</li>`)
    .join("")}</ol>`;
}

export function renderLogin(m) {
  const { s, ui, store } = m;
  const step = setupStep(s);
  const L = ui.login;
  const sess = s.session || {};

  if (step === "credentials") {
    const locked = !!sess.auth_locked;
    return `<div class="login-screen">
      <form class="login-box" data-submit="login" autocomplete="on" novalidate>
        ${steps(step, s)}
        <h1>Đăng nhập tài khoản portal</h1>
        <p>Dùng mã sinh viên và mật khẩu của tinchi.neu.edu.vn. Bot đăng nhập thay bạn.</p>
        ${locked ? `<div class="precheck-box danger" role="alert">
          <strong>Đăng nhập đang bị ngắt mạch</strong>
          <span>${h(sess.auth_error || "Sai mật khẩu 3 lần liên tiếp. Bot ngừng thử để portal không khóa tài khoản.")}</span>
          <span>Thử đăng nhập trực tiếp trên tinchi.neu.edu.vn để chắc mật khẩu đúng, rồi bấm Mở lại đăng nhập.</span>
          <div><button type="button" class="btn danger" data-act="unlock-auth">Mở lại đăng nhập</button></div>
        </div>` : ""}
        <div class="field-col">
          <label class="field-label" for="login-user">Mã sinh viên</label>
          <input id="login-user" class="input lg" name="username" autocomplete="username" required value="${h(L.username || sess.username || "")}"${locked ? " disabled" : ""}>
        </div>
        <div class="field-col">
          <label class="field-label" for="login-pass">Mật khẩu</label>
          <input id="login-pass" class="input lg" type="password" name="password" autocomplete="current-password" required${locked ? " disabled" : ""}>
          <span class="field-help">Mật khẩu lưu trong Windows Credential Manager của máy này, không ghi ra file dạng chữ thường.</span>
        </div>
        ${L.error && !locked ? `<div class="precheck-box danger" role="alert">${h(L.error)}${sess.auth_failed_attempts ? `<span>Còn ${Math.max(0, 3 - sess.auth_failed_attempts)} lần thử trước khi bot tạm ngừng đăng nhập.</span>` : ""}</div>` : ""}
        <button type="submit" class="btn primary lg"${locked || L.busy ? " disabled" : ""}>${L.busy ? "Đang đăng nhập…" : "Đăng nhập"}</button>
      </form>
    </div>`;
  }

  if (step === "program") {
    const chosen = L.program || sess.study_programs[0]?.id;
    return `<div class="login-screen">
      <form class="login-box" data-submit="choose-program">
        ${steps(step, s)}
        <h1>Chọn chương trình đào tạo</h1>
        <p>Chào ${h(sess.full_name || sess.username)}. Tài khoản có ${sess.study_programs.length} chương trình. Danh mục lớp và lịch chính đi theo chương trình bạn chọn; đổi lại được trong Cài đặt.</p>
        <fieldset class="choice-list">
          <legend class="sr-only">Chương trình đào tạo</legend>
          ${sess.study_programs
            .map((p) => `<label class="choice"><input type="radio" name="program" value="${h(p.id)}"${p.id === chosen ? " checked" : ""}><span><strong>${h(p.name)}</strong><span class="mono muted"> ${h(p.id)}</span></span></label>`)
            .join("")}
        </fieldset>
        ${L.error ? `<div class="precheck-box danger" role="alert">${h(L.error)}</div>` : ""}
        <button type="submit" class="btn primary lg"${L.busy || ui.busy.has("setup-program") ? " disabled" : ""}>Tiếp tục</button>
      </form>
    </div>`;
  }

  const valid = (value) => typeof value === "string" && value.trim() && value !== "null";
  const years = (store.semesters?.years || []).filter(valid);
  const terms = (store.semesters?.terms || []).filter((t) => valid(t?.id));
  const empty = !years.length || !terms.length;
  const year = L.year || years[0];
  const term = L.term || terms.at(-1)?.id;
  const closed = s.gate?.status === "closed";
  return `<div class="login-screen">
    <form class="login-box" data-submit="choose-semester">
      ${steps(step, s)}
      <h1>Chọn học kỳ để soạn lịch</h1>
      <p>${closed ? "Cổng đăng ký đang đóng (quota trả 204) nên bot chưa biết học kỳ sắp mở." : "Chưa có học kỳ nào được chọn."} Chọn học kỳ bạn muốn soạn lịch. Khi cổng mở, bot đối chiếu với quota và khóa mọi lệnh ghi nếu lệch.</p>
      <div class="field-row two">
        <div class="field-col"><label class="field-label" for="setup-year">Năm học</label>
          <select id="setup-year" class="input lg" name="year">${years.map((y) => `<option value="${h(y)}"${y === year ? " selected" : ""}>${h(y)}</option>`).join("")}</select></div>
        <div class="field-col"><label class="field-label" for="setup-term">Học kỳ</label>
          <select id="setup-term" class="input lg" name="term">${terms.map((t) => `<option value="${h(t.id)}"${t.id === term ? " selected" : ""}>${h(t.id)} · ${h(t.name)}</option>`).join("")}</select></div>
      </div>
      ${L.error ? `<div class="precheck-box danger" role="alert">${h(L.error)}</div>` : ""}
      ${empty ? `<p role="status">Chưa tải được danh sách học kỳ. <button type="button" class="btn xs" data-act="retry-state">Thử lại</button></p>` : ""}
      <button type="submit" class="btn primary lg"${L.busy || ui.busy.has("setup-semester") || empty ? " disabled" : ""}>Bắt đầu soạn lịch</button>
    </form>
  </div>`;
}
