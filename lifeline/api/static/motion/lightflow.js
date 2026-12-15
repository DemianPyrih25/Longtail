/* Lightflow: the director of the Pearl light (no WebGL here; the renderer is static/js/light.js).
   It decides HOW the light moves and exposes the public API the pages use:

     window.LifelineLight.setScene(name | params, {duration})   per-section mood, eased (default 1.2 s)
     window.LifelineLight.pulse(verdict, {at, strength})          a brief reaction tinted by the verdict colour
     window.LifelineLight.expand({from, href, duration, hold})    the entry transition: the light blooms over the screen
     window.LifelineLight.arrive()                                plays the reveal after expand (automatic after href)
     window.LifelineLight.setIntensity("full" | "calm" | "off" | 0..1 | null)
     window.LifelineLight.next()                                  hand over to the next random direction now
     window.LifelineLight.state()                                 {level, scene, direction, label, webgl, canvases}
     window.LifelineLight.scenes                                  the named presets (extendable)
   light.js adds mount(canvas, opts) and init() to the same object.

   Random flow: the light travels along a direction drawn at random (right -> left, top -> bottom-right, bottom-left ->
   top-right, the diagonals, straight up or down, or a slow swirl where the direction itself turns). Each direction is
   held for a random 5-10 s and handed to the next over a 2-3 s eased cross-blend; consecutive directions differ by at
   least ~57 deg. The sequence comes from Math.random, so it is new on every visit and never a fixed loop. Every motion
   term starts at zero, so the first frame is the still poster.

   Intensity: "full" (landing: brighter flow, cloth at full speed), "calm" (app pages: slower, subtler), "off" (still).
   Default: body/html [data-motion] ("full" | "calm" | "off"), else "/" is full and every other path is calm.
   prefers-reduced-motion (or html.rm / html.llm-rm / data-motion="off"): still. setScene still moves the static
   poster to the new focus, pulse does nothing, expand navigates at once without the bloom.

   Entry transition: expand() grows a pearl veil (.ll-bloom, static/motion/lightflow.css) from the clicked control
   while every live light canvas blooms (zooms into its crest, lifts its mid-tones, never above the crest's muted
   silver). With href it then navigates; the next page (any page that loads this file) finds a short-lived
   sessionStorage flag and plays arrive(): the veil fades back into the calm light, html gets .ll-arriving for the
   reveal (~0.9 s) and then .ll-arrived, and document receives the "lifeline:arrive" event at the start, so the app
   navigation can slide in. For a seamless first frame, the template can add in <head>:
     <link rel="stylesheet" href="/static/motion/lightflow.css">
     <script>try{if(sessionStorage.getItem("ll-arrive"))document.documentElement.classList.add("ll-arrive-pending")}catch(e){}</script>
   (without it the veil appears when this script runs, a moment after first paint). */
