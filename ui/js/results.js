// Only the active page has a list. A new search can supersede work in progress.
const lists = new WeakMap();
const BATCH_SIZE = 2;

export function fillResults(root, { rows, more, query, renderRow }, m, tickAges) {
  const input = root.querySelector("input[type=search]");
  if (input.value !== query) input.value = query;
  const list = root.querySelector("[data-results]");
  root.querySelector("[data-empty-results]").hidden = rows.length > 0;
  const table = root.querySelector("[data-result-table]");
  if (table) table.hidden = !rows.length;
  const state = lists.get(list) || { mounted: [] };
  list.classList.add("incremental-results");
  lists.set(list, state);
  if (more !== state.more) {
    root.querySelector("[data-more]").innerHTML = more;
    state.more = more;
  }

  // Filter and paging changes alone keep existing rows, including open selects.
  const context = [m.plan, m.registered, m.store.classes, m.write.register.reason,
    m.ui.picker?.forItemId, JSON.stringify([...m.inFlightCourses])];
  const changed = context.some((value, i) => value !== state.context?.[i]);
  state.context = context;
  const visible = state.mounted;
  let keep = 0;
  while (keep < visible.length && visible[keep].row === rows[keep]) {
    const row = rows[keep];
    const prev = visible[keep];
    if (changed || prev.empty !== row.empty || prev.current !== row.current || prev.max !== row.max) {
      const html = renderRow(row);
      if (prev.html !== html) {
        list.children[keep].outerHTML = html;
        tickAges(list.children[keep]);
        visible[keep] = { row, html, empty: row.empty, current: row.current, max: row.max };
      }
    }
    keep++;
  }
  cancelAnimationFrame(state.frame);
  if (!keep && visible.length) list.replaceChildren();
  while (list.childElementCount > keep) list.lastElementChild.remove();
  visible.length = keep;
  function append() {
    if (!list.isConnected || input.value !== query) return;
    const batch = rows.slice(visible.length, visible.length + BATCH_SIZE);
    const additions = batch.map((row) => ({ row, html: renderRow(row), empty: row.empty, current: row.current, max: row.max }));
    list.insertAdjacentHTML("beforeend", additions.map((entry) => entry.html).join(""));
    for (const entry of additions) {
      tickAges(list.children[visible.length]);
      visible.push(entry);
    }
    if (visible.length < rows.length) state.frame = requestAnimationFrame(append);
    else list.removeAttribute("aria-busy");
  }
  if (keep === rows.length) list.removeAttribute("aria-busy");
  else {
    list.setAttribute("aria-busy", "true");
    if (!keep && m.ui.picker?.mode === "slot") append();
    else state.frame = requestAnimationFrame(append);
  }
}
