(() => {
  "use strict";
  // Suggestions under the search box. The form works without them: typing a name and
  // pressing Enter goes straight to the report.
  document.querySelectorAll("form.search").forEach((form) => {
    const input = form.querySelector("input[type=search]");
    const list = form.querySelector(".hints");
    if (!input || !list) return;
    let items = [], index = -1, timer = 0, latest = 0;

    const close = () => { list.hidden = true; index = -1; input.setAttribute("aria-expanded", "false"); };
    const pick = (i) => {
      index = i;
      [...list.children].forEach((li, j) => li.setAttribute("aria-selected", String(j === i)));
    };
    const show = (rows) => {
      items = rows;
      list.replaceChildren(...rows.map((r, i) => {
        const li = document.createElement("li");
        li.setAttribute("role", "option");
        li.innerHTML = '<span class="id"></span><span class="at"></span>';
        li.firstChild.textContent = r.id.slice(r.id.indexOf(":") + 1);
        li.lastChild.textContent = `${r.path}:${r.lineno}`;
        li.addEventListener("mousedown", (ev) => { ev.preventDefault(); input.value = r.id; busy(); form.submit(); });
        li.addEventListener("mouseenter", () => pick(i));
        return li;
      }));
      list.hidden = !rows.length;
      input.setAttribute("aria-expanded", String(!!rows.length));
      index = -1;
    };

    input.addEventListener("input", () => {
      clearTimeout(timer);
      const q = input.value.trim();
      if (q.length < 2 || q.includes("/")) { close(); return; }
      timer = setTimeout(async () => {
        const ticket = ++latest;
        try {
          const res = await fetch(`/api/suggest?q=${encodeURIComponent(q)}`);
          if (res.ok && ticket === latest) show(await res.json());
        } catch { close(); }
      }, 120);
    });
    input.addEventListener("keydown", (ev) => {
      if (list.hidden) return;
      if (ev.key === "ArrowDown") { ev.preventDefault(); pick(Math.min(items.length - 1, index + 1)); }
      else if (ev.key === "ArrowUp") { ev.preventDefault(); pick(Math.max(0, index - 1)); }
      else if (ev.key === "Escape") { close(); }
      else if (ev.key === "Enter" && index >= 0) { input.value = items[index].id; }
    });
    input.addEventListener("blur", close);
    document.addEventListener("keydown", (ev) => {
      // "/" jumps to search, unless someone is typing somewhere else (a path has slashes).
      const typing = ev.target.closest && ev.target.closest("input, textarea, select, [contenteditable]");
      if (ev.key === "/" && !typing && !ev.metaKey && !ev.ctrlKey) {
        ev.preventDefault();
        input.focus();
        input.select();
      }
    });
  });

  // Pages are drawn on the server, and on a very large project that can take a moment.
  // Say so at once: a bar runs along the top and the page fades a little until the next
  // one arrives. Coming back with the browser's Back button clears it.
  const root = document.documentElement;
  const busy = () => root.classList.add("loading");
  document.addEventListener("click", (ev) => {
    const a = ev.target.closest && ev.target.closest("a[href]");
    if (!a || ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    if (a.target && a.target !== "_self") return;
    const url = new URL(a.href, location.href);
    if (url.origin !== location.origin || (url.pathname === location.pathname && url.search === location.search)) return;
    busy();
  });
  document.addEventListener("submit", (ev) => { if (!ev.defaultPrevented) busy(); });
  window.addEventListener("pageshow", () => root.classList.remove("loading"));
})();
