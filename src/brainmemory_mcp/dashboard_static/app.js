/* BrainMemory dashboard - vanilla JS SPA, hash routing (/#/...). No innerHTML with data. */
(() => {
  const S = { token: null, user: null, cfg: {}, tokenExp: 0 };
  const root = document.getElementById("app");

  // ---- DOM helper (text only; never inserts data as HTML) ----
  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (k === "class") el.className = v;
      else if (v !== false && v != null) el.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat(Infinity)) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : document.createTextNode(kid));
    return el;
  }
  const $ = (t, a, ...k) => h(t, a, ...k);

  // ---- API ----
  async function raw(path, opts = {}) {
    const headers = { "Content-Type": "application/json" };
    if (S.token) headers.Authorization = "Bearer " + S.token;
    const r = await fetch("/api" + path, { method: opts.method || "GET", headers, body: opts.body ? JSON.stringify(opts.body) : undefined, credentials: "same-origin" });
    return r;
  }
  async function api(path, opts = {}) {
    let r = await raw(path, opts);
    if (r.status === 401 && !path.startsWith("/auth/")) {
      if (await refresh()) r = await raw(path, opts); else { go("/login"); throw new Error("session expired"); }
    }
    let data = {};
    try { data = await r.json(); } catch (_) {}
    if (!r.ok) {
      if (r.status === 403 && data.error === "password change required") go("/profile");
      throw new Error(data.error || r.statusText);
    }
    return data;
  }
  async function refresh() {
    const r = await fetch("/api/auth/refresh", { method: "POST", credentials: "same-origin" });
    if (!r.ok) return false;
    const d = await r.json();
    S.token = d.access_token; S.user = d.user;
    return true;
  }
  function go(p) { location.hash = "#" + p; }

  // ---- layout ----
  const isAdmin = () => S.user && S.user.role === "superadmin";
  const NAV = [["/", "Overview"], ["/memory", "Memory"], ["/access", "Access"], ["/profile", "Profile"]];
  const ADMIN = [["/superadmin/users", "User Management"], ["/superadmin/site-settings", "Site Settings"], ["/superadmin/system-settings", "System Settings"], ["/superadmin/audit", "Audit Log"]];

  const logo = () => $("div", { class: "logo" }, "B");
  const isMobile = () => window.matchMedia("(max-width:900px)").matches;
  function toggleSide() {
    if (isMobile()) document.body.classList.toggle("side-open");
    else localStorage.setItem("bm_side", document.body.classList.toggle("side-hidden") ? "hidden" : "shown");
    const b = document.getElementById("burger"); if (b) b.setAttribute("aria-expanded", String(isMobile() ? document.body.classList.contains("side-open") : !document.body.classList.contains("side-hidden")));
  }
  function closeSide() { document.body.classList.remove("side-open"); }
  function shell(path, title, content) {
    closeSide(); document.title = title + " - " + (S.cfg.site_name || "BrainMemory");
    const link = ([p, t], cls) => $("a", { href: "#" + p, class: (path === p || (p !== "/" && path.startsWith(p + "/")) ? "on " : "") + (cls || ""), onclick: closeSide }, t);
    const open = path.startsWith("/superadmin");
    const admin = isAdmin() ? [
      $("a", { href: "#", class: "group" + (open ? " open" : ""), onclick: (e) => { e.preventDefault(); const d = document.getElementById("adm"); d.hidden = !d.hidden; e.currentTarget.classList.toggle("open", !d.hidden); } }, "Superadmin"),
      $("div", { id: "adm", class: "sub-wrap", hidden: !open }, ADMIN.map((x) => link(x, "sub"))),
    ] : [];
    const side = $("aside", { class: "side", id: "side" }, $("div", { class: "brand" }, logo(), S.cfg.site_name || "BrainMemory"),
      $("nav", { class: "nav" }, NAV.map((x) => link(x)), admin),
      $("div", { class: "side-foot" },
        $("div", { class: "who" }, $("div", { class: "avatar" }, (S.user.username || "?").slice(0, 1)), $("div", {}, $("b", {}, S.user.display_name || S.user.username), $("span", {}, S.user.role))),
        $("div", { class: "row" }, $("button", { class: "ghost sm", onclick: toggleTheme }, "Theme"), $("button", { class: "ghost sm", onclick: logout }, "Logout"))));
    const burger = $("button", { class: "burger ghost", id: "burger", "aria-label": "Toggle sidebar", "aria-expanded": String(!document.body.classList.contains("side-hidden")), onclick: toggleSide }, $("i"));
    root.replaceChildren($("div", { class: "layout" }, side, $("div", { class: "backdrop", onclick: closeSide }),
      $("main", { class: "main" }, $("div", { class: "topbar" }, burger, $("h2", {}, title)), $("div", { class: "content" }, content))));
  }
  function toggleTheme() { const l = document.body.classList.toggle("light"); localStorage.setItem("bm_theme", l ? "light" : "dark"); }
  async function logout() { await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" }); S.token = null; S.user = null; go("/login"); }
  function toast(text, bad) {
    if (!text) return;
    let box = document.getElementById("toasts");
    if (!box) { box = $("div", { id: "toasts", "aria-live": "polite" }); document.body.append(box); }
    const t = $("div", { class: "toast" + (bad ? " bad" : ""), role: bad ? "alert" : "status", onclick: () => t.remove() }, text);
    box.append(t); setTimeout(() => t.remove(), bad ? 8000 : 4500);
  }
  // Feedback goes to a toast (always in the same place) unless the target is an inline auth-form slot.
  const msg = (el, text, bad) => { if (el && el.classList && el.classList.contains("inline")) el.replaceChildren(text ? $("div", { class: bad ? "err" : "ok" }, text) : ""); else toast(text, bad); };
  const refreshChip = () => { const b = document.querySelector(".who b"); if (b) b.textContent = S.user.display_name || S.user.username; const a = document.querySelector(".avatar"); if (a) a.textContent = (S.user.username || "?").slice(0, 1); };
  let newToken = null;
  const fmt = (t) => (t ? new Date(typeof t === "number" ? t * 1000 : t).toLocaleString() : "-");
  function field(label, input) { return $("div", { class: "fld" }, $("label", {}, label), input); }
  async function guard(out, fn) { try { await fn(); } catch (e) { msg(out, e.message, true); } }

  // ---- clipboard: Clipboard API -> hidden textarea + execCommand -> select the text and tell the user ----
  // The Clipboard API only exists in a secure context (HTTPS or localhost), so a dashboard opened over
  // plain HTTP on a LAN IP used to do nothing at all when Copy was clicked.
  function selectNode(el) {
    try {
      const range = document.createRange();
      range.selectNodeContents(el);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      return true;
    } catch (_) { return false; }
  }
  async function copyText(text, sourceEl) {
    const value = String(text == null ? "" : text);
    if (!value) { toast("Nothing to copy", true); return false; }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(value);
        toast("Copied");
        return true;
      }
    } catch (_) { /* not allowed here - try the old trick below */ }
    try {
      const ta = $("textarea", { readonly: true, "aria-hidden": "true", tabindex: "-1" });
      ta.value = value;
      ta.style.position = "fixed"; ta.style.top = "0"; ta.style.left = "-9999px"; ta.style.opacity = "0";
      document.body.append(ta);
      ta.focus(); ta.select();
      try { ta.setSelectionRange(0, value.length); } catch (_) {}
      let ok = false;
      try { ok = document.execCommand("copy"); } catch (_) { ok = false; }
      ta.remove();
      if (ok) { toast("Copied"); return true; }
    } catch (_) { /* fall through to manual selection */ }
    if (sourceEl && selectNode(sourceEl)) toast("This browser blocks copying here - the text is selected, press Ctrl/Cmd + C", true);
    else toast("This browser blocks copying here - select the text and press Ctrl/Cmd + C", true);
    return false;
  }
  function copyButton(label, get, sourceEl, cls) {
    return $("button", { type: "button", class: cls || "ghost sm", onclick: () => copyText(typeof get === "function" ? get() : get, sourceEl) }, label);
  }

  // ---- in-app modal dialogs: never prompt() / confirm() ----
  // o: { title, content(node), buttons:[{label,value,kind,primary,onClick}], submitOnEnter, cancelValue }
  function openModal(o) {
    return new Promise((resolve) => {
      const prev = document.activeElement;
      let closed = false;
      const panel = $("div", { class: "modal", role: "dialog", "aria-modal": "true", "aria-label": o.title || "Dialog" });
      const back = $("div", { class: "modal-back" }, panel);
      const done = (v) => {
        if (closed) return;
        closed = true;
        document.removeEventListener("keydown", onKey, true);
        back.remove();
        try { if (prev && prev.focus) prev.focus(); } catch (_) {}
        resolve(v);
      };
      const cancel = () => done(o.cancelValue === undefined ? null : o.cancelValue);
      const onKey = (e) => {
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); cancel(); }
        else if (e.key === "Enter" && o.submitOnEnter !== false && !/^(TEXTAREA|BUTTON)$/.test((e.target && e.target.tagName) || "")) {
          const b = panel.querySelector("button[data-primary]");
          if (b) { e.preventDefault(); b.click(); }
        }
      };
      const btns = (o.buttons || []).map((b) => $("button", { type: "button", class: b.kind || "", "data-primary": b.primary ? true : null, onclick: () => {
        if (b.onClick) { const r = b.onClick(done); if (r === false) return; }
        done(b.value === undefined ? true : b.value);
      } }, b.label));
      for (const part of [o.title ? $("h3", {}, o.title) : null, o.content, $("div", { class: "modal-actions" }, btns)]) if (part) panel.append(part);
      back.addEventListener("mousedown", (e) => { if (e.target === back) cancel(); });
      document.body.append(back);
      document.addEventListener("keydown", onKey, true);
      if (o.onReady) o.onReady(done);
      const first = panel.querySelector("input,select,textarea") || btns[0];
      if (first) setTimeout(() => { try { first.focus(); } catch (_) {} }, 20);
    });
  }
  // ask({title,label,type,value}) -> Promise<string|null>; type "password" gets a Show/Hide toggle.
  function ask(o) {
    const input = o.type === "password" ? pwInput({ autocomplete: "current-password" }) : $("input", { type: o.type || "text" });
    if (o.value != null) input.value = o.value;
    if (o.placeholder) input.setAttribute("placeholder", o.placeholder);
    if (o.min != null) input.setAttribute("min", o.min);
    const control = input._wrap || input;
    let value = null, confirmed = false;
    return openModal({
      title: o.title || "Enter a value",
      content: $("div", {}, o.label ? lf(o.label, control, o.hint) : control),
      buttons: [
        { label: "Cancel", kind: "ghost", value: null },
        { label: o.okLabel || "Continue", primary: true, onClick: () => { value = input.value; confirmed = true; } },
      ],
    }).then(() => (confirmed ? value : null));
  }
  // askConfirm({title,message,danger}) -> Promise<bool>
  function askConfirm(o) {
    return openModal({
      title: o.title || "Please confirm",
      content: $("p", { class: "mut modal-msg" }, o.message || ""),
      submitOnEnter: !o.danger,
      cancelValue: false,
      buttons: [
        { label: "Cancel", kind: "ghost", value: false },
        { label: o.okLabel || "Confirm", kind: o.danger ? "danger" : "", primary: true, value: true },
      ],
    }).then((v) => v === true);
  }

  // ---- config snippets returned with a freshly created / revealed token ----
  function snippetBlock(snippets) {
    if (!snippets) return null;
    const rows = [["SSE endpoint", snippets.sse_url], ["Claude Desktop (claude_desktop_config.json)", snippets.claude_desktop], ["Cursor (mcp.json)", snippets.cursor]].filter(([, v]) => v);
    if (!rows.length) return null;
    return $("div", { class: "snips" }, rows.map(([label, text]) => {
      const pre = $("pre", { class: "snip" }, text);
      return $("div", { class: "snip-row" }, $("div", { class: "snip-head" }, $("b", {}, label), copyButton("Copy", text, pre)), pre);
    }));
  }

  // ---- pages ----
  async function login() {
    const out = $("div", { class: "inline" }); const u = $("input", { autocomplete: "username" }); const p = $("input", { type: "password", autocomplete: "current-password" });
    async function submit() {
      await guard(out, async () => {
        const d = await api("/auth/login", { method: "POST", body: { username: u.value, password: p.value } });
        if (d.twofa_required) return twofa(d.twofa_token);
        S.token = d.access_token; S.user = d.user; go(d.must_change_password ? "/profile" : "/");
      });
    }
    function twofa(tok) {
      const code = $("input", { placeholder: "Code from your email or a backup code" });
      root.replaceChildren($("div", { class: "login" }, logo(), $("h2", {}, "Two-factor code"), code, $("div", { style: "margin-top:10px" }, $("button", { onclick: () => guard(out, async () => {
        const d = await api("/auth/2fa/verify", { method: "POST", body: { twofa_token: tok, code: code.value } });
        S.token = d.access_token; S.user = d.user; go("/");
      }) }, "Verify")), out));
    }
    root.replaceChildren($("div", { class: "login" }, logo(), $("h2", {}, S.cfg.site_name || "BrainMemory"), field("Username", u), field("Password", p),
      $("div", { style: "margin-top:14px" }, $("button", { onclick: submit }, "Sign in")), out,
      S.cfg.register_enabled ? $("p", { class: "mut" }, "No account? ", $("a", { href: "#/register" }, "Register")) : null));
    p.addEventListener("keydown", (e) => e.key === "Enter" && submit());
    u.addEventListener("keydown", (e) => e.key === "Enter" && (p.value ? submit() : p.focus()));
  }
  function register() {
    if (!S.cfg.register_enabled) return go("/login");
    const out = $("div", { class: "inline" }); const f = {}; for (const k of ["username", "password", "email", "display_name"]) f[k] = $("input", { type: k === "password" ? "password" : "text" });
    root.replaceChildren($("div", { class: "login" }, logo(), $("h2", {}, "Register"), field("Username", f.username), field("Display name", f.display_name), field("Email", f.email), field("Password", f.password),
      $("div", { style: "margin-top:14px" }, $("button", { onclick: () => guard(out, async () => {
        await api("/auth/register", { method: "POST", body: Object.fromEntries(Object.entries(f).map(([k, v]) => [k, v.value])) }); msg(out, "Account created. You can sign in now.");
      }) }, "Create account")), out, $("p", {}, $("a", { href: "#/login" }, "Back to sign in"))));
  }

  async function overview() {
    const d = await api("/overview");
    const stat = (k, v) => $("div", { class: "card stat" }, $("b", {}, String(v)), $("span", { class: "mut" }, k));
    shell("/", "Overview", [$("div", { class: "grid" }, stat("Memory spaces", d.spaces), stat("Memories", d.memories), stat("Active tokens", d.tokens), d.users != null ? stat("Users", d.users) : null),
      d.recent_activity ? $("div", { class: "card" }, $("h3", {}, "Recent activity"), table(["When", "Who", "Action", "Target"], d.recent_activity.map((a) => [fmt(a.at), a.actor, a.action, a.target]))) : null]);
  }
  function table(head, rows) {
    return $("table", {}, $("thead", {}, $("tr", {}, head.map((x) => $("th", {}, x)))), $("tbody", {}, rows.map((r) => $("tr", {}, r.map((c, i) => $("td", { "data-label": head[i] || "" }, c))))));
  }


  // ---- form helpers: every input gets a visible label (+ optional hint) ----
  const lf = (label, el, hint) => $("div", { class: "fld" }, $("label", {}, label), el, hint ? $("small", { class: "hint" }, hint) : null);
  function pwInput(opts) {
    const i = $("input", Object.assign({ type: "password", autocomplete: "off" }, opts || {}));
    const b = $("button", { type: "button", class: "ghost sm eye", onclick: () => { const s = i.type === "password"; i.type = s ? "text" : "password"; b.textContent = s ? "Hide" : "Show"; } }, "Show");
    i._wrap = $("div", { class: "pw" }, i, b);
    return i;
  }
  const badge = (text, kind) => $("span", { class: "badge " + (kind || "") }, text);
  const when = (t) => { if (!t) return null; const ms = (typeof t === "number" ? t * 1000 : new Date(t).getTime()) - Date.now(); const d = Math.round(ms / 86400000); return ms < 0 ? "expired" : d <= 0 ? "expires today" : "in " + d + " day" + (d === 1 ? "" : "s"); };
  async function download(path, opts, fallbackName) {
    const r = await raw(path, opts || {});
    if (!r.ok) { let m = r.statusText; try { m = (await r.json()).error || m; } catch (_) {} throw new Error(m); }
    const name = r.headers.get("X-Export-Name") || fallbackName;
    const a = $("a", { href: URL.createObjectURL(await r.blob()), download: name }); document.body.append(a); a.click(); a.remove();
    return name;
  }
  const readJson = (file) => new Promise((ok, bad) => { const fr = new FileReader(); fr.onload = () => { try { ok(JSON.parse(fr.result)); } catch (e) { bad(new Error("that file is not valid JSON")); } }; fr.onerror = () => bad(new Error("could not read the file")); fr.readAsText(file); });

  // ---- listView: filters + sorting + pagination, ALL executed by the backend ----
  // o: { path, key, head, cells(row), filters:[{key,label,type:search|select|chips|date,options:[[v,l]],placeholder}],
  //      sorts:[[v,l]], sort, order, size, empty, params, onLoad(resp), beforeLoad(st) }
  function listView(o) {
    const st = { page: 0, size: o.size || 25, f: {}, sort: o.sort || (o.sorts && o.sorts[0] && o.sorts[0][0]) || "", order: o.order || "desc" };
    const bar = $("div", { class: "lv-bar" }), body = $("div", { class: "lv-body" }), pager = $("div", { class: "pager" });
    let seq = 0, timer = 0, total = 0, sortSel = null, orderBtn = null;
    const reset = (now) => { clearTimeout(timer); st.page = 0; timer = setTimeout(load, now ? 0 : 250); };
    for (const f of o.filters || []) {
      if (f.type === "chips") {
        const set = new Set(); st.f[f.key] = ""; const box = $("div", { class: "chips" });
        for (const [v, l] of f.options || []) { const b = $("button", { type: "button", class: "chip", onclick: () => { set.has(v) ? set.delete(v) : set.add(v); b.classList.toggle("on", set.has(v)); st.f[f.key] = [...set].join(","); reset(true); } }, l); box.append(b); }
        bar.append($("div", { class: "fld wide" }, $("label", {}, f.label), (f.options || []).length ? box : $("span", { class: "mut" }, "none yet")));
      } else if (f.type === "select") {
        st.f[f.key] = f.value || ""; const s = $("select", { onchange: () => { st.f[f.key] = s.value; reset(true); } }, (f.options || []).map(([v, l]) => $("option", { value: v, selected: v === (f.value || "") }, l)));
        bar.append(lf(f.label, s));
      } else {
        st.f[f.key] = ""; const i = $("input", { type: f.type === "date" ? "date" : "search", placeholder: f.placeholder || "" });
        i.addEventListener("input", () => { st.f[f.key] = i.value.trim(); reset(f.type === "date"); });
        i.addEventListener("keydown", (e) => e.key === "Enter" && reset(true));
        bar.append(lf(f.label, i));
      }
    }
    if (o.sorts && o.sorts.length) {
      sortSel = $("select", { onchange: () => { st.sort = sortSel.value; st.userSort = true; reset(true); } }, o.sorts.map(([v, l]) => $("option", { value: v, selected: v === st.sort }, l)));
      orderBtn = $("button", { type: "button", class: "ghost sm", title: "Toggle sort order", onclick: () => { st.order = st.order === "asc" ? "desc" : "asc"; orderBtn.textContent = st.order === "asc" ? "Ascending" : "Descending"; reset(true); } }, st.order === "asc" ? "Ascending" : "Descending");
      bar.append($("div", { class: "fld" }, $("label", {}, "Sort by"), $("div", { class: "row tight" }, sortSel, orderBtn)));
    }
    function setSort(v) { st.sort = v; if (sortSel) sortSel.value = v; }
    async function load() {
      const my = ++seq; if (o.beforeLoad) o.beforeLoad(st, setSort);
      const p = new URLSearchParams(Object.assign({}, o.params || {}));
      for (const [k, v] of Object.entries(st.f)) if (v) p.set(k, v);
      if (st.sort) { p.set("sort", st.sort); p.set("order", st.order); }
      p.set("limit", st.size); p.set("offset", st.page * st.size);
      body.classList.add("loading");
      try {
        const r = await api(o.path + (o.path.includes("?") ? "&" : "?") + p.toString());
        if (my !== seq) return;
        total = r.total; const last = Math.max(0, Math.ceil(total / st.size) - 1);
        if (st.page > last) { st.page = last; return load(); }
        const rows = r[o.key] || [];
        body.replaceChildren(rows.length ? table(o.head, rows.map(o.cells)) : $("div", { class: "empty" }, (o.empty || "Nothing to show") + (Object.values(st.f).some(Boolean) ? " - try clearing the filters." : "")));
        renderPager(); if (o.onLoad) o.onLoad(r);
      } catch (e) { if (my === seq) toast(e.message, true); } finally { if (my === seq) body.classList.remove("loading"); }
    }
    function renderPager() {
      const pages = Math.max(1, Math.ceil(total / st.size)), from = total ? st.page * st.size + 1 : 0, to = Math.min(total, (st.page + 1) * st.size);
      const go2 = (p, label, off) => $("button", { type: "button", class: "ghost sm", disabled: off, onclick: () => { st.page = p; load(); } }, label);
      const sizes = $("select", { class: "size", "aria-label": "Rows per page", onchange: () => { st.size = +sizes.value; st.page = 0; load(); } }, [10, 25, 50, 100].map((n) => $("option", { value: n, selected: n === st.size }, n + " / page")));
      pager.replaceChildren($("span", { class: "mut" }, total ? from + "-" + to + " of " + total : "0 results"),
        $("div", { class: "row tight" }, go2(0, "First", st.page === 0), go2(st.page - 1, "Prev", st.page === 0), $("span", { class: "pg" }, "Page " + (st.page + 1) + " / " + pages), go2(st.page + 1, "Next", st.page >= pages - 1), go2(pages - 1, "Last", st.page >= pages - 1), sizes));
    }
    const el = $("div", { class: "lv" }, bar, body, pager);
    load();
    return { el, reload: load, st };
  }

  async function memoryList() {
    const n = $("input", { placeholder: "e.g. Project Atlas", maxlength: 64 }), ds = $("input", { placeholder: "What is this memory space for?" });
    const lv = listView({
      path: "/spaces", key: "spaces", head: ["Name", "Description", "Owner", "Role", "Members", "Memories"], empty: "No memory spaces found",
      cells: (s) => [$("a", { href: "#/memory/" + s.id }, s.name), s.description, s.owner, s.role, String(s.members), String(s.memories)],
      filters: [{ key: "q", type: "search", label: "Search", placeholder: "Name or description" }, { key: "scope", type: "select", label: "Show", options: [["all", "All memories"], ["owned", "Owned by me"], ["shared", "Shared with me"]] }],
      sorts: [["name", "Name"], ["created", "Created"]], sort: "name", order: "asc",
    });
    shell("/memory", "Memory", [$("div", { class: "card" }, $("h3", {}, "Create a memory space"), $("p", { class: "mut", style: "margin-top:-6px" }, "Each space is an isolated set of memories that only its members and tokens can reach."),
      $("div", { class: "cols" }, lf("Name", n, "Must be unique"), lf("Description", ds, "Optional")),
      $("button", { onclick: () => guard(null, async () => { const r = await api("/spaces", { method: "POST", body: { name: n.value, description: ds.value } }); toast("Memory created"); go("/memory/" + r.space.id); }) }, "Create memory")),
      $("div", { class: "card" }, lv.el)]);
  }

  async function memoryPage(sid, tab) {
    killGraph();
    tab = tab || "browse";
    const info = await api("/spaces/" + sid); const sp = info.space; const owner = sp.role === "owner";
    const tabs = [["browse", "Browse"], ["graph", "Graph"], ["trash", "Trash"], ["members", "Members"]]; if (owner) tabs.push(["settings", "Settings"]);
    const body = $("div");
    const view = { browse: () => browse(sid, body), graph: () => graph(sid, body), trash: () => trash(sid, body), members: () => members(sid, owner, body), settings: () => settings(sid, sp, body) }[tab] || (() => {});
    shell("/memory", sp.name, [$("div", { class: "mut" }, sp.description), $("div", { class: "tabs" }, tabs.map(([k, t]) => $("a", { href: "#/memory/" + sid + (k === "browse" ? "" : "/" + k), class: k === tab ? "on" : "" }, t))), body]);
    await view();
  }

  async function browse(sid, body) {
    const f0 = (await api("/spaces/" + sid + "/memories?facets=1&limit=1")).facets;
    const nc = $("textarea", { placeholder: "What should be remembered?" }), nt = $("input", { placeholder: "comma, separated" }), ncat = $("input", { placeholder: "general" });
    const ni = $("select", {}, [1, 2, 3, 4, 5].map((i) => $("option", { value: i, selected: i === 3 }, i + (i === 1 ? " - trivial" : i === 5 ? " - critical" : ""))));
    const lv = listView({
      path: "/spaces/" + sid + "/memories", key: "memories", head: ["Memory", "Category", "Tags", "Importance", ""], empty: "No memories found",
      cells: (m) => [m.content.slice(0, 180) + (m.content.length > 180 ? "..." : ""), m.category, m.tags.map((t) => $("span", { class: "tag" }, t)), String(m.importance), $("button", { class: "ghost sm", onclick: () => detail(sid, m.id, body) }, "Open")],
      filters: [{ key: "q", type: "search", label: "Search", placeholder: "Full-text search (press / to focus)" },
        { key: "min_importance", type: "select", label: "Importance", options: [["", "Any"], ["2", "2 or higher"], ["3", "3 or higher"], ["4", "4 or higher"], ["5", "5 only"]] },
        { key: "category", type: "chips", label: "Categories (any)", options: Object.entries(f0.categories).map(([k, v]) => [k, k + " " + v]) },
        { key: "tags", type: "chips", label: "Tags (all selected)", options: Object.entries(f0.tags).slice(0, 24).map(([k, v]) => [k, k + " " + v]) }],
      sorts: [["relevance", "Best match (search)"], ["updated", "Last updated"], ["created", "Created"], ["importance", "Importance"], ["content", "Content"], ["category", "Category"]], sort: "updated",
      beforeLoad: (st, setSort) => { if (st.f.q && !st.userSort) setSort("relevance"); else if (!st.f.q && st.sort === "relevance") setSort("updated"); },
      params: {},
    });
    body.replaceChildren($("div", { class: "card" }, $("h3", {}, "Add a memory"), lf("Content", nc),
      $("div", { class: "cols" }, lf("Category", ncat, "Used to group memories"), lf("Tags", nt, "Comma separated"), lf("Importance", ni)),
      $("button", { onclick: () => guard(null, async () => { await api("/spaces/" + sid + "/memories", { method: "POST", body: { content: nc.value, category: ncat.value.trim() || "general", tags: nt.value.split(",").map((x) => x.trim()).filter(Boolean), importance: +ni.value } }); nc.value = ""; nt.value = ""; toast("Memory added"); lv.reload(); }) }, "Add memory")),
      $("div", { class: "card" }, lv.el));
  }

  async function detail(sid, mid, body) {
    const d = await api("/spaces/" + sid + "/memories/" + mid); const m = d.memory;
    const c = $("textarea", {}); c.value = m.content;
    const cat = $("input", { value: m.category || "general", placeholder: "general" });
    const tg = $("input", { value: (m.tags || []).join(", "), placeholder: "comma, separated" });
    const imp = $("select", {}, [1, 2, 3, 4, 5].map((i) => $("option", { value: i, selected: i === m.importance }, i + (i === 1 ? " - trivial" : i === 5 ? " - critical" : ""))));
    const nd = $("input", { placeholder: "An extra fact about this memory" }), rel = $("input", { value: "related_to", placeholder: "related_to" });
    const reload = () => detail(sid, mid, body);
    const picker = memoryPicker(sid, mid);
    body.replaceChildren($("div", { class: "card" }, $("button", { class: "ghost sm", onclick: () => memoryPage(sid) }, "← Back to list"), $("p", { class: "mut" }, "ID " + mid + " · updated " + fmt(m.updated_at) + " · created " + fmt(m.created_at)),
      lf("Content", c),
      $("div", { class: "cols" }, lf("Category", cat, "Used to group memories"), lf("Tags", tg, "Comma separated"), lf("Importance", imp)),
      $("div", { class: "row", style: "margin-top:8px" }, $("button", { onclick: () => guard(null, async () => {
        await api("/spaces/" + sid + "/memories/" + mid, { method: "PATCH", body: { content: c.value, category: cat.value.trim() || "general", tags: tg.value.split(",").map((x) => x.trim()).filter(Boolean), importance: +imp.value } });
        toast("Saved");
      }) }, "Save changes"),
        $("button", { class: "danger", onclick: () => guard(null, async () => {
          if (await askConfirm({ title: "Move to trash?", message: "This memory goes to the trash, where you can restore it later.", danger: true, okLabel: "Move to trash" })) {
            await api("/spaces/" + sid + "/memories/" + mid, { method: "DELETE" }); toast("Moved to trash"); memoryPage(sid);
          }
        }) }, "Delete"))),
      $("div", { class: "card" }, $("h3", {}, "Details"), d.details.length ? d.details.map((x) => $("div", { class: "row", style: "margin-bottom:6px" }, $("span", {}, x.content), $("button", { class: "danger sm", "aria-label": "Remove detail", onclick: () => guard(null, async () => { await api("/spaces/" + sid + "/details/" + x.id, { method: "DELETE" }); reload(); }) }, "Remove"))) : $("p", { class: "mut" }, "No details yet."),
        lf("Add a detail", nd), $("button", { onclick: () => guard(null, async () => { await api("/spaces/" + sid + "/memories/" + mid + "/details", { method: "POST", body: { content: nd.value } }); reload(); }) }, "Add detail")),
      $("div", { class: "card" }, $("h3", {}, "Links"), [...d.links.outgoing.map((l) => ["→", l.target_id, l]), ...d.links.incoming.map((l) => ["←", l.source_id, l])].map(([a, id, l]) => $("div", { class: "row link-row" }, $("span", { class: "dir" }, a), $("code", {}, l.relation),
        $("a", { href: "#/memory/" + sid, class: "link-txt", onclick: (e) => { e.preventDefault(); detail(sid, id, body); } }, l.content || "(deleted)"),
        $("button", { class: "danger sm", "aria-label": "Remove link", onclick: () => guard(null, async () => { await api("/spaces/" + sid + "/links", { method: "DELETE", body: { source_id: l.source_id, target_id: l.target_id, relation: l.relation } }); reload(); }) }, "Remove"))),
        !d.links.outgoing.length && !d.links.incoming.length ? $("p", { class: "mut" }, "Not linked to other memories yet.") : null,
        $("h4", { style: "margin-top:16px" }, "Link to another memory"),
        picker.el, lf("Relation", rel, "Leave empty for related_to"),
        $("button", { onclick: () => guard(null, async () => {
          const target = picker.get();
          if (!target) throw new Error("pick a memory to link to");
          await api("/spaces/" + sid + "/links", { method: "POST", body: { source_id: mid, target_id: target, relation: rel.value.trim() || "related_to" } });
          toast("Link added"); reload();
        }) }, "Add link")),
      $("div", { class: "card" }, $("h3", {}, "History"), (d.history || []).length ? table(["Version", "When", "Change", "Content then", ""], d.history.map((x) => ["v" + x.version, fmt(x.changed_at || x.created_at), x.change || "", ((x.memory && x.memory.content) || "").slice(0, 90),
        $("button", { class: "ghost sm", onclick: () => guard(null, async () => {
          if (await askConfirm({ title: "Roll back to v" + x.version + "?", message: "The current content is saved to the history first, so this can be undone.", okLabel: "Roll back" })) {
            await api("/spaces/" + sid + "/memories/" + mid + "/rollback", { method: "POST", body: { version_id: x.version_id } }); toast("Rolled back to v" + x.version); reload();
          }
        }) }, "Rollback to this version")])) : $("p", { class: "mut" }, "No earlier versions.")));
  }

  // Searchable, paginated picker for one memory of a space (used when creating a link).
  function memoryPicker(sid, excludeId) {
    const list = $("div", { class: "mpick-list" }), pager = $("div", { class: "row tight" }), q = $("input", { type: "search", placeholder: "Search this memory's memories" }), chosen = $("div", { class: "mpick-chosen mut" }, "No memory selected yet");
    let page = 0, total = 0, timer = 0, picked = null; const size = 6;
    function render() {
      chosen.textContent = picked ? "Selected: " + picked.content.slice(0, 90) : "No memory selected yet";
      chosen.classList.toggle("mut", !picked);
    }
    async function load() {
      const p = new URLSearchParams({ limit: size, offset: page * size });
      if (q.value.trim()) { p.set("q", q.value.trim()); p.set("sort", "relevance"); }
      let r;
      try { r = await api("/spaces/" + sid + "/memories?" + p.toString()); } catch (e) { toast(e.message, true); return; }
      total = r.total;
      const rows = (r.memories || []).filter((x) => x.id !== excludeId);
      list.replaceChildren(...(rows.length ? rows.map((x) => {
        const b = $("button", { type: "button", class: "mpick" + (picked && picked.id === x.id ? " on" : ""), onclick: () => {
          picked = x; list.querySelectorAll(".mpick.on").forEach((el) => el.classList.remove("on")); b.classList.add("on"); render();
        } }, $("span", { class: "mpick-txt" }, x.content.slice(0, 140) + (x.content.length > 140 ? "..." : "")), $("span", { class: "mut mpick-meta" }, x.category + " · " + x.importance));
        return b;
      }) : [$("div", { class: "empty" }, "No memories match")]));
      const pages = Math.max(1, Math.ceil(total / size));
      pager.replaceChildren($("button", { type: "button", class: "ghost sm", disabled: page === 0, onclick: () => { page--; load(); } }, "Prev"),
        $("span", { class: "mut" }, "Page " + (page + 1) + " / " + pages + " · " + total + " memories"),
        $("button", { type: "button", class: "ghost sm", disabled: page >= pages - 1, onclick: () => { page++; load(); } }, "Next"));
    }
    q.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { page = 0; load(); }, 250); });
    load();
    return { el: $("div", {}, lf("Find a memory to link to", q), list, pager, chosen), get: () => (picked ? picked.id : "") };
  }

  function killGraph() { if (S.g3d) { S.g3d.destroy(); S.g3d = null; } }
  async function graph(sid, body) {
    killGraph();
    const st = { q: "", expand: false, cats: new Set(), tags: new Set(), min: 1, rel: "", limit: 500, hide: false, focus: "", depth: 2 };
    const out = $("div"), info = $("div"), stat = $("span", { class: "mut" }, "Loading..."), legend = $("div", { class: "g3d-legend" });
    const cv = $("canvas", { class: "g3d-canvas" }), empty = $("div", { class: "g3d-empty", hidden: true }, "No memories match these filters");
    const focusBar = $("div", { class: "row", style: "margin-top:12px" });
    const catBox = $("div", { class: "chips" }), tagBox = $("div", { class: "chips" });
    const q = $("input", { placeholder: "Search (full-text)..." }), exp = $("input", { type: "checkbox" });
    const min = $("select", {}, [1, 2, 3, 4, 5].map((i) => $("option", { value: i }, i === 1 ? "Any importance" : "Importance >= " + i)));
    const rel = $("select", {}, $("option", { value: "" }, "All relations"));
    const lim = $("select", {}, [100, 250, 500, 1000, 2000].map((i) => $("option", { value: i, selected: i === 500 }, "Up to " + i + " nodes")));
    const hide = $("input", { type: "checkbox" });
    let facetsBuilt = false, timer = 0, seq = 0, g3;

    const qs = () => { const p = new URLSearchParams(); if (st.q) { p.set("q", st.q); if (st.expand) p.set("expand", "1"); } if (st.cats.size) p.set("category", [...st.cats].join(",")); if (st.tags.size) p.set("tags", [...st.tags].join(",")); if (st.min > 1) p.set("min_importance", st.min); if (st.rel) p.set("relation", st.rel); if (st.hide) p.set("hide_isolated", "1"); if (st.focus) { p.set("focus", st.focus); p.set("depth", st.depth); } p.set("limit", st.limit); return p.toString(); };
    function chip(box, set, name, count) { const b = $("button", { class: "chip", onclick: () => { set.has(name) ? set.delete(name) : set.add(name); b.classList.toggle("on", set.has(name)); schedule(); } }, name + " " + count); box.append(b); }
    function renderFocus(label) {
      focusBar.replaceChildren();
      if (!st.focus) return;
      const dsel = $("select", { style: "width:auto", onchange: () => { st.depth = +dsel.value; schedule(); } }, [1, 2, 3, 4].map((i) => $("option", { value: i, selected: i === st.depth }, i + (i === 1 ? " hop" : " hops"))));
      focusBar.append($("span", {}, "Focused on: ", $("b", {}, (label || st.focus).slice(0, 60))), dsel, $("button", { class: "ghost sm", onclick: () => { st.focus = ""; renderFocus(); schedule(); } }, "Clear focus"));
    }
    function renderLegend() { legend.replaceChildren(); const G = { circle: "\u25CF", square: "\u25A0", diamond: "\u25C6", triangle: "\u25B2", ring: "\u25CB", cross: "\u271A" }; if (g3) for (const [c, sh] of g3.categories()) legend.append($("span", {}, $("b", {}, G[sh] || "\u25CF"), c)); }
    async function load() {
      const my = ++seq;
      try {
        const d = await api("/spaces/" + sid + "/graph?" + qs());
        if (my !== seq || !g3) return;
        if (!facetsBuilt) {
          facetsBuilt = true;
          Object.entries(d.facets.categories).sort((a, b) => b[1] - a[1]).forEach(([k, v]) => chip(catBox, st.cats, k, v));
          Object.entries(d.facets.tags).slice(0, 18).forEach(([k, v]) => chip(tagBox, st.tags, k, v));
          Object.entries(d.facets.relations).forEach(([k, v]) => rel.append($("option", { value: k }, k + " (" + v + ")")));
        }
        g3.setData(d.nodes, d.links); renderLegend(); empty.hidden = d.nodes.length > 0;
        const s = d.stats; stat.textContent = s.shown_nodes + " of " + s.total_nodes + " memories · " + s.shown_links + " links" + (s.truncated ? " · showing top " + s.shown_nodes + " of " + s.matched_nodes + " matches (raise the limit or add filters)" : "");
        if (st.focus && !st.focusLabel) { const f = d.nodes.find((n) => n.id === st.focus); if (f) { st.focusLabel = f.label; renderFocus(f.label); } }
        msg(out, "", false); out.replaceChildren();
      } catch (e) { msg(out, e.message, true); }
    }
    function schedule() { clearTimeout(timer); timer = setTimeout(load, 220); }
    q.addEventListener("keydown", (e) => { if (e.key === "Enter") { st.q = q.value.trim(); load(); } });
    q.addEventListener("input", () => { st.q = q.value.trim(); schedule(); });
    exp.addEventListener("change", () => { st.expand = exp.checked; if (st.q) schedule(); });
    min.addEventListener("change", () => { st.min = +min.value; schedule(); });
    rel.addEventListener("change", () => { st.rel = rel.value; schedule(); });
    lim.addEventListener("change", () => { st.limit = +lim.value; schedule(); });
    hide.addEventListener("change", () => { st.hide = hide.checked; schedule(); });

    async function showInfo(n) {
      info.replaceChildren();
      if (!n) return;
      const box = $("div", { class: "card" }, $("h3", {}, n.label), $("div", { class: "row mut" }, $("span", {}, "category: " + n.category), $("span", {}, "importance: " + n.importance), $("span", {}, "links: " + n.neighbors.length)), $("div", {}, n.tags.map((t) => $("span", { class: "tag" }, t))));
      const full = $("p", {}, ""); box.append(full);
      box.append($("div", { class: "row", style: "margin:10px 0" },
        $("button", { onclick: () => { killGraph(); detail(sid, n.id, body); } }, "Open memory"),
        $("button", { class: "ghost", onclick: () => { st.focus = n.id; st.focusLabel = n.label; renderFocus(n.label); load(); } }, "Focus on this memory")));
      if (n.neighbors.length) box.append($("h3", { style: "margin-top:14px" }, "Connected memories"), n.neighbors.map((x) => $("div", { class: "nb", onclick: () => g3.select(x.id) }, $("code", {}, x.dir === "out" ? "\u2192 " + x.rel : "\u2190 " + x.rel), x.label)));
      info.append(box);
      try { const m = await api("/spaces/" + sid + "/memories/" + n.id); full.textContent = m.memory.content; } catch (_) { /* label is enough */ }
    }
    const tool = (label, fn, on) => { const b = $("button", { class: "ghost sm" + (on ? " on" : ""), onclick: () => fn(b) }, label); return b; };
    const stage = $("div", { class: "g3d-stage" }, cv, empty,
      $("div", { class: "g3d-tools" },
        tool("Auto-rotate", (b) => { g3.setAutoRotate(!g3.isAutoRotate()); b.classList.toggle("on", g3.isAutoRotate()); }, true),
        tool("Labels", (b) => { g3.setLabels(!g3.isLabels()); b.classList.toggle("on", g3.isLabels()); }, true),
        tool("Reset view", () => g3.resetView()), tool("Re-layout", () => g3.relayout()),
        tool("Fullscreen", () => { document.fullscreenElement ? document.exitFullscreen() : stage.requestFullscreen && stage.requestFullscreen(); }),
        tool("PNG", () => { const a = $("a", { href: g3.png(), download: "memory-graph.png" }); a.click(); }),
        tool("3D HTML", async () => { const r = await raw("/spaces/" + sid + "/graph-html"); const b = await r.blob(); $("a", { href: URL.createObjectURL(b), download: "memory-graph.html" }).click(); })),
      legend);
    const reset = () => { st.q = ""; st.expand = false; st.cats.clear(); st.tags.clear(); st.min = 1; st.rel = ""; st.hide = false; st.focus = ""; st.focusLabel = ""; q.value = ""; exp.checked = false; min.value = 1; rel.value = ""; hide.checked = false; catBox.querySelectorAll(".on").forEach((b) => b.classList.remove("on")); tagBox.querySelectorAll(".on").forEach((b) => b.classList.remove("on")); renderFocus(); load(); };
    const filters = $("div", { class: "card g3d-filters" }, $("div", { class: "row", style: "justify-content:space-between" }, $("h3", { style: "margin:0" }, "Filters"), $("button", { class: "ghost sm", onclick: reset }, "Reset")),
      $("p", { class: "mut", style: "margin:4px 0 0;font-size:12px" }, "Applied by the server on every change."),
      $("label", {}, "Search"), q, $("label", { style: "display:flex;gap:6px;align-items:center;margin:8px 0 0" }, exp, "include related memories"),
      $("label", {}, "Importance"), min, $("label", {}, "Relation"), rel, $("label", {}, "Limit"), lim,
      $("label", { style: "display:flex;gap:6px;align-items:center;margin:12px 0 0" }, hide, "hide unconnected memories"),
      $("label", {}, "Categories (any)"), catBox, $("label", {}, "Tags (all selected)"), tagBox, focusBar, $("div", { style: "margin-top:14px" }, stat), out);
    body.replaceChildren($("div", { class: "g3d-layout" }, filters, $("div", { class: "g3d-main" }, stage, $("p", { class: "mut", style: "margin:-6px 0 16px;font-size:12px" }, "Drag to rotate · scroll or pinch to zoom · right-drag (or shift-drag) to pan · click a node for details · double-click to focus on it. Shapes show the category, size shows importance."), info)));
    g3 = BMGraph3D.create(cv, { onSelect: showInfo, onFocus: (d) => { st.focus = d.id; st.focusLabel = d.label; renderFocus(d.label); load(); } });
    S.g3d = g3;
    await load();
  }
  async function trash(sid, body) {
    const lv = listView({
      path: "/spaces/" + sid + "/trash", key: "trash", head: ["Memory", "Deleted", "Actions"], empty: "The trash is empty",
      cells: (t) => {
        const id = (t.memory && t.memory.id) || t.id;
        return [((t.memory && t.memory.content) || "").slice(0, 160), fmt(t.deleted_at), $("div", { class: "row tight" },
          $("button", { class: "ghost sm", onclick: () => guard(null, async () => { await api("/spaces/" + sid + "/trash/" + id + "/restore", { method: "POST" }); toast("Memory restored"); lv.reload(); }) }, "Restore"),
          $("button", { class: "danger sm", onclick: () => guard(null, async () => {
            if (await askConfirm({ title: "Delete permanently?", message: "This removes the memory from the trash for good. It cannot be restored.", danger: true, okLabel: "Delete permanently" })) {
              await api("/spaces/" + sid + "/trash/purge", { method: "POST", body: { ids: [id] } }); toast("Deleted permanently"); lv.reload();
            }
          }) }, "Delete permanently"))];
      },
      filters: [{ key: "q", type: "search", label: "Search the trash", placeholder: "Text inside a deleted memory" }],
    });
    body.replaceChildren($("div", { class: "card" }, $("div", { class: "row", style: "justify-content:space-between;align-items:flex-start" },
      $("div", {}, $("h3", { style: "margin:0" }, "Trash"), $("p", { class: "mut", style: "margin:4px 0 0;font-size:12px" }, "Deleted memories stay here until you restore them or empty the trash.")),
      $("button", { class: "danger", onclick: () => guard(null, async () => {
        if (await askConfirm({ title: "Empty the trash?", message: "Every memory in this trash is deleted permanently. This cannot be undone.", danger: true, okLabel: "Empty trash" })) {
          const r = await api("/spaces/" + sid + "/trash", { method: "DELETE" }); toast("Trash emptied (" + (r.deleted || 0) + " deleted)"); lv.reload();
        }
      }) }, "Empty trash")), lv.el));
  }

  async function members(sid, owner, body) {
    const u = $("input", { placeholder: "Exact username" });
    const lv = listView({
      path: "/spaces/" + sid + "/members", key: "members", head: ["User", "Name", "Role", ""], empty: "No members found",
      cells: (m) => [m.username, m.display_name, m.role, owner && m.role !== "owner" ? $("button", { class: "danger sm", onclick: () => guard(null, async () => { await api("/spaces/" + sid + "/members/" + m.id, { method: "DELETE" }); toast("Member removed"); lv.reload(); }) }, "Remove") : ""],
      filters: [{ key: "q", type: "search", label: "Search members", placeholder: "Username or name" }, { key: "role", type: "select", label: "Role", options: [["", "All roles"], ["owner", "Owner"], ["member", "Member"]] }], size: 10,
    });
    body.replaceChildren(owner ? $("div", { class: "card" }, $("h3", {}, "Add a member"), lf("Username", u, "Members can edit the memories in this space but cannot change its settings."), $("button", { onclick: () => guard(null, async () => { await api("/spaces/" + sid + "/members", { method: "POST", body: { username: u.value } }); toast("Member added"); u.value = ""; lv.reload(); }) }, "Add member")) : $("p", { class: "mut" }, "Members can edit memory content but not the memory settings."),
      $("div", { class: "card" }, lv.el));
  }

  function settings(sid, sp, body) {
    const n = $("input", { value: sp.name }), d = $("input", { value: sp.description });
    const file = $("input", { type: "file", accept: "application/json,.json" }), mode = $("select", {}, $("option", { value: "skip" }, "Skip memories that already exist"), $("option", { value: "overwrite" }, "Overwrite memories that already exist"));
    body.replaceChildren($("div", { class: "card" }, $("h3", {}, "General"), lf("Name", n), lf("Description", d),
      $("div", { class: "row" }, $("button", { onclick: () => guard(null, async () => { await api("/spaces/" + sid, { method: "PATCH", body: { name: n.value, description: d.value } }); toast("Saved"); }) }, "Save"),
        sid !== "default" ? $("button", { class: "danger", onclick: () => guard(null, async () => {
          if (await askConfirm({ title: "Delete this memory space?", message: "Every memory, detail and link inside it is deleted. This cannot be undone.", danger: true, okLabel: "Delete memory" })) {
            await api("/spaces/" + sid, { method: "DELETE" }); toast("Memory deleted"); go("/memory");
          }
        }) }, "Delete memory") : null)),
      $("div", { class: "card" }, $("h3", {}, "Export / import (JSON)"), $("p", { class: "mut", style: "margin-top:-6px" }, "The file contains every memory, detail and link of this space. It can be imported into a space on any database type."),
        $("div", { class: "row" }, $("button", { class: "ghost", onclick: () => guard(null, async () => { const nm = await download("/spaces/" + sid + "/export", {}, "memory-" + sp.name.replace(/\W+/g, "-") + ".json"); toast("Exported " + nm); }) }, "Export JSON")),
        $("div", { class: "cols", style: "margin-top:14px" }, lf("JSON file to import", file), lf("If a memory already exists", mode)),
        $("button", { onclick: () => guard(null, async () => { if (!file.files[0]) throw new Error("choose a JSON file first"); const data = await readJson(file.files[0]); const r = await api("/spaces/" + sid + "/import", { method: "POST", body: { data, mode: mode.value } }); const x = r.result; toast("Imported " + x.imported + ", overwritten " + (x.overwritten || 0) + ", skipped " + (x.skipped_existing || 0)); }) }, "Import JSON")));
  }

  // Searchable, paginated picker of memory spaces (selection survives page changes).
  function spacePicker(initial) {
    const sel = new Map(initial || []); const list = $("div"), pager = $("div", { class: "row tight" }), q = $("input", { type: "search", placeholder: "Search memory spaces" }), sum = $("div", { class: "chips" });
    let page = 0, total = 0, timer = 0; const size = 6;
    const names = new Map();
    function renderSum() { sum.replaceChildren(...(sel.size ? [...sel.entries()].map(([id, a]) => $("span", { class: "tag" }, (names.get(id) || id.slice(0, 6)) + " (" + a + ")")) : [$("span", { class: "mut" }, "Nothing selected yet")])); }
    async function load() {
      let r;
      try { r = await api("/spaces?limit=" + size + "&offset=" + page * size + "&q=" + encodeURIComponent(q.value.trim())); }
      catch (e) { list.replaceChildren($("div", { class: "empty" }, e.message)); pager.replaceChildren(); return; }
      total = r.total || 0;
      const rows = r.spaces || [];
      rows.forEach((s) => names.set(s.id, s.name));
      list.replaceChildren(...(rows.length ? rows.map((s) => { const c = $("input", { type: "checkbox", checked: sel.has(s.id), onchange: () => { c.checked ? sel.set(s.id, a.value) : sel.delete(s.id); renderSum(); } }); const a = $("select", { class: "acc", "aria-label": "Access for " + s.name, onchange: () => { if (sel.has(s.id)) { sel.set(s.id, a.value); renderSum(); } } }, $("option", { value: "read" }, "read only"), $("option", { value: "write" }, "read + write")); if (sel.get(s.id)) a.value = sel.get(s.id); return $("div", { class: "pick" }, $("label", { class: "chk" }, c, s.name), a); }) : [$("div", { class: "empty" }, "No memory spaces match")]));
      const pages = Math.max(1, Math.ceil(total / size)); pager.replaceChildren($("button", { type: "button", class: "ghost sm", disabled: page === 0, onclick: () => { page--; load(); } }, "Prev"), $("span", { class: "mut" }, "Page " + (page + 1) + " / " + pages + " · " + total + " spaces"), $("button", { type: "button", class: "ghost sm", disabled: page >= pages - 1, onclick: () => { page++; load(); } }, "Next")); renderSum();
    }
    q.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { page = 0; load(); }, 250); });
    load();
    return { el: $("div", {}, lf("Search memory spaces", q), list, pager, $("label", { style: "margin-top:10px" }, "Selected"), sum, $("small", { class: "hint" }, "Tick the memory spaces this token may use.")), get: () => [...sel.entries()].map(([id, a]) => ({ space_id: id, access: a })) };
  }

  async function access(tid) {
    if (tid) { const { token } = await api("/tokens/" + tid); return tokenDetail(token); }
    const name = $("input", { placeholder: "e.g. claude-desktop", maxlength: 80 }), days = $("input", { type: "number", min: 0, value: 90 }), picker = spacePicker();
    const tokenPre = newToken ? $("pre", { class: "tok" }, newToken.token) : null;
    const tokenCard = newToken ? $("div", { class: "card" }, $("h3", {}, "Token created"), $("p", { class: "mut", style: "margin-top:-6px" }, "Copy this token now - it is the only time it is shown in full (" + newToken.name + "). " + (newToken.revealable ? "You can reveal it again later from the token page if revealing stays enabled." : "Revealing is disabled, so it cannot be shown again - store it somewhere safe.")),
      tokenPre,
      $("div", { class: "row" }, copyButton("Copy token", newToken.token, tokenPre), $("button", { class: "ghost", onclick: () => { newToken = null; access(); } }, "I have saved it")),
      newToken.snippets ? [$("h4", { style: "margin-top:18px" }, "Ready-to-paste client configuration"), snippetBlock(newToken.snippets)] : null) : null;
    const tokens = listView({
      path: "/tokens", key: "tokens", head: ["Name", "Prefix", "Memories", "Expires", "Last used", "Status", ""], empty: "No API tokens yet",
      cells: (t) => [$("a", { href: "#/access/" + t.id }, t.name),
        $("span", {}, t.prefix + "...", t.last4 ? $("small", { class: "hint" }, "ends " + t.last4) : null),
        t.spaces.map((x) => x.name + " (" + x.access + ")").join(", "),
        t.expires_at ? $("span", {}, fmt(t.expires_at), " ", badge(when(t.expires_at), t.expires_at * 1000 < Date.now() ? "bad" : (t.expires_at * 1000 - Date.now()) < 7 * 86400000 ? "warn" : "")) : "never",
        t.last_used ? fmt(t.last_used) : "never",
        t.revoked ? badge("revoked", "bad") : badge("active", "ok"),
        $("div", { class: "row tight" },
          t.revealable ? showKeyModalButton(t) : (t.revoked ? null : $("span", { class: "mut" }, "not revealable")),
          deleteTokenButton(t, () => tokens.reload(), "danger sm"),
          $("a", { href: "#/access/" + t.id, class: "btn ghost sm" }, "Open"))],
      filters: [{ key: "q", type: "search", label: "Search tokens", placeholder: "Name or prefix" }, { key: "status", type: "select", label: "Status", options: [["", "All"], ["active", "Active"], ["expired", "Expired"], ["revoked", "Revoked"]] }],
      sorts: [["created", "Created"], ["name", "Name"], ["last_used", "Last used"], ["expires", "Expires"]], sort: "created", size: 10,
    });
    const shared = listView({
      path: "/spaces?scope=shared", key: "spaces", head: ["Memory", "Owner", "Role"], empty: "Nothing is shared with you yet", size: 10,
      cells: (s) => [$("a", { href: "#/memory/" + s.id }, s.name), s.owner, s.role],
      filters: [{ key: "q", type: "search", label: "Search", placeholder: "Memory name" }],
    });
    const url = location.origin + "/sse";
    const urlPre = $("pre", {}, url + "\nAuthorization: Bearer <token>");
    shell("/access", "Access", [tokenCard, $("div", { class: "card" }, $("h3", {}, "Create API token"),
      $("div", { class: "cols" }, lf("Token name", name, "A label so you can recognise this token later"), lf("Expiration (days)", days, "0 means the token never expires")),
      $("h3", { style: "margin-top:8px" }, "Memory access"), picker.el,
      $("div", { style: "margin-top:12px" }, $("button", { onclick: () => guard(null, async () => { const r = await api("/tokens", { method: "POST", body: { name: name.value, expires_days: +days.value, spaces: picker.get() } }); newToken = { name: r.info.name, token: r.token, snippets: r.snippets, revealable: r.revealable !== false && r.info.revealable !== false }; toast("Token created"); access(); }) }, "Create token"))),
      $("div", { class: "card" }, $("h3", {}, "How to connect"), $("p", { class: "mut", style: "margin-top:-6px" }, "Point your MCP client at the SSE endpoint and send the token as a Bearer header:"), urlPre,
        copyButton("Copy URL", url, urlPre)),
      $("div", { class: "card" }, $("div", { class: "row", style: "justify-content:space-between;align-items:flex-start" },
        $("div", {}, $("h3", { style: "margin:0" }, "Your tokens"), $("p", { class: "mut", style: "margin:4px 0 0;font-size:12px" }, "Revoked and expired tokens stay listed until you clean them up.")),
        $("button", { class: "ghost", onclick: () => guard(null, async () => {
          if (!(await askConfirm({ title: "Clean up tokens?", message: "Every revoked or expired token you own is deleted permanently. Active tokens are kept.", danger: true, okLabel: "Clean up" }))) return;
          const r = await api("/tokens/cleanup", { method: "POST" }); toast("Deleted " + (r.deleted || 0) + " token(s)"); tokens.reload();
        }) }, "Clean up revoked and expired")), tokens.el),
      $("div", { class: "card" }, $("h3", {}, "Shared with me"), shared.el)]);
  }

  // "Show key" asks for the account password, then reveals the plaintext (a <pre> with a Copy button) and
  // hides it again after 30 s. Inline on the token page, in a modal from the token list.
  async function revealKey(t) {
    const pw = await ask({ title: "Show the API token", label: "Your account password", type: "password", hint: "The token is revealed once your password is confirmed. It hides again after 30 seconds.", okLabel: "Show key" });
    if (pw == null) return null;
    if (!pw) throw new Error("enter your password");
    return api("/tokens/" + t.id + "/reveal", { method: "POST", body: { password: pw } });
  }
  function keyPanel(r, onHide) {
    const pre = $("pre", { class: "tok" }, r.token);
    return $("div", { class: "reveal" }, pre,
      $("div", { class: "row" }, copyButton("Copy token", r.token, pre), $("button", { class: "ghost sm", onclick: onHide }, "Hide now")),
      r.snippets ? snippetBlock(r.snippets) : null);
  }
  function showKeyButton(t) {
    const box = $("div"), btn = $("button", { class: "ghost sm", onclick: () => guard(null, async () => {
      if (btn.textContent === "Hide key") { clearTimeout(timer); box.replaceChildren(); btn.textContent = "Show key"; return; }
      const r = await revealKey(t);
      if (!r) return;
      box.replaceChildren(keyPanel(r, () => { clearTimeout(timer); box.replaceChildren(); btn.textContent = "Show key"; }));
      btn.textContent = "Hide key";
      clearTimeout(timer); timer = setTimeout(() => { box.replaceChildren(); btn.textContent = "Show key"; }, 30000);
    }) }, "Show key");
    let timer = 0;
    return $("div", { class: "reveal-wrap" }, btn, box);
  }
  // List version: the key is shown in a modal so the table stays readable, and the modal closes after 30 s.
  // "Hide now" must close the modal through its own resolver, so the Escape handler and the promise are
  // always cleaned up (removing the DOM node directly would leak both).
  function showKeyModalButton(t) {
    return $("button", { class: "ghost sm", onclick: () => guard(null, async () => {
      const r = await revealKey(t);
      if (!r) return;
      let timer = 0, close = () => {};
      const hide = () => { clearTimeout(timer); close(true); };
      openModal({
        title: "API token: " + t.name,
        content: keyPanel(r, hide),
        buttons: [{ label: "Done", primary: true }],
        onReady: (done) => { close = done; timer = setTimeout(hide, 30000); },
      }).then(() => clearTimeout(timer));
    }) }, "Show key");
  }

  // Permanently delete a token (separate from Revoke).
  function deleteTokenButton(t, after, cls) {
    return $("button", { class: cls || "danger", onclick: () => guard(null, async () => {
      if (!(await askConfirm({ title: "Delete this token permanently?", message: "\"" + t.name + "\" is removed for good, including its memory access. Any client using it stops working immediately. This cannot be undone.", danger: true, okLabel: "Delete permanently" }))) return;
      await api("/tokens/" + t.id, { method: "DELETE" }); toast("Token deleted"); if (after) after();
    }) }, "Delete permanently");
  }

  function tokenDetail(t, fresh) {
    const picker = spacePicker(t.spaces.map((x) => [x.space_id, x.access])); const nm = $("input", { value: t.name });
    const status = t.revoked ? badge("revoked", "bad") : t.expires_at && t.expires_at * 1000 < Date.now() ? badge("expired", "bad") : badge("active", "ok");
    const facts = $("div", { class: "facts" },
      $("div", {}, $("span", { class: "mut" }, "Status"), status),
      $("div", {}, $("span", { class: "mut" }, "Prefix"), $("code", {}, t.prefix + "...")),
      $("div", {}, $("span", { class: "mut" }, "Last 4 characters"), t.last4 ? $("code", {}, t.last4) : $("span", { class: "mut" }, "unknown")),
      $("div", {}, $("span", { class: "mut" }, "Expires"), t.expires_at ? fmt(t.expires_at) : "never"),
      $("div", {}, $("span", { class: "mut" }, "Last used"), t.last_used ? fmt(t.last_used) : "never"),
      $("div", {}, $("span", { class: "mut" }, "Regenerated"), t.regenerated_at ? fmt(t.regenerated_at) : "never"),
      $("div", {}, $("span", { class: "mut" }, "Revealable"), t.revealable ? badge("yes", "ok") : badge("no", "warn")));
    const keyCard = $("div", { class: "card" }, $("h3", {}, "Key"),
      $("p", { class: "mut", style: "margin-top:-6px" }, t.revealable
        ? "Revealing needs your account password and is recorded in the audit log. The key hides again after 30 seconds."
        : "This token cannot be revealed (revealing is disabled by the administrator, or the token was created before reveal support). Regenerate it to get a new revealable key."),
      $("div", { class: "row" }, t.revealable ? showKeyButton(t) : null,
        $("button", { class: "ghost", onclick: () => guard(null, async () => {
          if (!(await askConfirm({ title: "Regenerate this token?", message: "A new key is created with the same name, memory access and expiry. The current key stops working immediately, so update every client that uses it.", danger: true, okLabel: "Regenerate" }))) return;
          const pw = await ask({ title: "Confirm with your password", label: "Your account password", type: "password", okLabel: "Regenerate" });
          if (pw == null) return;
          const r = await api("/tokens/" + t.id + "/regenerate", { method: "POST", body: { password: pw } });
          toast("Token regenerated");
          // Re-render from the server so the status, last4, regenerated_at and revealable flags are current,
          // and keep the new plaintext on screen (it is the only time it can be copied).
          const view = (await api("/tokens/" + t.id)).token;
          tokenDetail(view, { token: r.token, snippets: r.snippets });
        }) }, "Regenerate")));
    const freshCard = fresh ? $("div", { class: "card" }, $("h3", {}, "New key"), $("p", { class: "mut", style: "margin-top:-6px" }, "The previous key stopped working. Copy the new one now - it is the only time it is shown in full."),
      (() => { const pre = $("pre", { class: "tok" }, fresh.token); return [$("div", {}, pre), $("div", { class: "row" }, copyButton("Copy token", fresh.token, pre))]; })(),
      fresh.snippets ? snippetBlock(fresh.snippets) : null) : null;
    shell("/access", "Token: " + t.name, [freshCard, $("div", { class: "card" }, facts,
      lf("Token name", nm), $("h3", { style: "margin-top:12px" }, "Memory access"), picker.el,
      $("div", { class: "row", style: "margin-top:12px" }, $("button", { onclick: () => guard(null, async () => { await api("/tokens/" + t.id, { method: "PATCH", body: { name: nm.value, spaces: picker.get() } }); toast("Saved"); }) }, "Save changes"),
        $("a", { href: "#/access", class: "btn ghost" }, "Back"))),
      keyCard,
      $("div", { class: "card" }, $("h3", {}, "Danger zone"),
        $("p", { class: "mut", style: "margin-top:-6px" }, "Revoking keeps the token in the list but stops it working. Deleting removes it for good."),
        $("div", { class: "row" },
          !t.revoked ? $("button", { class: "danger", onclick: () => guard(null, async () => {
            if (!(await askConfirm({ title: "Revoke this token?", message: "Clients using it stop working immediately. You can delete it afterwards.", danger: true, okLabel: "Revoke" }))) return;
            await api("/tokens/" + t.id + "/revoke", { method: "POST" }); toast("Token revoked"); go("/access");
          }) }, "Revoke") : null,
          deleteTokenButton(t, () => go("/access"))))]);
  }

  async function profile() {
    const u = S.user; const un = $("input", { value: u.username, autocomplete: "username" }), dn = $("input", { value: u.display_name }), em = $("input", { type: "email", value: u.email });
    const cur = pwInput({ autocomplete: "current-password" }), nw = pwInput({ autocomplete: "new-password" }), nw2 = pwInput({ autocomplete: "new-password" });
    const tf = $("div"); const out2 = $("div");
    if (S.cfg.twofa_enabled && !u.must_change_password) {
      if (u.twofa_enabled) {
        const pw = pwInput(), code = $("input", { placeholder: "6-digit code or backup code" });
        tf.replaceChildren($("p", {}, "Two-factor authentication is ", badge("ON", "ok"), " for " + u.email), lf("Your password", pw._wrap), lf("Code from your email", code, "Click the button once to receive a code, then enter it and click again."),
          $("button", { class: "ghost", onclick: () => guard(out2, async () => { const r = await api("/2fa/disable", { method: "POST", body: { password: pw.value, code: code.value } }); toast(r.code_sent ? "Code sent to your email. Enter it and click again." : "2FA disabled"); if (!r.code_sent) { S.user.twofa_enabled = false; profile(); } }) }, "Disable 2FA"));
      } else {
        const e2 = $("input", { type: "email", value: u.email, placeholder: "you@example.com" }), code = $("input", { placeholder: "6-digit code" });
        tf.replaceChildren($("p", { class: "mut" }, "Add a second step to your login: a code sent to your email."), lf("Email address for codes", e2), lf("Verification code", code, "Click the button once to receive a code, then enter it and click again."),
          $("button", { onclick: () => guard(out2, async () => { const r = await api("/2fa/enable", { method: "POST", body: { email: e2.value, code: code.value } }); if (r.code_sent) return toast("Code sent. Enter it and click again."); S.user.twofa_enabled = true; out2.replaceChildren($("div", { class: "card" }, $("b", {}, "Backup codes (shown once - store them safely):"), $("pre", {}, r.backup_codes.join("\n")))); }) }, "Enable 2FA"));
      }
    } else tf.replaceChildren($("span", { class: "mut" }, S.cfg.twofa_enabled ? "" : "Two-factor authentication is turned off by the administrator."));
    const sessions = u.must_change_password ? $("p", { class: "mut" }, "Change your password first.") : listView({
      path: "/auth/sessions", key: "sessions", head: ["Device", "IP", "Since", ""], empty: "No other sessions", size: 5,
      cells: (s) => [(s.user_agent || "").slice(0, 60), s.ip, fmt(s.created_at), $("button", { class: "danger sm", onclick: () => guard(null, async () => { await api("/auth/sessions/" + s.id, { method: "DELETE" }); toast("Session revoked"); profile(); }) }, "Revoke")],
    }).el;
    shell("/profile", "Profile", [u.must_change_password ? $("div", { class: "err" }, "You must change your password before continuing.") : null,
      $("div", { class: "card" }, $("h3", {}, "Account"), $("div", { class: "cols" }, lf("Username", un), lf("Display name", dn), lf("Email", em, "Used for two-factor codes")),
        $("button", { onclick: () => guard(null, async () => { const r = await api("/profile", { method: "PATCH", body: { username: un.value, display_name: dn.value, email: em.value } }); S.user = r.user; refreshChip(); toast("Profile saved"); }) }, "Save profile")),
      $("div", { class: "card" }, $("h3", {}, "Change password"), $("div", { class: "cols" }, lf("Current password", cur._wrap), lf("New password", nw._wrap, "At least 8 characters. Any characters are fine."), lf("Repeat new password", nw2._wrap)),
        $("button", { onclick: () => guard(null, async () => { if (nw.value !== nw2.value) throw new Error("the two new passwords do not match"); const r = await api("/auth/change-password", { method: "POST", body: { current_password: cur.value, new_password: nw.value } }); S.token = r.access_token; S.user = r.user; cur.value = nw.value = nw2.value = ""; refreshChip(); toast("Password changed"); setTimeout(() => go("/"), 600); }) }, "Change password")),
      $("div", { class: "card" }, $("h3", {}, "Two-factor authentication"), tf, out2),
      $("div", { class: "card" }, $("h3", {}, "Active sessions"), sessions, $("div", { style: "margin-top:12px" }, $("button", { class: "ghost", onclick: async () => { await api("/auth/logout-all", { method: "POST" }); logout(); } }, "Log out everywhere")))]);
  }

  // Edit one user: username, display name, email, active flag and a 2FA reset.
  function editUser(u, after) {
    const un = $("input", { value: u.username, autocomplete: "off" });
    const dn = $("input", { value: u.display_name });
    const em = $("input", { type: "email", value: u.email });
    const act = $("input", { type: "checkbox", checked: !!u.is_active });
    const r2fa = $("input", { type: "checkbox", checked: false, disabled: !u.twofa_enabled });
    const out = $("div", { class: "inline" });
    return openModal({
      title: "Edit " + u.username,
      content: $("div", {}, lf("Username", un, "Letters, digits, _ . -"), lf("Display name", dn), lf("Email", em, "Used for two-factor codes"),
        $("label", { class: "chk" }, act, $("span", {}, "Account is active", $("small", { class: "hint" }, u.role === "superadmin" ? "The superadmin cannot be deactivated." : "An inactive user cannot sign in."))),
        $("label", { class: "chk", style: "margin-top:12px" }, r2fa, $("span", {}, "Reset two-factor authentication", $("small", { class: "hint" }, u.twofa_enabled ? "Turns 2FA off and clears the backup codes; the user can enable it again." : "This user has not enabled 2FA."))),
        out),
      buttons: [
        { label: "Cancel", kind: "ghost", value: false },
        { label: "Save user", primary: true, onClick: (close) => {
          const body = { username: un.value.trim(), display_name: dn.value, email: em.value, is_active: act.checked };
          if (r2fa.checked && u.twofa_enabled) body.reset_2fa = true;
          api("/admin/users/" + u.id, { method: "PATCH", body })
            .then(() => { toast("User saved"); close(true); if (after) after(); })
            .catch((e) => { out.replaceChildren($("div", { class: "err" }, e.message)); });
          return false; // keep the modal open until the save succeeded
        } },
      ],
    });
  }

  async function adminUsers() {
    const f = { username: $("input", { placeholder: "letters, digits, _ . -", autocomplete: "off" }), display_name: $("input", { placeholder: "Full name" }), email: $("input", { type: "email", placeholder: "name@example.com" }) }; const pw = pwInput({ autocomplete: "new-password" });
    const lv = listView({
      path: "/admin/users", key: "users", head: ["User", "Name", "Email", "2FA", "Active", "Last login", "Actions"], empty: "No users found",
      cells: (u) => [u.username + (u.role === "superadmin" ? " (superadmin)" : ""), u.display_name, u.email, u.twofa_enabled ? "on" : "off", u.is_active ? badge("yes", "ok") : badge("no", "bad"), u.last_login ? fmt(u.last_login) : "never",
        $("div", { class: "row tight" },
          $("button", { class: "ghost sm", onclick: () => editUser(u, () => lv.reload()) }, "Edit"),
          $("button", { class: "ghost sm", onclick: () => guard(null, async () => {
            const p = await ask({ title: "Reset password for " + u.username, label: "New temporary password", type: "password", hint: "At least 8 characters. The user must change it at the next sign-in.", okLabel: "Reset password" });
            if (p == null) return;
            if (p.length < 8) throw new Error("the password must be at least 8 characters");
            await api("/admin/users/" + u.id, { method: "PATCH", body: { password: p } });
            toast("Password reset");
          }) }, "Reset password"),
          u.twofa_enabled ? $("button", { class: "ghost sm", onclick: () => guard(null, async () => { await api("/admin/users/" + u.id, { method: "PATCH", body: { reset_2fa: true } }); toast("2FA reset"); lv.reload(); }) }, "Reset 2FA") : null,
          u.role !== "superadmin" ? [$("button", { class: "ghost sm", onclick: () => guard(null, async () => { await api("/admin/users/" + u.id, { method: "PATCH", body: { is_active: !u.is_active } }); lv.reload(); }) }, u.is_active ? "Deactivate" : "Activate"),
            $("button", { class: "danger sm", onclick: () => guard(null, async () => {
              if (await askConfirm({ title: "Delete " + u.username + "?", message: "The account is removed and their memory spaces move to you. This cannot be undone.", danger: true, okLabel: "Delete user" })) {
                await api("/admin/users/" + u.id, { method: "DELETE" }); toast("User deleted"); lv.reload();
              }
            }) }, "Delete")] : null)],
      filters: [{ key: "q", type: "search", label: "Search users", placeholder: "Username, name or email" }, { key: "active", type: "select", label: "Status", options: [["", "All"], ["yes", "Active"], ["no", "Inactive"]] }, { key: "twofa", type: "select", label: "Two-factor", options: [["", "All"], ["on", "Enabled"], ["off", "Not enabled"]] }],
      sorts: [["created", "Created"], ["username", "Username"], ["last_login", "Last login"]], sort: "created", order: "asc", size: 25,
    });
    shell("/superadmin/users", "User Management", [$("div", { class: "card" }, $("h3", {}, "Create user"),
      $("div", { class: "cols" }, lf("Username", f.username, "3-32 characters"), lf("Display name", f.display_name), lf("Email", f.email), lf("Temporary password", pw._wrap, "At least 8 characters; the user must change it at first login")),
      $("button", { onclick: () => guard(null, async () => { await api("/admin/users", { method: "POST", body: { username: f.username.value, display_name: f.display_name.value, email: f.email.value, password: pw.value } }); toast("User created"); f.username.value = f.display_name.value = f.email.value = pw.value = ""; lv.reload(); }) }, "Create user")),
      $("div", { class: "card" }, lv.el)]);
  }

  async function siteSettings() {
    const { settings: s } = await api("/admin/site-settings"); const f = {};
    const txt = (k, label, hint, type) => { f[k] = $("input", { type: type || "text", value: s[k] || "" }); return lf(label, f[k], hint); };
    const num = (k, label, hint) => { f[k] = $("input", { type: "number", min: 0, value: s[k] || "" }); return lf(label, f[k], hint); };
    const sel = (k, label, opts, hint) => { f[k] = $("select", {}, opts.map(([v, l]) => $("option", { value: v, selected: String(s[k]) === v }, l))); return lf(label, f[k], hint); };
    f.smtp_password = pwInput({ placeholder: s.smtp_password && s.smtp_password.set ? "(stored - leave blank to keep)" : "" });
    const smtp = $("div", { class: "subcard" });
    const defaults = { starttls: "587", ssl: "465", none: "25" };
    function drawSmtp() {
      smtp.hidden = f.twofa_enabled.value !== "true";
      if (smtp.hidden) return;
      smtp.replaceChildren($("h4", {}, "Email (SMTP) server"), $("p", { class: "mut", style: "margin-top:-4px" }, "Codes are sent from this mailbox. " + (s.smtp_tested ? "Last test: sent successfully." : "Send a test email before saving - 2FA cannot be turned on until a test succeeds.")),
        $("div", { class: "cols" }, txt("smtp_host", "SMTP host", "e.g. smtp.gmail.com"), (() => { const p = txt("smtp_port", "SMTP port", "587 (STARTTLS), 465 (SSL) or 25"); return p; })(),
          sel("smtp_security", "Connection security", [["starttls", "STARTTLS (recommended)"], ["ssl", "SSL / TLS"], ["none", "None"]]), txt("smtp_username", "SMTP username", "Often your full email address"), lf("SMTP password", f.smtp_password._wrap, "Stored encrypted; never shown again"), txt("smtp_from_address", "From address", "e.g. no-reply@example.com"), txt("smtp_from_name", "From name")),
        $("div", { class: "cols" }, lf("Send the test email to", (f.test_to = $("input", { type: "email", placeholder: S.user.email || "you@example.com" })), "Defaults to your own email"),
          $("div", { class: "fld", style: "align-self:end" }, $("button", { class: "ghost", onclick: () => guard(null, async () => { await api("/admin/site-settings", { method: "PUT", body: { settings: smtpVals() } }); await api("/admin/site-settings/test-email", { method: "POST", body: { to: f.test_to.value } }); s.smtp_tested = true; toast("Test email sent - SMTP works"); drawSmtp(); }) }, "Save SMTP and send test email"))));
      f.smtp_security.addEventListener("change", () => { const p = f.smtp_port; if (!p.value || Object.values(defaults).includes(p.value)) p.value = defaults[f.smtp_security.value]; });
    }
    const smtpVals = () => Object.fromEntries(["smtp_host", "smtp_port", "smtp_security", "smtp_username", "smtp_password", "smtp_from_address", "smtp_from_name"].filter((k) => f[k]).map((k) => [k, f[k].value]));
    const twofa = sel("twofa_enabled", "Two-factor authentication by email", [["false", "Disabled"], ["true", "Enabled (users can opt in)"]], "When enabled, every user including the superadmin can turn it on in their profile.");
    f.twofa_enabled.addEventListener("change", drawSmtp);
    const collect = () => { const o = {}; for (const [k, el] of Object.entries(f)) if (el.value !== undefined && k !== "test_to") o[k] = ["register_enabled", "twofa_enabled"].includes(k) ? el.value === "true" : el.value; return o; };
    drawSmtp();
    shell("/superadmin/site-settings", "Site Settings", [
      $("div", { class: "card" }, $("h3", {}, "General"), $("div", { class: "cols" }, txt("site_name", "Site name", "Shown in the sidebar and browser title")), $("h3", {}, "Registration"), sel("register_enabled", "User self-registration", [["false", "Disabled (only the superadmin creates users)"], ["true", "Enabled (anyone can sign up as a user)"]], "Disabled is the safe default.")),
      $("div", { class: "card" }, $("h3", {}, "Login & sessions"), $("div", { class: "cols" }, num("access_ttl", "Access token lifetime (seconds)", "Default 900 (15 minutes)"), num("refresh_ttl", "Refresh token lifetime (seconds)", "Default 604800 (7 days)"), num("max_login_failures", "Failed logins before a 5-minute lockout", "Default 5; counted per address and username"))),
      $("div", { class: "card" }, $("h3", {}, "Two-factor authentication"), twofa, smtp),
      $("button", { onclick: () => guard(null, async () => { await api("/admin/site-settings", { method: "PUT", body: { settings: collect() } }); S.cfg = await api("/public/config"); toast("Settings saved"); }) }, "Save settings")]);
  }

  async function systemSettings() {
    const d = await api("/admin/system-settings"); const S2 = d.settings; const vals = {};
    for (const k of Object.keys(S2)) vals[k] = S2[k].value != null ? S2[k].value : "";
    const dbBox = $("div"), pw = pwInput({ placeholder: "Your superadmin password" }), copy = $("input", { type: "checkbox" }), locked = (k) => !!(S2[k] && S2[k].locked);
    const port = { postgresql: "5432", mysql: "3306" };
    function dbForm() {
      const eng = vals.db_engine || "sqlite"; const rows = [];
      const inp = (k, label, hint, o) => { const i = $("input", Object.assign({ value: vals[k] || "", disabled: locked(k) }, o || {})); i.addEventListener("input", () => { vals[k] = i.value; }); return lf(label + (locked(k) ? " (locked by environment)" : ""), i, hint); };
      if (eng === "sqlite") rows.push(inp("db_path", "Database file path", "Leave empty to use the default file (app.db in the data directory)", { placeholder: "/path/to/app.db" }));
      else {
        const sslOpts = eng === "postgresql" ? [["", "Default (prefer)"], ["disable", "Disable"], ["require", "Require"], ["verify-ca", "Verify CA"], ["verify-full", "Verify full"]] : [["", "Off"], ["require", "Require (no verification)"], ["verify-ca", "Verify CA"], ["verify-full", "Verify full"]];
        const ssl = $("select", { onchange: () => { vals.db_ssl_mode = ssl.value; } }, sslOpts.map(([v, l]) => $("option", { value: v, selected: v === (vals.db_ssl_mode || "") }, l)));
        const pass = pwInput({ placeholder: S2.db_password.set ? "(stored - leave blank to keep)" : "" }); pass.addEventListener("input", () => { vals.db_password = pass.value; });
        rows.push($("div", { class: "cols" }, inp("db_host", "Host", "Server name or IP", { placeholder: "db.example.com" }), inp("db_port", "Port", "Default " + port[eng], { placeholder: port[eng], type: "number" }), inp("db_name", "Database name"), inp("db_user", "User"), lf("Password", pass._wrap), lf("SSL mode", ssl), inp("db_timeout", "Connect timeout (seconds)", "", { type: "number" })));
      }
      dbBox.replaceChildren(...rows);
    }
    const engineSel = $("select", { disabled: locked("db_engine"), onchange: () => { vals.db_engine = engineSel.value; dbForm(); } }, d.supported_engines.map((o) => $("option", { value: o, selected: o === vals.db_engine }, { sqlite: "SQLite (file)", postgresql: "PostgreSQL", mysql: "MySQL / MariaDB" }[o] || o)));
    const dbVals = () => ({ settings: Object.fromEntries(Object.keys(vals).filter((k) => k.startsWith("db_")).map((k) => [k, vals[k]])) });
    const info = d.migrations["app database"];
    dbForm();

    // backup / migration (JSON)
    const inc = {}; const incBox = $("div", { class: "checks" });
    for (const [k, l, h] of [["users", "Users", "includes password hashes - keep the file private"], ["tokens", "API tokens", "token hashes, so existing tokens keep working"], ["settings", "Site settings", "SMTP password is never exported"], ["audit", "Audit log", ""], ["memories", "Memory content of every space", "can be large"]]) { const c = $("input", { type: "checkbox", checked: k !== "audit" }); inc[k] = c; incBox.append($("label", { class: "chk" }, c, $("span", {}, l, h ? $("small", { class: "hint" }, h) : null))); }
    const xpw = pwInput({ placeholder: "Your superadmin password" }), ipw = pwInput({ placeholder: "Your superadmin password" }), file = $("input", { type: "file", accept: "application/json,.json" });
    const mode = $("select", {}, $("option", { value: "skip" }, "Skip rows that already exist"), $("option", { value: "overwrite" }, "Overwrite rows that already exist")); const report = $("div");
    const showReport = (r) => { const rows = Object.entries(r).filter(([k, v]) => v && typeof v === "object" && "inserted" in v).map(([k, v]) => [k, String(v.inserted), String(v.updated), String(v.skipped), (v.conflicts || []).join("; ") || "-"]); const mem = Object.entries(r.memories || {}).map(([sid, v]) => [sid.slice(0, 8), JSON.stringify(v)]);
      report.replaceChildren($("h4", {}, r.dry_run ? "Preview (nothing was changed)" : "Import finished"), table(["Table", "Inserted", "Updated", "Skipped", "Conflicts"], rows), mem.length ? table(["Memory space", "Result"], mem) : null); };
    const doImport = (dry) => guard(null, async () => {
      if (!file.files[0]) throw new Error("choose a JSON file first");
      const data = await readJson(file.files[0]);
      if (!dry && !(await askConfirm({ title: "Import into this database?", message: "The JSON file is written into the current database (" + info.engine + "). Rows are " + (mode.value === "overwrite" ? "overwritten" : "skipped") + " when they already exist.", danger: mode.value === "overwrite", okLabel: "Import" }))) return;
      const r = await api("/admin/import", { method: "POST", body: { data, mode: mode.value, dry_run: dry, password: ipw.value } });
      showReport(r.report); toast(dry ? "Preview ready" : "Import finished");
    });

    // migrations table (bottom)
    const migRows = Object.entries(d.migrations).map(([name, m]) => [name, m.engine, m.target, (m.applied || []).join(", ") || "-", String(m.latest), m.pending && m.pending.length ? badge(m.pending.length + " pending", "warn") : badge("up to date", "ok")]);
    const other = Object.keys(S2).filter((k) => !k.startsWith("db_")); const g = {};
    const logSel = $("select", {}, ["debug", "info", "warning", "error"].map((o) => $("option", { value: o, selected: vals.log_level === o }, o))); g.log_level = logSel;
    g.token_default_days = $("input", { type: "number", min: 0, value: vals.token_default_days, disabled: locked("token_default_days") }); g.cors_origins = $("input", { value: vals.cors_origins, placeholder: "https://app.example.com, https://other.example.com", disabled: locked("cors_origins") });
    g.export_max_mb = $("input", { type: "number", min: 1, value: vals.export_max_mb || (d.limits && d.limits.export_max_mb) || 100, disabled: locked("export_max_mb") });
    g.allow_token_reveal = $("input", { type: "checkbox", checked: (vals.allow_token_reveal || "true") !== "false", disabled: locked("allow_token_reveal") });
    shell("/superadmin/system-settings", "System Settings", [
      $("div", { class: "card" }, $("h3", {}, "Database"), $("p", { class: "mut", style: "margin-top:-6px" }, "Active: " + info.target + (info.fallback_reason ? " - FALLBACK because: " + info.fallback_reason : "") + ". Memory content always stays in per-space SQLite files in " + d.data_dir + "; this database holds users, spaces, tokens, settings and audit."),
        lf("Database type", engineSel, "Pick where the application data lives. Only the fields for the chosen type are shown."), dbBox,
        $("div", { class: "row" }, $("button", { class: "ghost", onclick: () => guard(null, async () => { const r = await api("/admin/system-settings/test", { method: "POST", body: dbVals() }); toast("Connected: " + r.version + " (can create tables: " + r.can_create_tables + ")"); }) }, "Test connection")),
        $("label", { class: "chk", style: "margin-top:14px" }, copy, $("span", {}, "Copy the current data into the new database", $("small", { class: "hint" }, "The target must be empty. Leave unticked to start with the data that is already in the target."))),
        $("div", { class: "cols", style: "margin-top:10px" }, lf("Confirm with your password", pw._wrap), $("div", { class: "fld", style: "align-self:end" }, $("button", { class: "danger", onclick: () => guard(null, async () => {
          if (!(await askConfirm({ title: "Switch the database now?", message: "The application starts using the selected database. The old one is kept untouched, so you can switch back.", danger: true, okLabel: "Switch database" }))) return;
          const r = await api("/admin/system-settings/apply", { method: "POST", body: { ...dbVals(), password: pw.value, copy_data: copy.checked } });
          toast("Now using " + r.target + (r.copied ? " (data copied)" : r.seeded ? " (new empty database; superadmin recreated)" : ""));
          setTimeout(systemSettings, 900);
        }) }, "Save and apply")))),
      $("div", { class: "card" }, $("h3", {}, "Other variables"), $("p", { class: "mut", style: "margin-top:-6px" }, "Stored in system.db and applied live - no restart needed."),
        $("div", { class: "cols" },
          lf("Log level", logSel, "Applied immediately to the server logger; no restart needed."),
          lf("Default token lifetime (days)", g.token_default_days, "Used as the default when creating API tokens"),
          lf("Allowed CORS origins", g.cors_origins, "Comma separated; empty = same origin only. Read on every request, so a change applies at once."),
          lf("Export max MB", g.export_max_mb, "Largest JSON export or import allowed, in megabytes. Default " + (d.limits ? d.limits.export_max_mb : 100) + "."),
          $("div", { class: "fld" }, $("label", {}, "Allow revealing API tokens"),
            $("label", { class: "chk" }, g.allow_token_reveal, $("span", {}, "Users may show a token's key again with their account password")),
            $("small", { class: "hint" }, "Trade-off: to show a key again the plaintext is stored encrypted with the instance key. Someone who copies both the database and the key file could read it. When off, only the hash is kept and a token can only be regenerated."))),
        d.limits ? $("p", { class: "mut", style: "margin:4px 0 0;font-size:12px" }, "Active limit: exports and imports are capped at " + d.limits.export_max_mb + " MB.") : null,
        $("div", { class: "row", style: "margin-top:12px" }, $("button", { onclick: () => guard(null, async () => {
          const settings = Object.fromEntries(Object.entries(g).filter(([, el]) => !el.disabled).map(([k, el]) => [k, el.type === "checkbox" ? String(el.checked) : el.value]));
          const r = await api("/admin/system-settings", { method: "PUT", body: { settings } });
          if (r && r.limits) d.limits = r.limits;
          toast("Saved");
        }) }, "Save"),
          $("button", { class: "danger", onclick: () => guard(null, async () => {
            if (await askConfirm({ title: "Rotate the JWT secret?", message: "Every signed-in user, including you, is signed out and must log in again.", danger: true, okLabel: "Rotate secret" })) {
              await api("/admin/system-settings/rotate-jwt", { method: "POST" }); logout();
            }
          }) }, "Rotate JWT secret"))),
      $("div", { class: "card" }, $("h3", {}, "Backup, export and import (JSON)"), $("p", { class: "mut", style: "margin-top:-6px" }, "One engine-neutral JSON file works across SQLite, PostgreSQL and MySQL: export from one, switch the database above, import into the other."),
        $("h4", {}, "Export"), incBox, $("div", { class: "cols" }, lf("Confirm with your password", xpw._wrap)),
        $("button", { onclick: () => guard(null, async () => { const include = Object.entries(inc).filter(([, c]) => c.checked).map(([k]) => k); const nm = await download("/admin/export", { method: "POST", body: { include, password: xpw.value } }, "brainmemory-export.json"); toast("Exported " + nm); }) }, "Download JSON export"),
        $("h4", { style: "margin-top:22px" }, "Import into the current database (" + info.engine + ")"),
        $("div", { class: "cols" }, lf("Export file", file), lf("If a row already exists", mode), lf("Confirm with your password", ipw._wrap, "Not needed for a preview")),
        $("p", { class: "mut", style: "margin:0 0 10px;font-size:12px" }, "A file larger than " + (d.limits ? d.limits.export_max_mb : 100) + " MB is rejected; raise \"Export max MB\" above if you need bigger files."),
        $("div", { class: "row" }, $("button", { class: "ghost", onclick: () => doImport(true) }, "Preview (dry run)"), $("button", { onclick: () => doImport(false) }, "Import")), report),
      $("div", { class: "card" }, $("h3", {}, "Migrations"), $("p", { class: "mut", style: "margin-top:-6px" }, "Schema changes are applied automatically at startup. You can also run any pending migrations now."),
        table(["Database", "Engine", "Target", "Applied", "Latest", "Status"], migRows),
        $("div", { style: "margin-top:12px" }, $("button", { class: "ghost", onclick: () => guard(null, async () => { const r = await api("/admin/system-settings/migrate", { method: "POST" }); const n = Object.values(r.ran).reduce((a, x) => a + x.length, 0); toast(n ? n + " migration(s) applied" : "Everything is already up to date"); systemSettings(); }) }, "Run pending migrations")))]);
  }

  async function auditLog() {
    const fac = (await api("/admin/audit?facets=1&limit=1")).facets;
    const lv = listView({
      path: "/admin/audit", key: "audit", head: ["When", "Actor", "Action", "Target", "IP"], empty: "No audit entries", size: 50, sort: "", sorts: null,
      cells: (a) => [fmt(a.at), a.actor, a.action, a.target, a.ip],
      filters: [{ key: "q", type: "search", label: "Search", placeholder: "Actor, action or target" },
        { key: "action", type: "select", label: "Action", options: [["", "All actions"], ...fac.actions.map((x) => [x, x])] },
        { key: "actor", type: "select", label: "Actor", options: [["", "Everyone"], ...fac.actors.map((x) => [x, x])] },
        { key: "since", type: "date", label: "From date" }, { key: "until", type: "date", label: "To date" }],
    });
    shell("/superadmin/audit", "Audit Log", $("div", { class: "card" }, lv.el));
  }


  async function router() {
    killGraph();
    if (!(location.hash.slice(1) || "/").startsWith("/access")) newToken = null;
    const path = (location.hash.slice(1) || "/").split("?")[0]; const seg = path.split("/").filter(Boolean);
    if (path === "/login") return login();
    if (path === "/register") return register();
    if (!S.token && !(await refresh())) return go("/login");
    if (S.user.must_change_password && path !== "/profile") return go("/profile");
    if (seg[0] === "superadmin" && !isAdmin()) return go("/");
    try {
      if (path === "/") return await overview();
      if (seg[0] === "memory") return seg[1] ? await memoryPage(seg[1], seg[2]) : await memoryList();
      if (seg[0] === "access") return await access(seg[1]);
      if (path === "/profile") return await profile();
      if (path === "/superadmin/users") return await adminUsers();
      if (path === "/superadmin/site-settings") return await siteSettings();
      if (path === "/superadmin/system-settings") return await systemSettings();
      if (path === "/superadmin/audit") return await auditLog();
      go("/");
    } catch (e) { if (S.user) shell(path, "Error", $("div", { class: "err" }, e.message)); }
  }
  (async () => {
    if (localStorage.getItem("bm_theme") === "light") document.body.classList.add("light");
    if (localStorage.getItem("bm_side") === "hidden") document.body.classList.add("side-hidden");
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeSide(); if (e.key === "/" && !/^(INPUT|TEXTAREA|SELECT)$/.test((document.activeElement || {}).tagName || "")) { const i = document.querySelector("input[type=search]"); if (i) { e.preventDefault(); i.focus(); } } });
    window.addEventListener("resize", () => { if (!isMobile()) closeSide(); });
    try { S.cfg = await (await fetch("/api/public/config")).json(); } catch (_) {}
    document.title = S.cfg.site_name || "BrainMemory";
    window.addEventListener("hashchange", router); router();
  })();
})();