(function () {
  "use strict";
  if (window.LifelineLightFlow) return;

  const ME = document.currentScript && document.currentScript.src;
  const BASE = new URL(".", ME || new URL("/static/motion/lightflow.js", location.href).href).href;   // .../static/motion/
  (function css() {
    if (document.querySelector('link[href*="motion/lightflow.css"]')) return;
    const l = document.createElement("link");
    l.rel = "stylesheet"; l.href = BASE + "lightflow.css";
    (document.head || document.documentElement).appendChild(l);
  })();

  const H = document.documentElement;
  const mq = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : { matches: false };
  const reducedOS = () => mq.matches || H.classList.contains("rm") || H.classList.contains("llm-rm");
  const rnd = (a, b) => a + Math.random() * (b - a);
  const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
  const ease = (x) => x * x * x * (x * (x * 6 - 15) + 10);          // smootherstep
  const angDiff = (a, b) => Math.abs(Math.atan2(Math.sin(a - b), Math.cos(a - b)));
  const now = () => performance.now();

  /* ---------------------------------------------------------------- random direction director
     Directions are the way the light travels on screen, in degrees with y down:
     0 = left -> right, 180 = right -> left, 90 = top -> bottom, -90 = bottom -> top, 45 = top-left -> bottom-right ... */
  const DIRS = [180, 0, 50, -40, 135, -140, 90, -90, 25, 155, -20, -160, 70, -110];
  function label(deg) {
    const names = ["left → right", "top-left → bottom-right", "top → bottom", "top-right → bottom-left",
      "right → left", "bottom-right → top-left", "bottom → top", "bottom-left → top-right"];
    return names[((Math.round((((deg % 360) + 360) % 360) / 45) % 8) + 8) % 8];
  }
  function Flow(o) {
    o = Object.assign({ holdMin: 5, holdMax: 10, blendMin: 2, blendMax: 3, ripple: 0.6, sweepMin: 5.5, sweepMax: 8, swirl: 0.2 }, o || {});
    const st = { a: null, b: null, w: 0, blend: 2.5, count: 0 };
    function layer(prev) {
      let ang;
      for (let i = 0; i < 16; i++) {
        ang = (DIRS[Math.floor(Math.random() * DIRS.length)] + rnd(-10, 10)) * Math.PI / 180;
        if (prev == null || angDiff(ang, prev) > 1.0) break;
      }
      const swirl = st.count > 0 && Math.random() < o.swirl;
      st.count++;
      return { ang, spin: swirl ? rnd(0.2, 0.34) * (Math.random() < 0.5 ? -1 : 1) : 0, phase: rnd(0, 6.283),
        sweep: 0, sweepT: rnd(o.sweepMin, o.sweepMax), hold: rnd(o.holdMin, o.holdMax), age: 0 };
    }
    function adv(L, dt, k) {
      L.ang += L.spin * dt * k;
      L.phase += o.ripple * dt * k;
      L.sweep += dt * k / L.sweepT;
      if (L.sweep >= 1) { L.sweep -= 1; L.sweepT = rnd(o.sweepMin, o.sweepMax); }   // wraps while off screen
      L.age += dt * k;
    }
    st.a = layer(null);
    st.a.sweep = rnd(0, 0.3);
    return {
      state: st,
      next() { if (!st.b) { st.b = layer(st.a.ang); st.w = 0; st.blend = rnd(o.blendMin, o.blendMax); } },
      step(dt, k) {
        k = k == null ? 1 : k;
        adv(st.a, dt, k);
        if (st.b) {
          adv(st.b, dt, k);
          st.w += dt * k / st.blend;
          if (st.w >= 1) { st.a = st.b; st.a.age = 0; st.b = null; st.w = 0; }   // the 5-10 s hold starts after the blend
        } else if (st.a.age >= st.a.hold) this.next();
        return this;
      },
      /* GL uniforms per layer: [dx, dy (GL y up), phase, sweep 0..1] and the eased blend weight */
      uniforms() {
        const v = (L) => [Math.cos(L.ang), -Math.sin(L.ang), L.phase, L.sweep];
        const A = v(st.a);
        return { A, B: st.b ? v(st.b) : A, w: st.b ? ease(Math.min(1, st.w)) : 0 };
      },
      /* the dominant direction now, degrees (y down) */
      heading() {
        const L = st.b && st.w > 0.5 ? st.b : st.a;
        return ((L.ang * 180 / Math.PI) % 360 + 360) % 360;
      },
      swirling() { const L = st.b && st.w > 0.5 ? st.b : st.a; return L.spin !== 0; },
    };
  }

  /* ---------------------------------------------------------------- intensity */
  const LEVELS = { full: 1, landing: 1, wow: 1, calm: 0.55, app: 0.55, off: 0, none: 0, still: 0 };
  let override = null;
  function autoLevel() {
    const b = document.body;
    const m = (b && b.dataset.motion) || H.dataset.motion || "";
    if (m in LEVELS) return LEVELS[m];
    const p = location.pathname;
    return p === "/" || /\/index\.html?$/.test(p) ? 1 : 0.55;
  }
  function level() {
    if (reducedOS() || H.dataset.motion === "off" || (document.body && document.body.dataset.motion === "off")) return 0;
    return override == null ? autoLevel() : override;
  }

  /* ---------------------------------------------------------------- scenes
     focus: where the light's crest sits, as fractions of the canvas (x from the left, y from the top); null keeps the
     page's own placement. scale: size of the light relative to that placement. intensity: brightness and flow strength
     (0.3..1.2). hue: weights of the thin-film bands [rose, sage, teal, lavender]. film: amount of those bands. */
  const BASE_SCENE = { intensity: 1, focus: null, scale: 1, hue: [1, 1, 1, 1], film: 1 };
  const SCENES = {
    hero:    { focus: { x: 0.76, y: 0.40 } },
    default: {},
    // landing story: each scene puts the crest somewhere else, with its own colour weight (never a new colour)
    payout:  { focus: { x: 0.60, y: 0.74 }, intensity: 1.0, scale: 1.1, hue: [1.45, 0.9, 0.75, 0.7], film: 1.3 },   // sinks with the price, warm
    refuse:  { focus: { x: 0.78, y: 0.56 }, intensity: 0.8, scale: 0.72, hue: [0.6, 0.7, 1.0, 1.7], film: 1.35 },  // cool, narrow
    verify:  { focus: { x: 0.50, y: 0.30 }, intensity: 0.32, scale: 0.85, film: 0.6 },
    quote:   { focus: { x: 0.30, y: 0.62 }, intensity: 0.9, hue: [0.7, 1.35, 1.2, 0.8], film: 1.15 },
    verdict: { focus: { x: 0.70, y: 0.50 }, intensity: 0.85, hue: [0.8, 0.9, 1, 1.3], film: 1.15 },
    book:    { focus: { x: 0.24, y: 0.30 }, intensity: 0.8, hue: [0.8, 1, 1.35, 0.9] },
    proof:   { focus: { x: 0.50, y: 0.18 }, intensity: 0.78, scale: 1.2, hue: [0.7, 1, 1.1, 1.3], film: 0.9 },
    vault:   { focus: { x: 0.78, y: 0.70 }, intensity: 0.9, hue: [1.3, 0.9, 0.8, 0.9] },
    bond:    { focus: { x: 0.72, y: 0.46 }, intensity: 0.85, hue: [1.2, 1.1, 0.8, 0.8] },
    gallery: { focus: { x: 0.78, y: 0.52 }, intensity: 0.8, hue: [0.9, 0.8, 0.9, 1.3] },
    end:     { focus: { x: 0.50, y: 0.50 }, intensity: 1.15, scale: 1.6, film: 1.2 },
    cta:     { focus: { x: 0.50, y: 0.50 }, intensity: 1.15, scale: 1.6, film: 1.2 },   // centre, full bleed: hands off to expand()
    calm:    { intensity: 0.6, film: 0.7 },
    dim:     { intensity: 0.4, film: 0.5 },
  };
  /* narrow screens: the copy fills the width, so the crest moves above it (top of the screen), larger and a bit brighter */
  function narrow() { return !!(window.matchMedia && matchMedia("(max-width: 640px)").matches); }
  function resolveScene(s) {
    const p = typeof s === "string" ? (SCENES[s] || {}) : (s || {});
    const out = Object.assign({}, BASE_SCENE, p);
    out.hue = Array.isArray(p.hue) ? p.hue.slice(0, 4) : (p.hue && typeof p.hue === "object"
      ? [p.hue.rose, p.hue.sage, p.hue.teal, p.hue.lavender].map((x) => (x == null ? 1 : +x)) : BASE_SCENE.hue.slice());
    out.intensity = clamp(+out.intensity, 0.2, 1.3);
    out.scale = clamp(+out.scale, 0.5, 2);
    out.film = clamp(+out.film, 0, 2);
    out.focus = out.focus && isFinite(out.focus.x) && isFinite(out.focus.y) ? { x: +out.focus.x, y: +out.focus.y } : null;
    if (out.focus && out.focus.x > 0.82) out.focus.x = 0.82;            // keep the ribbon's bright edge off the screen edge
    if (narrow() && (out.focus || typeof s === "string")) {
      const fx = out.focus ? out.focus.x : 0.7;
      out.focus = { x: clamp(0.42 + 0.36 * fx, 0.45, 0.78), y: 0.13 };
      out.scale = clamp(out.scale * 1.4, 0.5, 2);
      out.intensity = clamp(out.intensity + 0.15, 0.2, 1.3);
    }
    return out;
  }
  const scene = { from: resolveScene({}), to: resolveScene({}), t0: 0, dur: 1, name: "default" };
  function sceneAt(t) {
    const e = ease(clamp((t - scene.t0) / scene.dur, 0, 1));
    const a = scene.from, b = scene.to, L = (x, y) => x + (y - x) * e;
    return { e, from: a, to: b, intensity: L(a.intensity, b.intensity), scale: L(a.scale, b.scale), film: L(a.film, b.film),
      hue: a.hue.map((h, i) => L(h, b.hue[i])) };
  }

  /* ---------------------------------------------------------------- verdict colours (static/css/tokens.css) */
  const VERDICT = { payout: ["--v-payout-core", "#8A7660"], no_event: ["--v-noevent-core", "#6B7E74"],
    refuse: ["--v-refuse-core", "#66708A"], delay: ["--v-delay-core", "#7A6E52"], error: ["--v-error", "#D4A39A"] };
  function verdictColor(v) {
    const k = String(v || "").toLowerCase().replace(/[\s-]+/g, "_").replace(/^noevent$/, "no_event").replace(/\(.*$/, "");
    const key = VERDICT[k] ? k : k.startsWith("refuse") ? "refuse" : k.startsWith("payout") ? "payout" : "no_event";
    const [prop, fb] = VERDICT[key];
    let hex = (getComputedStyle(H).getPropertyValue(prop) || "").trim() || fb;
    if (!/^#[0-9a-f]{6}$/i.test(hex)) hex = fb;
    return [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  }

  /* ---------------------------------------------------------------- shared clock and listeners */
  // the landing flows faster: shorter holds, quicker hand-overs and sweeps (app pages keep the calm defaults)
  const LANDING = location.pathname === "/" || /\/index\.html?$/.test(location.pathname);
  const flow = Flow(LANDING ? { holdMin: 2.2, holdMax: 4.5, blendMin: 1.3, blendMax: 2.0, ripple: 1.0, sweepMin: 3.0, sweepMax: 4.5, swirl: 0.3 } : null);
  const renderers = new Set();       // light.js instances: { wake(), canvas, crestClient() -> {x, y} | null, webgl }
  let pulseS = null;                  // { t0, dur, col, at: {x, y} client px | null, strength }
  let bloom = { t0: -1e9, dur: 1000, dir: 0 };   // dir +1 blooming in, -1 receding, 0 idle
  let lastT = 0;
  let frameT = -1, frameV = null;

  function wakeAll() { renderers.forEach((r) => r.wake && r.wake()); }

  /* one evaluation per animation frame, shared by every canvas */
  function frame(t) {
    if (t === frameT && frameV) return frameV;
    const dt = lastT ? clamp((t - lastT) / 1000, 0, 0.25) : 0;
    lastT = t;
    const lv = level();
    flow.step(dt, 0.5 + 0.5 * lv);
    let pe = 0;
    if (pulseS) {
      const k = Math.max(0, (t - pulseS.t0) / pulseS.dur);   // a rAF time can be a little older than t0
      if (k >= 1) pulseS = null;
      else pe = (k < 0.16 ? ease(k / 0.16) : 1 - ease((k - 0.16) / 0.84)) * pulseS.strength;   // quick rise, long fall
    }
    const bk = clamp((t - bloom.t0) / bloom.dur, 0, 1);
    const bv = bloom.dir > 0 ? ease(bk) : bloom.dir < 0 ? 1 - ease(bk) : 0;
    if (bloom.dir < 0 && bk >= 1) bloom.dir = 0;
    frameT = t;
    frameV = { t, dt, level: lv, flow: flow.uniforms(), scene: sceneAt(t),
      pulse: pulseS ? { env: pe, r: 0.08 + 0.9 * clamp((t - pulseS.t0) / pulseS.dur, 0, 1), col: pulseS.col, at: pulseS.at } : null,
      bloom: bv, busy: !!pulseS || bloom.dir !== 0 || t - scene.t0 < scene.dur * 1000 };
    return frameV;
  }

  /* ---------------------------------------------------------------- public API */
  function setScene(s, opts) {
    const t = now();
    const cur = sceneAt(t);
    const resolved = resolveScene(s);
    // the focus does not interpolate inside the director: renderers ease between the two resolved placements
    scene.from = { intensity: cur.intensity, scale: cur.scale, film: cur.film, hue: cur.hue,
      focus: cur.e >= 1 ? scene.to.focus : (cur.e < 0.5 ? scene.from.focus : scene.to.focus) };
    scene.to = resolved;
    scene.t0 = t;
    scene.dur = Math.max(0.001, ((opts && opts.duration) != null ? +opts.duration : 1200)) / 1000;
    scene.name = typeof s === "string" ? s : "custom";
    if (level() === 0) scene.t0 = t - scene.dur * 1000;   // still: jump
    renderers.forEach((r) => r.sceneChanged && r.sceneChanged());
    wakeAll();
    return api;
  }

  function pulse(verdict, opts) {
    opts = opts || {};
    if (level() === 0) return api;
    let at = null;
    const src = opts.at;
    if (src && src.getBoundingClientRect) { const r = src.getBoundingClientRect(); at = { x: r.left + r.width / 2, y: r.top + r.height / 2 }; }
    else if (src && isFinite(src.clientX)) at = { x: src.clientX, y: src.clientY };
    else if (src && isFinite(src.x)) at = { x: +src.x, y: +src.y };
    pulseS = { t0: now(), dur: clamp(+opts.duration || 1700, 600, 4000), col: verdictColor(verdict), at,
      strength: clamp(opts.strength == null ? 1 : +opts.strength, 0, 1.5) };
    wakeAll();
    return api;
  }

  function setIntensity(m) {
    if (m == null || m === "auto") override = null;
    else if (typeof m === "number") override = clamp(m, 0, 1);
    else if (String(m) in LEVELS) override = LEVELS[String(m)];
    renderers.forEach((r) => r.levelChanged && r.levelChanged());
    wakeAll();
    return api;
  }

  /* ---- entry transition */
  let veil = null;
  function makeVeil(x, y) {
    if (veil) veil.remove();
    veil = document.createElement("div");
    veil.className = "ll-bloom";
    veil.setAttribute("aria-hidden", "true");
    veil.innerHTML = '<i class="ll-bloom-i"></i>';
    veil.style.setProperty("--bx", x.toFixed(0) + "px");
    veil.style.setProperty("--by", y.toFixed(0) + "px");
    (document.body || H).appendChild(veil);
    return veil;
  }
  function origin(from) {
    if (from && from.getBoundingClientRect) { const r = from.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; }
    if (from && isFinite(from.clientX)) return { x: from.clientX, y: from.clientY };
    if (from && isFinite(from.x)) return { x: +from.x, y: +from.y };
    for (const r of renderers) { const c = r.crestClient && r.crestClient(); if (c) return c; }
    return { x: innerWidth * 0.7, y: innerHeight * 0.4 };
  }
  function go(href) {
    try { sessionStorage.setItem("ll-arrive", String(Date.now())); } catch (e) { /* private mode: no reveal */ }
    location.assign(href);
  }

  function expand(opts) {
    opts = opts || {};
    const href = opts.href || null;
    const dur = clamp(+opts.duration || 1050, 300, 3000);
    if (level() === 0 || !document.body) {
      if (href) location.assign(href);   // reduced motion: straight there, nothing animates
      return Promise.resolve();
    }
    const o = origin(opts.from);
    const v = makeVeil(o.x, o.y);
    bloom = { t0: now(), dur, dir: 1 };
    wakeAll();
    H.classList.add("ll-expanding");
    const R = Math.hypot(Math.max(o.x, innerWidth - o.x), Math.max(o.y, innerHeight - o.y)) + 40;
    const at = " at " + o.x.toFixed(0) + "px " + o.y.toFixed(0) + "px)";
    const done = [];
    if (v.animate) {
      done.push(v.animate([{ clipPath: "circle(0px" + at, opacity: 0.6 }, { clipPath: "circle(" + (R * 0.35).toFixed(0) + "px" + at, opacity: 1, offset: 0.35 },
        { clipPath: "circle(" + R.toFixed(0) + "px" + at, opacity: 1 }], { duration: dur, easing: "cubic-bezier(.6,0,.25,1)", fill: "forwards" }).finished);
      done.push(v.firstChild.animate([{ transform: "scale(.8) rotate(-6deg)" }, { transform: "scale(1) rotate(0deg)" }],
        { duration: dur * 1.1, easing: "cubic-bezier(.3,0,.2,1)", fill: "forwards" }).finished);
    } else {
      v.style.clipPath = "circle(" + R.toFixed(0) + "px" + at;
    }
    return Promise.all(done).catch(() => {}).then(() => {
      H.classList.remove("ll-expanding");
      if (href) { go(href); return; }
      if (!opts.hold) return arrive();
    });
  }

  function arrive() {
    let v = veil;
    H.classList.remove("ll-arrive-pending");
    if (level() === 0) { if (v) v.remove(); veil = null; return Promise.resolve(); }
    if (!v) {
      const c = origin(null);
      v = makeVeil(c.x, c.y);
    }
    bloom = { t0: now(), dur: 1100, dir: -1 };
    wakeAll();
    H.classList.add("ll-arriving");
    try { document.dispatchEvent(new CustomEvent("lifeline:arrive")); } catch (e) { /* old browsers */ }
    const fin = v.animate
      ? v.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 900, easing: "cubic-bezier(.4,0,.2,1)", fill: "forwards" }).finished
      : Promise.resolve();
    if (v.animate) v.firstChild.animate([{ transform: "scale(1)" }, { transform: "scale(1.25) rotate(6deg)" }],
      { duration: 900, easing: "cubic-bezier(.3,0,.2,1)", fill: "forwards" });
    return fin.catch(() => {}).then(() => {
      v.remove();
      if (veil === v) veil = null;
      H.classList.remove("ll-arriving");
      H.classList.add("ll-arrived");
    });
  }

  function state() {
    const deg = flow.heading();
    return { level: level(), intensity: override == null ? "auto" : override, scene: scene.name, direction: Math.round(deg),
      label: flow.swirling() ? "swirl" : label(deg), blending: !!flow.state.b,
      webgl: [...renderers].some((r) => r.webgl), canvases: renderers.size };
  }

  const api = window.LifelineLight && typeof window.LifelineLight === "object" ? window.LifelineLight : {};
  const queued = Array.isArray(api._q) ? api._q : [];
  delete api._q;
  Object.assign(api, { setScene, pulse, expand, arrive, setIntensity, next: () => { flow.next(); wakeAll(); return api; },
    state, level, scenes: SCENES, Flow });
  window.LifelineLight = api;
  window.LifelineLightFlow = { frame, register: (r) => { renderers.add(r); return () => renderers.delete(r); }, level, label,
    resolveScene, verdictColor };

  /* calls made before this file loaded (light.js queues them) */
  queued.forEach(([m, args, res]) => {
    try { const r = api[m].apply(api, args); if (res) res(r); } catch (e) { console.warn("LifelineLight." + m, e); if (res) res(); }
  });

  /* ---------------------------------------------------------------- arrival after an expand() with href */
  function checkArrive() {
    let t = 0;
    try { t = +sessionStorage.getItem("ll-arrive") || 0; sessionStorage.removeItem("ll-arrive"); } catch (e) { t = 0; }
    if ((t && Date.now() - t < 15000) || H.classList.contains("ll-arrive-pending")) {
      if (level() === 0) { H.classList.remove("ll-arrive-pending"); return; }
      const c = origin(null);
      makeVeil(c.x, c.y);
      bloom = { t0: now() - 5000, dur: 1, dir: 1 };   // canvases start fully bloomed, then recede with the veil
      requestAnimationFrame(() => requestAnimationFrame(() => arrive()));
    }
  }
  if (document.body) checkArrive(); else document.addEventListener("DOMContentLoaded", checkArrive, { once: true });

  /* back/forward cache: a page left mid-bloom must not come back covered */
  addEventListener("pageshow", (e) => {
    if (!e.persisted) return;
    if (veil) { veil.remove(); veil = null; }
    bloom = { t0: -1e9, dur: 1000, dir: 0 };
    H.classList.remove("ll-expanding", "ll-arriving", "ll-arrive-pending");
    wakeAll();
  });

  const onEnv = () => renderers.forEach((r) => r.levelChanged && r.levelChanged());
  if (mq.addEventListener) mq.addEventListener("change", onEnv); else if (mq.addListener) mq.addListener(onEnv);
  if (window.MutationObserver) {
    const mo = new MutationObserver(onEnv);
    mo.observe(H, { attributes: true, attributeFilter: ["class", "data-motion"] });
    const watchBody = () => mo.observe(document.body, { attributes: true, attributeFilter: ["data-motion"] });
    if (document.body) watchBody(); else document.addEventListener("DOMContentLoaded", watchBody, { once: true });
  }
})();
