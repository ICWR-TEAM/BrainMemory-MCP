/* BMGraph3D - dependency-free interactive 3D force graph on a 2D canvas (black/white theme).
   Drag = rotate, right-drag / shift-drag = pan, wheel / pinch = zoom, click = select,
   double-click = focus callback. Node shape encodes category, size encodes importance. */
(() => {
  const SHAPES = ["circle", "square", "diamond", "triangle", "ring", "cross"];

  function create(canvas, cb) {
    cb = cb || {};
    const ctx = canvas.getContext("2d");
    let W = 0, H = 0, dpr = 1;
    let nodes = [], links = [], byId = new Map(), adj = new Map(), cats = new Map();
    let yaw = 0.7, pitch = 0.3, zoom = 1, panX = 0, panY = 0, fit = 1, fitTarget = 1;
    let auto = true, labels = true, selected = null, hover = null;
    let alpha = 1, dirty = true, dead = false, frame = 0, raf = 0, dragging = false, moved = 0;
    let colors = { fg: "#fff", bg: "#000", mut: "rgba(255,255,255,.5)" };
    const pts = new Map();
    let pinch0 = 0;

    // ---------- sizing ----------
    function resize() {
      const r = canvas.getBoundingClientRect();
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      W = Math.max(50, r.width); H = Math.max(50, r.height);
      canvas.width = Math.round(W * dpr); canvas.height = Math.round(H * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      dirty = true;
    }
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(resize) : null;
    if (ro) ro.observe(canvas); else window.addEventListener("resize", resize);
    resize();

    // ---------- data ----------
    function setData(ns, ls) {
      const n = ns.length, R = 60 + Math.cbrt(n) * 28;
      cats = new Map();
      [...new Set(ns.map((x) => x.category))].sort().forEach((c, i) => cats.set(c, SHAPES[i % SHAPES.length]));
      nodes = ns.map((d, i) => {
        // deterministic spiral-sphere start so layouts are stable between refreshes
        const phi = Math.acos(1 - 2 * ((i + 0.5) / Math.max(n, 1))), th = Math.PI * (1 + Math.sqrt(5)) * i;
        return { d, id: d.id, x: R * Math.sin(phi) * Math.cos(th), y: R * Math.sin(phi) * Math.sin(th), z: R * Math.cos(phi),
          vx: 0, vy: 0, vz: 0, r: 2.6 + d.importance * 1.15 + Math.sqrt(d.degree || 0) * 0.7, shape: cats.get(d.category), sx: 0, sy: 0, sz: 0, sc: 1 };
      });
      byId = new Map(nodes.map((x) => [x.id, x]));
      adj = new Map(nodes.map((x) => [x.id, []]));
      links = [];
      ls.forEach((l) => {
        const a = byId.get(l.source), b = byId.get(l.target);
        if (!a || !b) return;
        links.push({ a, b, rel: l.relation, w: l.weight });
        adj.get(a.id).push({ id: b.id, rel: l.relation, dir: "out" });
        adj.get(b.id).push({ id: a.id, rel: l.relation, dir: "in" });
      });
      if (selected && !byId.has(selected.id)) { selected = null; cb.onSelect && cb.onSelect(null); } else if (selected) selected = byId.get(selected.id);
      alpha = 1; dirty = true;
    }

    // ---------- physics ----------
    function step() {
      const n = nodes.length; if (n < 2 || alpha < 0.012) return;
      const REP = 2600, K = 55, big = n > 600;
      for (let i = 0; i < n; i++) {
        const a = nodes[i];
        const lim = big ? 160 : n;
        for (let t = 0; t < lim; t++) {
          const j = big ? (Math.random() * n) | 0 : t; if (j <= i && !big) continue; if (j === i) continue;
          const b = nodes[j];
          let dx = a.x - b.x, dy = a.y - b.y, dz = a.z - b.z;
          const d2 = dx * dx + dy * dy + dz * dz + 0.5, f = (REP / d2) * alpha * (big ? n / 160 * 0.5 : 1), inv = 1 / Math.sqrt(d2);
          dx *= inv; dy *= inv; dz *= inv;
          a.vx += dx * f; a.vy += dy * f; a.vz += dz * f;
          if (!big) { b.vx -= dx * f; b.vy -= dy * f; b.vz -= dz * f; }
        }
      }
      for (const l of links) {
        const a = l.a, b = l.b; let dx = b.x - a.x, dy = b.y - a.y, dz = b.z - a.z;
        const d = Math.sqrt(dx * dx + dy * dy + dz * dz) + 0.01, f = (d - K) * 0.045 * alpha / d;
        dx *= f; dy *= f; dz *= f; a.vx += dx; a.vy += dy; a.vz += dz; b.vx -= dx; b.vy -= dy; b.vz -= dz;
      }
      let maxR = 1;
      for (const a of nodes) {
        a.vx -= a.x * 0.012 * alpha; a.vy -= a.y * 0.012 * alpha; a.vz -= a.z * 0.012 * alpha;
        a.vx *= 0.8; a.vy *= 0.8; a.vz *= 0.8; a.x += a.vx; a.y += a.vy; a.z += a.vz;
        const r = Math.sqrt(a.x * a.x + a.y * a.y + a.z * a.z); if (r > maxR) maxR = r;
      }
      fitTarget = Math.min(W, H) * 0.34 / (maxR + 14); alpha *= 0.985; dirty = true;
    }

    // ---------- projection / drawing ----------
    function project() {
      const cy = Math.cos(yaw), sy = Math.sin(yaw), cp = Math.cos(pitch), sp = Math.sin(pitch);
      const s0 = zoom * fit;
      for (const p of nodes) {
        const x1 = p.x * cy - p.z * sy, z1 = p.x * sy + p.z * cy;
        const y2 = p.y * cp - z1 * sp, z2 = p.y * sp + z1 * cp;
        const persp = 420 / (420 + z2 * s0);
        p.sc = persp; p.sz = z2; p.sx = W / 2 + panX + x1 * s0 * persp; p.sy = H / 2 + panY + y2 * s0 * persp;
      }
    }
    function shape(p, r, kind, fill) {
      ctx.beginPath();
      const x = p.sx, y = p.sy;
      if (kind === "square") ctx.rect(x - r, y - r, r * 2, r * 2);
      else if (kind === "diamond") { ctx.moveTo(x, y - r * 1.3); ctx.lineTo(x + r * 1.3, y); ctx.lineTo(x, y + r * 1.3); ctx.lineTo(x - r * 1.3, y); ctx.closePath(); }
      else if (kind === "triangle") { ctx.moveTo(x, y - r * 1.25); ctx.lineTo(x + r * 1.15, y + r * 0.95); ctx.lineTo(x - r * 1.15, y + r * 0.95); ctx.closePath(); }
      else if (kind === "cross") { const t = r * 0.45; ctx.rect(x - r, y - t, r * 2, t * 2); ctx.rect(x - t, y - r, t * 2, r * 2); }
      else ctx.arc(x, y, r, 0, 6.2832);
      if (kind === "ring") { ctx.fillStyle = colors.bg; ctx.fill(); ctx.lineWidth = Math.max(1.3, r * 0.35); ctx.strokeStyle = fill; ctx.stroke(); }
      else { ctx.fillStyle = fill; ctx.fill(); }
    }
    function rgba(a) { return colors.fg.startsWith("#fff") || colors.fg === "#ffffff" ? "rgba(255,255,255," + a + ")" : "rgba(0,0,0," + a + ")"; }
    function draw() {
      if (frame++ % 20 === 0) {
        const cs = getComputedStyle(document.body);
        colors.fg = cs.getPropertyValue("--fg").trim() || "#fff"; colors.bg = cs.getPropertyValue("--bg").trim() || "#000";
      }
      fit += (fitTarget - fit) * 0.08;
      ctx.fillStyle = colors.bg; ctx.fillRect(0, 0, W, H);
      project();
      const focus = selected || hover, near = focus ? new Set([focus.id, ...adj.get(focus.id).map((x) => x.id)]) : null;
      ctx.lineCap = "round";
      for (const l of links) {
        const hot = focus && (l.a === focus || l.b === focus), dim = near && !hot;
        const depth = Math.max(0.12, Math.min(1, ((l.a.sc + l.b.sc) / 2 - 0.55) * 1.5));
        ctx.strokeStyle = rgba(hot ? 0.95 : dim ? 0.05 : 0.14 + depth * 0.32);
        ctx.lineWidth = hot ? 1.6 : 0.7;
        ctx.beginPath(); ctx.moveTo(l.a.sx, l.a.sy); ctx.lineTo(l.b.sx, l.b.sy); ctx.stroke();
      }
      const order = nodes.slice().sort((a, b) => b.sz - a.sz), zs = Math.max(0.7, Math.min(1.7, zoom));
      for (const p of order) {
        const r = p.r * p.sc * zs * 0.62, dim = near && !near.has(p.id), a = dim ? 0.18 : Math.max(0.4, Math.min(1, 0.35 + p.sc * 0.55));
        shape(p, r, p.shape, rgba(a));
        if (p === selected) { ctx.strokeStyle = colors.fg; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(p.sx, p.sy, r + 7, 0, 6.2832); ctx.stroke(); ctx.lineWidth = 1; ctx.beginPath(); ctx.arc(p.sx, p.sy, r + 11, 0, 6.2832); ctx.stroke(); }
        else if (p === hover) { ctx.strokeStyle = colors.fg; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.arc(p.sx, p.sy, r + 5, 0, 6.2832); ctx.stroke(); }
      }
      ctx.font = "11.5px -apple-system,Segoe UI,Roboto,sans-serif"; ctx.textBaseline = "middle"; ctx.lineJoin = "round";
      let shown = 0;
      const text = (p, strong) => {
        const t = p.d.label.length > 46 && !strong ? p.d.label.slice(0, 44) + "…" : p.d.label;
        const x = p.sx + p.r * p.sc * zs * 0.62 + 7, y = p.sy;
        ctx.lineWidth = 3.5; ctx.strokeStyle = colors.bg; ctx.strokeText(t, x, y); ctx.fillStyle = colors.fg; ctx.fillText(t, x, y);
      };
      if (labels) for (const p of order.slice().reverse()) { if (shown >= 16) break; if ((nodes.length <= 40 || p.d.importance >= 4 || p.d.degree >= 3) && p.sc > 0.85 && (!near || near.has(p.id))) { text(p, false); shown++; } }
      if (focus) { text(focus, true); for (const nb of adj.get(focus.id).slice(0, 14)) text(byId.get(nb.id), false); }
      dirty = false;
    }
    function loop() {
      if (dead) return;
      raf = requestAnimationFrame(loop);
      if (nodes.length > 400) { step(); } else { step(); step(); }
      if (auto && !dragging) { yaw += 0.0045; dirty = true; }
      if (Math.abs(fitTarget - fit) > 0.002) dirty = true;
      if (dirty) draw();
    }
    raf = requestAnimationFrame(loop);

    // ---------- interaction ----------
    function pick(x, y) {
      let best = null, bd = 1e9;
      for (const p of nodes) { const dx = p.sx - x, dy = p.sy - y, d = dx * dx + dy * dy, r = p.r * p.sc * Math.max(0.7, Math.min(1.7, zoom)) * 0.62 + 7; if (d < r * r && d < bd) { bd = d; best = p; } }
      return best;
    }
    const local = (e) => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
    canvas.style.touchAction = "none"; canvas.style.cursor = "grab";
    canvas.addEventListener("contextmenu", (e) => e.preventDefault());
    canvas.addEventListener("pointerdown", (e) => {
      try { canvas.setPointerCapture(e.pointerId); } catch (_) { /* synthetic / unsupported pointer */ } pts.set(e.pointerId, [e.clientX, e.clientY]); dragging = true; moved = 0; canvas.style.cursor = "grabbing";
      if (pts.size === 2) { const [a, b] = [...pts.values()]; pinch0 = Math.hypot(a[0] - b[0], a[1] - b[1]); }
    });
    canvas.addEventListener("pointermove", (e) => {
      const prev = pts.get(e.pointerId);
      if (!prev) { const [x, y] = local(e); const h = pick(x, y); if (h !== hover) { hover = h; canvas.style.cursor = h ? "pointer" : "grab"; dirty = true; } return; }
      const dx = e.clientX - prev[0], dy = e.clientY - prev[1]; pts.set(e.pointerId, [e.clientX, e.clientY]); moved += Math.abs(dx) + Math.abs(dy);
      if (pts.size === 2) { const [a, b] = [...pts.values()]; const d = Math.hypot(a[0] - b[0], a[1] - b[1]); if (pinch0) zoom = Math.max(0.25, Math.min(6, zoom * d / pinch0)); pinch0 = d; }
      else if (e.shiftKey || (e.buttons & 2)) { panX += dx; panY += dy; }
      else { yaw += dx * 0.006; pitch = Math.max(-1.5, Math.min(1.5, pitch + dy * 0.006)); }
      dirty = true;
    });
    function up(e) {
      const was = pts.has(e.pointerId); pts.delete(e.pointerId); pinch0 = 0;
      if (pts.size === 0) { dragging = false; canvas.style.cursor = hover ? "pointer" : "grab"; }
      if (was && moved < 5 && pts.size === 0) { const [x, y] = local(e); const p = pick(x, y); api.select(p ? p.id : null); }
    }
    canvas.addEventListener("pointerup", up); canvas.addEventListener("pointercancel", up);
    canvas.addEventListener("pointerleave", () => { if (!dragging && hover) { hover = null; dirty = true; } });
    canvas.addEventListener("wheel", (e) => { e.preventDefault(); zoom = Math.max(0.25, Math.min(6, zoom * Math.exp(-e.deltaY * 0.0012))); dirty = true; }, { passive: false });
    canvas.addEventListener("dblclick", (e) => { const [x, y] = local(e); const p = pick(x, y); if (p && cb.onFocus) cb.onFocus(p.d); });

    const api = {
      setData, categories: () => cats,
      select(id) {
        selected = id ? byId.get(id) || null : null; dirty = true;
        if (cb.onSelect) cb.onSelect(selected ? { ...selected.d, neighbors: adj.get(selected.id).map((n) => ({ ...n, label: byId.get(n.id).d.label })) } : null);
      },
      setAutoRotate(v) { auto = !!v; dirty = true; }, isAutoRotate: () => auto,
      setLabels(v) { labels = !!v; dirty = true; }, isLabels: () => labels,
      resetView() { yaw = 0.7; pitch = 0.3; zoom = 1; panX = 0; panY = 0; alpha = Math.max(alpha, 0.4); dirty = true; },
      relayout() { alpha = 1; dirty = true; },
      png() { draw(); return canvas.toDataURL("image/png"); },
      destroy() { dead = true; cancelAnimationFrame(raf); if (ro) ro.disconnect(); },
    };
    return api;
  }
  window.BMGraph3D = { create, SHAPES };
})();
