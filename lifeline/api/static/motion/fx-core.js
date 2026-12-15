/* Shared core for the decorative motion layers (backdrop.js, perforation.js, objects3d.js).
   One requestAnimationFrame loop for every subscriber, one scroll / pointer state, shared IntersectionObservers.
   Nothing here changes layout: subscribers only write transform, opacity, filter or draw into their own canvases.
   Reduced motion (OS setting, html.rm or html[data-motion="off"]): callers do not start at all, so the page keeps its
   static design. Effect ids refer to design/MOTION.md. */

export const MOTION_URL = new URL("./", import.meta.url).href;      // .../static/motion/
export const STATIC_URL = new URL("../", import.meta.url).href;     // .../static/

const rmMQ = matchMedia("(prefers-reduced-motion: reduce)");
const html = document.documentElement;

/* Calm mode: app pages (base.html sets data-motion="calm" on <html> and <body>). Content is visible at once; only subtle
   touches run (no figures, perforation only on the REFUSE evidence card). */
export const calm = () => html.dataset.motion === "calm" || (document.body && document.body.dataset.motion === "calm");

export const reduced = () => rmMQ.matches || html.classList.contains("rm") || html.classList.contains("llm-rm") || html.dataset.motion === "off";

/* Low-power hint (MOTION.md section 8): no three.js and no perforation animation. ?fx=force overrides it. */
export const lowPower = () => {
  if (/[?&]fx=force\b/.test(location.search)) return false;
  const c = navigator.connection;
  return !!((navigator.hardwareConcurrency && navigator.hardwareConcurrency <= 2) ||
    (navigator.deviceMemory && navigator.deviceMemory <= 2) || (c && c.saveData));
};

/* Desktop with a fine pointer: cursor effects, parallax and three.js (mobile keeps the images, MOTION.md P-11). */
const deskMQ = matchMedia("(min-width: 861px) and (pointer: fine)");
export const desktop = () => deskMQ.matches || /[?&]fx=force\b/.test(location.search);

export const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
export const smooth = (a, b, v) => { const k = clamp((v - a) / (b - a)); return k * k * (3 - 2 * k); };
export const easeInOut = (k) => (k < 0.5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2);
export const easeOut = (k) => 1 - Math.pow(1 - k, 5);

export function loadCSS(name) {
  const href = new URL(name, import.meta.url).href;
  if ([...document.styleSheets].some((s) => s.href === href) || document.querySelector(`link[data-mo="${name}"]`)) return;
  const l = document.createElement("link");
  l.rel = "stylesheet"; l.href = href; l.dataset.mo = name;
  document.head.appendChild(l);
}

export function webglOK() {
  try {
    const c = document.createElement("canvas");
    const gl = c.getContext("webgl", { failIfMajorPerformanceCaveat: true });
    if (!gl) return false;
    const ext = gl.getExtension("WEBGL_lose_context");
    if (ext) ext.loseContext();
    return true;
  } catch (e) { return false; }
}

/* ------------------------------------------------------------------ scroll + pointer state */
export const scroll = { y: window.scrollY, v: 0, vn: 0 };   // v: px/s (smoothed), vn: |v| normalised 0..1
export const pointer = { x: -1, y: -1, has: false };

/* ------------------------------------------------------------------ one rAF loop */
const subs = new Set();
let raf = 0, last = 0, idle = 0;

function frame(now) {
  raf = 0;
  const dt = last ? Math.min(0.05, (now - last) / 1000) : 1 / 60;
  last = now;
  const y = window.scrollY;
  const vy = (y - scroll.y) / dt;
  scroll.y = y;
  scroll.v += (vy - scroll.v) * 0.18;
  if (Math.abs(scroll.v) < 0.5) scroll.v = 0;
  scroll.vn = clamp(Math.abs(scroll.v) / 2600);
  const t = now / 1000;
  let busy = false;
  for (const s of subs) {
    if (s.active && !s.active()) continue;
    try { if (s.tick(dt, t) !== false) busy = true; } catch (e) { subs.delete(s); console.warn("motion fx:", e); }
  }
  busy = busy || scroll.v !== 0;
  idle = busy ? 0 : idle + 1;
  if ((busy || idle < 4) && !document.hidden) raf = requestAnimationFrame(frame);
  else last = 0;
}

export function wake() { if (!raf && !document.hidden) raf = requestAnimationFrame(frame); }

/* sub = { tick(dt, t) -> false when it needs no more frames, active() -> bool } */
export function addTick(sub) { subs.add(sub); wake(); return () => subs.delete(sub); }

addEventListener("scroll", wake, { passive: true });
addEventListener("resize", wake, { passive: true });
addEventListener("pointermove", (e) => {
  if (e.pointerType !== "mouse") return;
  pointer.x = e.clientX; pointer.y = e.clientY; pointer.has = true; wake();
}, { passive: true });
document.documentElement.addEventListener("pointerleave", () => { pointer.has = false; wake(); });
document.addEventListener("visibilitychange", wake);

/* ------------------------------------------------------------------ visibility */
const observers = new Map();
export function observe(el, cb, margin = "0px") {
  let io = observers.get(margin);
  if (!io) {
    io = new IntersectionObserver((es) => es.forEach((e) => (e.target.__moCbs?.get(margin) || []).forEach((f) => f(e.isIntersecting, e))),
      { rootMargin: margin });
    observers.set(margin, io);
  }
  if (!el.__moCbs) el.__moCbs = new Map();
  if (!el.__moCbs.has(margin)) el.__moCbs.set(margin, []);
  el.__moCbs.get(margin).push(cb);
  io.observe(el);
}

/* Progress of an element through the viewport: 0 when its top meets the viewport bottom, 1 when its bottom meets the
   viewport top. */
export function viewProgress(el) {
  const r = el.getBoundingClientRect(), vh = window.innerHeight;
  return clamp((vh - r.top) / (vh + r.height));
}

/* Decorative layer: aria-hidden, no pointer events, never focusable. */
export function layer(tag, cls) {
  const el = document.createElement(tag);
  el.className = cls;
  el.setAttribute("aria-hidden", "true");
  if (tag === "canvas") el.setAttribute("role", "presentation");
  return el;
}

/* GPU timing helper used by window.__llBench (prototype method: N draws + a 1-pixel readback, wall-clock). */
export const bench = (window.__llBench = window.__llBench || []);
export function runBench(n = 60) {
  return bench.map((b) => {
    try {
      b.run(); const t0 = performance.now();
      for (let i = 0; i < n; i++) b.run();
      return { name: b.name, ms: +((performance.now() - t0) / n).toFixed(3) };
    } catch (e) { return { name: b.name, error: String(e) }; }
  });
}
window.__llRunBench = runBench;
