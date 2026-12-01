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
    closeSide();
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
  function field(label, input) { return [$("label", {}, label), input]; }
  async function guard(out, fn) { try { await fn(); } catch (e) { msg(out, e.message, true); } }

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

  async function memoryList() {
    const { spaces } = await api("/spaces"); const out = $("div"); const n = $("input", { placeholder: "New memory name" }); const ds = $("input", { placeholder: "Description" });
    shell("/memory", "Memory", [$("div", { class: "card" }, $("div", { class: "row" }, n, ds, $("button", { onclick: () => guard(out, async () => { const r = await api("/spaces", { method: "POST", body: { name: n.value, description: ds.value } }); go("/memory/" + r.space.id); }) }, "Create memory")), out),
      $("div", { class: "card" }, table(["Name", "Description", "Owner", "Role", "Members", "Memories"], spaces.map((s) => [$("a", { href: "#/memory/" + s.id }, s.name), s.description, s.owner, s.role, String(s.members), String(s.memories)])))]);
  }

  async function memoryPage(sid, tab) {
    killGraph();
    tab = tab || "browse";
    const info = await api("/spaces/" + sid); const sp = info.space; const owner = sp.role === "owner";
    const tabs = [["browse", "Browse"], ["graph", "Graph"], ["trash", "Trash"], ["members", "Members"]]; if (owner) tabs.push(["settings", "Settings"]);
    const body = $("div"); const out = $("div");
    const view = { browse: () => browse(sid, body), graph: () => graph(sid, body), trash: () => trash(sid, body), members: () => members(sid, info, owner, body), settings: () => settings(sid, sp, body) }[tab] || (() => {});
    shell("/memory", sp.name, [$("div", { class: "mut" }, sp.description), $("div", { class: "tabs" }, tabs.map(([k, t]) => $("a", { href: "#/memory/" + sid + (k === "browse" ? "" : "/" + k), class: k === tab ? "on" : "" }, t))), body, out]);
    await view();
  }
  async function browse(sid, body) {
    const q = $("input", { placeholder: "Search memories (BM25 + graph)" }); const list = $("div"); const out = $("div"); const nc = $("textarea", { placeholder: "New memory content" }); const nt = $("input", { placeholder: "tags, comma separated" }); const ni = $("select", {}, [1, 2, 3, 4, 5].map((i) => $("option", { value: i, selected: i === 3 }, "importance " + i)));
    async function load() {
      const d = await api("/spaces/" + sid + "/memories?limit=100&q=" + encodeURIComponent(q.value));
      list.replaceChildren(table(["Memory", "Category", "Tags", "Imp", ""], d.memories.map((m) => [m.content.slice(0, 160), m.category, m.tags.map((t) => $("span", { class: "tag" }, t)), String(m.importance), $("button", { class: "ghost sm", onclick: () => detail(sid, m.id, body) }, "Open")])));
    }
    body.replaceChildren($("div", { class: "card" }, $("div", { class: "row" }, q, $("button", { onclick: load }, "Search"))), $("div", { class: "card" }, nc, $("div", { class: "row" }, nt, ni, $("button", { onclick: () => guard(out, async () => { await api("/spaces/" + sid + "/memories", { method: "POST", body: { content: nc.value, tags: nt.value.split(",").map((x) => x.trim()).filter(Boolean), importance: +ni.value } }); nc.value = ""; load(); }) }, "Add memory")), out), $("div", { class: "card" }, list));
    q.addEventListener("keydown", (e) => e.key === "Enter" && load()); await load();
  }
  async function detail(sid, mid, body) {
    const d = await api("/spaces/" + sid + "/memories/" + mid); const out = $("div"); const c = $("textarea", {}, d.memory.content); c.value = d.memory.content; const nd = $("input", { placeholder: "Add detail" }); const target = $("input", { placeholder: "Link to memory id" }); const rel = $("input", { placeholder: "relation (related_to)" });
    const reload = () => detail(sid, mid, body);
    body.replaceChildren($("div", { class: "card" }, $("button", { class: "ghost sm", onclick: () => memoryPage(sid) }, "← Back"), $("p", { class: "mut" }, "id " + mid + " · " + d.memory.category + " · updated " + fmt(d.memory.updated_at)), c,
      $("div", { class: "row", style: "margin-top:8px" }, $("button", { onclick: () => guard(out, async () => { await api("/spaces/" + sid + "/memories/" + mid, { method: "PATCH", body: { content: c.value } }); msg(out, "Saved"); }) }, "Save"),
        $("button", { class: "danger", onclick: () => guard(out, async () => { if (confirm("Move to trash?")) { await api("/spaces/" + sid + "/memories/" + mid, { method: "DELETE" }); memoryPage(sid); } }) }, "Delete")), out),
      $("div", { class: "card" }, $("h3", {}, "Details"), d.details.map((x) => $("div", { class: "row" }, $("span", {}, x.content), $("button", { class: "danger sm", onclick: () => guard(out, async () => { await api("/spaces/" + sid + "/details/" + x.id, { method: "DELETE" }); reload(); }) }, "×"))),
        $("div", { class: "row" }, nd, $("button", { onclick: () => guard(out, async () => { await api("/spaces/" + sid + "/memories/" + mid + "/details", { method: "POST", body: { content: nd.value } }); reload(); }) }, "Add"))),
      $("div", { class: "card" }, $("h3", {}, "Links"), [...d.links.outgoing.map((l) => ["→", l.target_id, l]), ...d.links.incoming.map((l) => ["←", l.source_id, l])].map(([a, id, l]) => $("div", { class: "row" }, a, $("code", {}, l.relation), $("a", { href: "#/memory/" + sid, onclick: (e) => { e.preventDefault(); detail(sid, id, body); } }, id.slice(0, 8)),
        $("button", { class: "danger sm", onclick: () => guard(out, async () => { await api("/spaces/" + sid + "/links", { method: "DELETE", body: { source_id: l.source_id, target_id: l.target_id, relation: l.relation } }); reload(); }) }, "×"))),
        $("div", { class: "row" }, target, rel, $("button", { onclick: () => guard(out, async () => { await api("/spaces/" + sid + "/links", { method: "POST", body: { source_id: mid, target_id: target.value.trim(), relation: rel.value.trim() || "related_to" } }); reload(); }) }, "Link"))),
      $("div", { class: "card" }, $("h3", {}, "History"), table(["Version", "When", "Change", "Content then"], (d.history || []).map((x) => ["v" + x.version, fmt(x.changed_at || x.created_at), x.change || "", ((x.memory && x.memory.content) || "").slice(0, 90)]))));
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
    const d = await api("/spaces/" + sid + "/trash"); const out = $("div");
    body.replaceChildren($("div", { class: "card" }, table(["Memory", "Deleted", ""], d.trash.map((t) => [((t.memory && t.memory.content) || t.content || "").slice(0, 120), fmt(t.deleted_at), $("button", { class: "ghost sm", onclick: () => guard(out, async () => { await api("/spaces/" + sid + "/trash/" + (t.memory_id || t.id) + "/restore", { method: "POST" }); toast("Memory restored"); trash(sid, body); }) }, "Restore")])), out));
  }
  async function members(sid, info, owner, body) {
    const out = $("div"); const u = $("input", { placeholder: "Username to add" });
    body.replaceChildren($("div", { class: "card" }, table(["User", "Role", ""], info.members.map((m) => [m.username, m.role, owner && m.role !== "owner" ? $("button", { class: "danger sm", onclick: () => guard(out, async () => { await api("/spaces/" + sid + "/members/" + m.id, { method: "DELETE" }); toast("Member removed"); memoryPage(sid, "members"); }) }, "Remove") : ""])),
      owner ? $("div", { class: "row" }, u, $("button", { onclick: () => guard(out, async () => { await api("/spaces/" + sid + "/members", { method: "POST", body: { username: u.value } }); toast("Member added"); memoryPage(sid, "members"); }) }, "Add member")) : $("p", { class: "mut" }, "Members can edit memory content but not the memory settings."), out));
  }
  function settings(sid, sp, body) {
    const out = $("div"); const n = $("input", { value: sp.name }); const d = $("input", { value: sp.description });
    body.replaceChildren($("div", { class: "card" }, field("Name", n), field("Description", d), $("div", { class: "row", style: "margin-top:10px" }, $("button", { onclick: () => guard(out, async () => { await api("/spaces/" + sid, { method: "PATCH", body: { name: n.value, description: d.value } }); msg(out, "Saved"); }) }, "Save"),
      sid !== "default" ? $("button", { class: "danger", onclick: () => guard(out, async () => { if (confirm("Delete this memory and everything in it?")) { await api("/spaces/" + sid, { method: "DELETE" }); go("/memory"); } }) }, "Delete memory") : null), out));
  }

  async function access(tid) {
    const [{ tokens }, { spaces }] = await Promise.all([api("/tokens"), api("/spaces")]); const out = $("div"); const shared = spaces.filter((s) => s.owner !== S.user.username);
    if (tid) { const t = tokens.find((x) => x.id === tid); if (!t) return go("/access"); return tokenDetail(t, spaces); }
    const name = $("input", { placeholder: "Token name" }); const days = $("input", { type: "number", placeholder: "Expires in days (0 = never)", value: 90 }); const picks = {};
    const checks = spaces.map((s) => { const c = $("input", { type: "checkbox", style: "width:auto" }); const a = $("select", { style: "width:auto" }, $("option", { value: "read" }, "read"), $("option", { value: "write" }, "write")); picks[s.id] = [c, a]; return $("div", { class: "row" }, c, s.name, a); });
    const tokenCard = newToken ? $("div", { class: "card" }, $("b", {}, "Copy this token now - it is shown only once (" + newToken.name + "):"), $("pre", {}, newToken.token),
      $("div", { class: "row" }, $("button", { onclick: async () => { try { await navigator.clipboard.writeText(newToken.token); toast("Token copied"); } catch (_) { toast("Select the token text and copy it manually", true); } } }, "Copy"), $("button", { class: "ghost", onclick: () => { newToken = null; access(); } }, "I have saved it"))) : null;
    shell("/access", "Access", [tokenCard, $("div", { class: "card" }, $("h3", {}, "Create API token"), $("div", { class: "row" }, name, days), $("p", { class: "mut" }, "Memory spaces this token may use:"), checks,
      $("div", { style: "margin-top:10px" }, $("button", { onclick: () => guard(out, async () => {
        const sel = Object.entries(picks).filter(([, [c]]) => c.checked).map(([id, [, a]]) => ({ space_id: id, access: a.value }));
        const r = await api("/tokens", { method: "POST", body: { name: name.value, expires_days: +days.value, spaces: sel } });
        newToken = { name: r.info.name, token: r.token };
        toast("Token created"); access();
      }) }, "Create token")), out),
      $("div", { class: "card" }, $("h3", {}, "How to connect"), $("p", { class: "mut" }, "Point your MCP client at the SSE endpoint and send the token as a Bearer header:"), $("pre", {}, location.origin + "/sse\nAuthorization: Bearer <token>")),
      $("div", { class: "card" }, $("h3", {}, "Your tokens"), table(["Name", "Prefix", "Memories", "Expires", "Last used", "Status"], tokens.map((t) => [$("a", { href: "#/access/" + t.id }, t.name), t.prefix + "…", t.spaces.map((x) => x.name + " (" + x.access + ")").join(", "), fmt(t.expires_at), fmt(t.last_used), t.revoked ? "revoked" : "active"]))),
      $("div", { class: "card" }, $("h3", {}, "Shared with me"), shared.length ? table(["Memory", "Owner", "Role"], shared.map((s) => [$("a", { href: "#/memory/" + s.id }, s.name), s.owner, s.role])) : $("span", { class: "mut" }, "Nothing shared with you yet."))]);
  }
  function tokenDetail(t, spaces) {
    const out = $("div"); const picks = {};
    const rows = spaces.map((s) => { const g = t.spaces.find((x) => x.space_id === s.id); const c = $("input", { type: "checkbox", style: "width:auto", checked: !!g }); const a = $("select", { style: "width:auto" }, $("option", { value: "read", selected: !g || g.access === "read" }, "read"), $("option", { value: "write", selected: g && g.access === "write" }, "write")); picks[s.id] = [c, a]; return $("div", { class: "row" }, c, s.name, a); });
    shell("/access", "Token: " + t.name, [$("div", { class: "card" }, $("p", { class: "mut" }, t.prefix + "… · " + (t.revoked ? "revoked" : "active")), rows,
      $("div", { class: "row", style: "margin-top:10px" }, $("button", { onclick: () => guard(out, async () => { const sel = Object.entries(picks).filter(([, [c]]) => c.checked).map(([id, [, a]]) => ({ space_id: id, access: a.value })); await api("/tokens/" + t.id, { method: "PATCH", body: { spaces: sel } }); msg(out, "Saved"); }) }, "Save access"),
        $("button", { class: "danger", onclick: () => guard(out, async () => { await api("/tokens/" + t.id, { method: "DELETE" }); go("/access"); }) }, "Revoke")), out)]);
  }

  async function profile() {
    const out = $("div"); const u = S.user; const un = $("input", { value: u.username }); const dn = $("input", { value: u.display_name }); const em = $("input", { value: u.email });
    const cur = $("input", { type: "password" }); const nw = $("input", { type: "password" });
    const { sessions } = u.must_change_password ? { sessions: [] } : await api("/auth/sessions");
    const tf = $("div"); const out2 = $("div");
    if (S.cfg.twofa_enabled && !u.must_change_password) {
      if (u.twofa_enabled) { const pw = $("input", { type: "password", placeholder: "Password" }); const code = $("input", { placeholder: "Email code" });
        tf.replaceChildren($("p", {}, "2FA is ON for " + u.email), pw, code, $("div", { class: "row", style: "margin-top:8px" }, $("button", { class: "ghost", onclick: () => guard(out2, async () => { const r = await api("/2fa/disable", { method: "POST", body: { password: pw.value, code: code.value } }); msg(out2, r.code_sent ? "Code sent to your email; enter it and click again." : "2FA disabled"); if (!r.code_sent) { S.user.twofa_enabled = false; profile(); } }) }, "Disable 2FA")));
      } else { const e2 = $("input", { value: u.email, placeholder: "Email for codes" }); const code = $("input", { placeholder: "Code from email" });
        tf.replaceChildren(e2, code, $("div", { class: "row", style: "margin-top:8px" }, $("button", { onclick: () => guard(out2, async () => { const r = await api("/2fa/enable", { method: "POST", body: { email: e2.value, code: code.value } }); if (r.code_sent) return msg(out2, "Code sent. Enter it and click again."); S.user.twofa_enabled = true; out2.replaceChildren($("div", { class: "card" }, $("b", {}, "Backup codes (shown once):"), $("pre", {}, r.backup_codes.join("\n")))); }) }, "Enable 2FA")));
      }
    } else tf.replaceChildren($("span", { class: "mut" }, S.cfg.twofa_enabled ? "" : "Two-factor authentication is disabled by the administrator."));
    shell("/profile", "Profile", [u.must_change_password ? $("div", { class: "err" }, "You must change your password before continuing.") : null,
      $("div", { class: "card" }, field("Username", un), field("Display name", dn), field("Email", em), $("div", { style: "margin-top:10px" }, $("button", { onclick: () => guard(out, async () => { const r = await api("/profile", { method: "PATCH", body: { username: un.value, display_name: dn.value, email: em.value } }); S.user = r.user; refreshChip(); msg(out, "Profile saved"); }) }, "Save profile")), out),
      $("div", { class: "card" }, $("h3", {}, "Change password"), field("Current password", cur), field("New password (8+ chars, uppercase, digit)", nw), $("div", { style: "margin-top:10px" }, $("button", { onclick: () => guard(out, async () => { const r = await api("/auth/change-password", { method: "POST", body: { current_password: cur.value, new_password: nw.value } }); S.token = r.access_token; S.user = r.user; cur.value = ""; nw.value = ""; refreshChip(); msg(out, "Password changed"); setTimeout(() => go("/"), 600); }) }, "Change password"))),
      $("div", { class: "card" }, $("h3", {}, "Two-factor authentication"), tf, out2),
      $("div", { class: "card" }, $("h3", {}, "Active sessions"), table(["Device", "IP", "Since", ""], sessions.map((s) => [s.user_agent.slice(0, 50), s.ip, fmt(s.created_at), $("button", { class: "danger sm", onclick: async () => { await api("/auth/sessions/" + s.id, { method: "DELETE" }); profile(); } }, "Revoke")])), $("button", { class: "ghost", onclick: async () => { await api("/auth/logout-all", { method: "POST" }); logout(); } }, "Log out everywhere"))]);
  }

  async function adminUsers() {
    const { users } = await api("/admin/users"); const out = $("div"); const f = {}; for (const k of ["username", "password", "email", "display_name"]) f[k] = $("input", { type: k === "password" ? "password" : "text", placeholder: k });
    shell("/superadmin/users", "User Management", [$("div", { class: "card" }, $("h3", {}, "Create user"), $("div", { class: "row" }, Object.values(f), $("button", { onclick: () => guard(out, async () => { await api("/admin/users", { method: "POST", body: Object.fromEntries(Object.entries(f).map(([k, v]) => [k, v.value])) }); adminUsers(); }) }, "Create")), out),
      $("div", { class: "card" }, table(["User", "Email", "Role", "2FA", "Active", "Last login", ""], users.map((u) => [u.username, u.email, u.role, u.twofa_enabled ? "on" : "off", u.is_active ? "yes" : "no", fmt(u.last_login),
        $("div", { class: "row" },
          $("button", { class: "ghost sm", onclick: () => guard(out, async () => { const p = prompt("New temporary password (8+ chars, uppercase, digit):"); if (p) { await api("/admin/users/" + u.id, { method: "PATCH", body: { password: p } }); msg(out, "Password reset"); } }) }, "Reset password"),
          u.twofa_enabled ? $("button", { class: "ghost sm", onclick: () => guard(out, async () => { await api("/admin/users/" + u.id, { method: "PATCH", body: { reset_2fa: true } }); adminUsers(); }) }, "Reset 2FA") : null,
          u.role !== "superadmin" ? [$("button", { class: "ghost sm", onclick: () => guard(out, async () => { await api("/admin/users/" + u.id, { method: "PATCH", body: { is_active: !u.is_active } }); adminUsers(); }) }, u.is_active ? "Deactivate" : "Activate"),
            $("button", { class: "danger sm", onclick: () => guard(out, async () => { if (confirm("Delete user? Their memories move to you.")) { await api("/admin/users/" + u.id, { method: "DELETE" }); adminUsers(); } }) }, "Delete")] : null)])))]);
  }
  async function siteSettings() {
    const { settings: s } = await api("/admin/site-settings"); const out = $("div"); const f = {};
    const text = (k, label, type) => { f[k] = $("input", { type: type || "text", value: type === "password" ? "" : s[k] || "", placeholder: type === "password" ? (s[k] && s[k].set ? "(stored - leave blank to keep)" : "") : "" }); return field(label, f[k]); };
    const bool = (k, label) => { f[k] = $("select", {}, $("option", { value: "false", selected: !s[k] }, "Disabled"), $("option", { value: "true", selected: !!s[k] }, "Enabled")); return field(label, f[k]); };
    const collect = () => Object.fromEntries(Object.entries(f).map(([k, v]) => [k, v.tagName === "SELECT" && (v.value === "true" || v.value === "false") ? v.value === "true" : v.value]));
    const to = $("input", { placeholder: "Send test email to" });
    shell("/superadmin/site-settings", "Site Settings", [$("div", { class: "card" }, text("site_name", "Site name"), bool("register_enabled", "User registration (default: disabled)"), text("access_ttl", "Access token lifetime (seconds)"), text("refresh_ttl", "Refresh token lifetime (seconds)"), text("max_login_failures", "Max failed logins before lockout")),
      $("div", { class: "card" }, $("h3", {}, "Two-factor authentication (email)"), $("p", { class: "mut" }, "Disabled by default. Needs working SMTP; send a successful test email first."), bool("twofa_enabled", "2FA system"), text("smtp_host", "SMTP host"), text("smtp_port", "SMTP port"),
        field("SMTP security", (f.smtp_security = $("select", {}, ["starttls", "ssl", "none"].map((o) => $("option", { value: o, selected: s.smtp_security === o }, o))))), text("smtp_username", "SMTP username"), text("smtp_password", "SMTP password", "password"), text("smtp_from_address", "From address"), text("smtp_from_name", "From name"),
        $("div", { class: "row", style: "margin-top:10px" }, to, $("button", { class: "ghost", onclick: () => guard(out, async () => { await api("/admin/site-settings", { method: "PUT", body: { settings: Object.fromEntries(Object.entries(collect()).filter(([k]) => k.startsWith("smtp_"))) } }); await api("/admin/site-settings/test-email", { method: "POST", body: { to: to.value } }); msg(out, "Test email sent"); }) }, "Save SMTP & send test"))),
      $("button", { onclick: () => guard(out, async () => { await api("/admin/site-settings", { method: "PUT", body: { settings: collect() } }); const c = await api("/public/config"); S.cfg = c; msg(out, "Saved"); }) }, "Save settings"), out]);
  }
  async function systemSettings() {
    const d = await api("/admin/system-settings"); const out = $("div"); const dbOut = $("div"); const f = {}; const S2 = d.settings;
    const DB = ["db_engine", "db_path", "db_host", "db_port", "db_name", "db_user", "db_password", "db_ssl_mode", "db_timeout"];
    const input = (k) => { const v = S2[k]; let el;
      if (k === "db_engine") el = $("select", {}, d.supported_engines.map((o) => $("option", { value: o, selected: v.value === o }, o)));
      else el = $("input", { type: k === "db_password" ? "password" : "text", value: v.value != null ? v.value : "", placeholder: v.set ? "(stored - leave blank to keep)" : "", disabled: v.locked });
      f[k] = el; return field(k + (v.locked ? " (locked by env)" : ""), el); };
    const dbVals = () => ({ settings: Object.fromEntries(DB.map((k) => [k, f[k].value])) });
    const pw = $("input", { type: "password", placeholder: "Your superadmin password (to confirm)" }); const copy = $("input", { type: "checkbox", style: "width:auto" });
    const other = Object.keys(S2).filter((k) => !DB.includes(k)); const g = {};
    const info = d.migrations["app database"];
    shell("/superadmin/system-settings", "System Settings", [
      $("div", { class: "card" }, $("h3", {}, "Database"), $("p", { class: "mut" }, "Active: " + info.target + (info.fallback_reason ? "  - FALLBACK: " + info.fallback_reason : "") + ". Memory content stays in per-space SQLite files; this database holds users, spaces, tokens, settings and audit. Data dir: " + d.data_dir),
        DB.map(input),
        $("div", { class: "row", style: "margin-top:10px" }, $("button", { class: "ghost", onclick: () => guard(dbOut, async () => { const r = await api("/admin/system-settings/test", { method: "POST", body: dbVals() }); msg(dbOut, "OK - " + r.version + " (" + r.target + "), can create tables: " + r.can_create_tables); }) }, "Test connection")),
        $("div", { class: "row", style: "margin-top:10px" }, copy, $("span", {}, "Copy existing data to the new database (target must be empty)")),
        $("div", { class: "row", style: "margin-top:10px" }, pw, $("button", { class: "danger", onclick: () => guard(dbOut, async () => { if (!confirm("Switch the application database now? The old one is kept untouched.")) return; const r = await api("/admin/system-settings/apply", { method: "POST", body: { ...dbVals(), password: pw.value, copy_data: copy.checked } }); msg(dbOut, "Switched to " + r.target + (r.copied ? " (data copied)" : r.seeded ? " (new empty database, superadmin recreated)" : "")); setTimeout(systemSettings, 1200); }) }, "Save & Apply")), dbOut),
      $("div", { class: "card" }, $("h3", {}, "Other system variables"), $("p", { class: "mut" }, "Stored in system.db and applied live - no restart needed."), other.map((k) => { const v = S2[k]; g[k] = $("input", { value: v.value != null ? v.value : "", placeholder: v.set ? "(stored)" : "", disabled: v.locked }); return field(k + (v.locked ? " (locked by env)" : ""), g[k]); }),
        $("div", { style: "margin-top:10px" }, $("button", { onclick: () => guard(out, async () => { await api("/admin/system-settings", { method: "PUT", body: { settings: Object.fromEntries(Object.entries(g).filter(([, v]) => !v.disabled).map(([k, v]) => [k, v.value])) } }); msg(out, "Saved"); }) }, "Save"), " ", $("button", { class: "danger", onclick: () => guard(out, async () => { if (confirm("Rotating the JWT secret logs everyone out.")) { await api("/admin/system-settings/rotate-jwt", { method: "POST" }); logout(); } }) }, "Rotate JWT secret")), out),
      $("div", { class: "card" }, $("h3", {}, "Migrations"), $("pre", {}, JSON.stringify(d.migrations, null, 2)))]);
  }
  async function auditLog() {
    const { audit } = await api("/admin/audit?limit=200");
    shell("/superadmin/audit", "Audit Log", $("div", { class: "card" }, table(["When", "Actor", "Action", "Target", "IP"], audit.map((a) => [fmt(a.at), a.actor, a.action, a.target, a.ip]))));
  }

  // ---- router ----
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
    document.addEventListener("keydown", (e) => e.key === "Escape" && closeSide());
    window.addEventListener("resize", () => { if (!isMobile()) closeSide(); });
    try { S.cfg = await (await fetch("/api/public/config")).json(); } catch (_) {}
    document.title = S.cfg.site_name || "BrainMemory";
    window.addEventListener("hashchange", router); router();
  })();
})();
