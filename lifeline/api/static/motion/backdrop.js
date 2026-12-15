/* Animated backgrounds on the existing pages (design/MOTION.md M3 scroll/cursor coupling, M11 figure drift).
   - Hero light (canvas.light from static/js/light.js, every .hero-light): parallax at 0.28x scroll, a cursor lean of a
     few px, a brightness/saturation lift with scroll speed, and a fade to 0.35 as the hero leaves (M3). light.js has
     no public hook for its uniforms, so this works only through a CSS transform / opacity / filter on its canvas.
   - Hero sheen: a breathing crest glow and a slow pearl shimmer pass, added as one aria-hidden layer between the light
     and the reading scrim (so the text column keeps its scrim and its contrast).
   - Figures (fig-rope, fig-ribbon, fig-halo): slow float (M11) and scroll parallax; a pearl shimmer that runs only over
     the bright parts of the figure (the image itself is the luminance mask). objects3d.js replaces the visual with
     live 3D where it can, and then hides the image (the shimmer goes with it).
   - /proof pulse line: a soft light travels along the existing heartbeat path.
   At rest (top of the page, no pointer) every transform is identity: the static design is unchanged.
   Reduced motion: nothing starts. */
import { reduced, calm, desktop, clamp, smooth, addTick, observe, scroll, loadCSS, layer, wake } from "./fx-core.js";

export function init() {
  loadCSS("backdrop.css");
  if (reduced()) return;
  document.documentElement.classList.add("mo-bd");
  document.querySelectorAll(".hero-light").forEach(heroLight);
  if (!calm()) figures();       // the object figures are retired on app pages (and hidden by lifeline.css)
  pulseLine();
  // the perforation layer rides on this module, so boot.js needs no extra entry for it
  import("./perforation.js").then((m) => m.init()).catch((e) => console.warn("motion: perforation.js not loaded", e));
}

/* ------------------------------------------------------------------ M3: the existing WebGL light */
function heroLight(hero) {
  const cv = hero.querySelector(":scope > canvas.light");
  if (!cv) return;
  const sheen = layer("div", "mo-hero-sheen");
  cv.after(sheen);

  const st = { vis: false, lean: 0, leanT: 0, lx: 0, ly: 0, tx: 0, ty: 0, boost: 0, resizing: 0, idle: false };
  observe(hero, (v) => { st.vis = v; sheen.classList.toggle("run", v); if (v) wake(); }, "40px");
  hero.addEventListener("pointermove", (e) => {
    if (e.pointerType !== "mouse") return;
    const r = hero.getBoundingClientRect();
    st.tx = clamp(((e.clientX - r.left) / r.width - 0.5) * 2, -1, 1);
    st.ty = clamp(((e.clientY - r.top) / r.height - 0.5) * 2, -1, 1);
    st.leanT = 1; wake();
  });
  hero.addEventListener("pointerleave", () => { st.leanT = 0; st.tx = 0; st.ty = 0; wake(); });
  // light.js measures its canvas with getBoundingClientRect on resize: hand it an untransformed canvas for that frame.
  addEventListener("resize", () => { cv.style.transform = ""; cv.style.filter = ""; st.resizing = 2; }, { passive: true });

  addTick({
    active: () => st.vis,
    tick() {
      if (st.resizing > 0) { st.resizing--; return true; }
      if (!desktop()) { if (cv.style.transform) cv.style.transform = ""; return false; }
      const r = hero.getBoundingClientRect();
      const H = Math.max(1, r.height);
      const p = clamp(-r.top / H);                          // 0 while the hero top is on screen
      st.lean += (st.leanT - st.lean) * 0.05;
      st.lx += (st.tx - st.lx) * 0.05; st.ly += (st.ty - st.ly) * 0.05;
      st.boost += (scroll.vn - st.boost) * 0.08;
      const par = p * H * 0.28;
      const x = st.lx * 10 * st.lean, y = par + st.ly * 6 * st.lean;
      // the strip the parallax opens at the hero's top edge is always above the viewport (par < -r.top), so only the
      // cursor lean needs a small scale margin
      const s = 1 + 0.024 * st.lean;
      const still = Math.abs(x) < 0.05 && Math.abs(y) < 0.05 && s < 1.0004;
      cv.style.transform = still ? "" : `translate3d(${x.toFixed(2)}px, ${y.toFixed(2)}px, 0) scale(${s.toFixed(4)})`;
      cv.style.opacity = p > 0.3 ? (1 - 0.65 * smooth(0.3, 1, p)).toFixed(3) : "";
      sheen.style.opacity = p > 0.3 ? (1 - smooth(0.3, 0.9, p)).toFixed(3) : "";
      const b = st.boost;
      cv.style.filter = b > 0.01 ? `brightness(${(1 + 0.07 * b).toFixed(3)}) saturate(${(1 + 0.3 * b).toFixed(3)})` : "";
      return !(still && b <= 0.01 && Math.abs(st.leanT - st.lean) < 0.002 && scroll.v === 0);
    },
  });
}

/* ------------------------------------------------------------------ M11: figure float, parallax, shimmer */
const FIGS = [
  // no scroll parallax on the rope: its band clips (overflow: hidden, exactly the image height), so any vertical
  // offset would cut the rope with a hard edge
  { sel: ".fig-band.rope > img.fig", kind: "rope", par: 0 },
  { sel: ".has-ribbon > img.fig-ribbon", kind: "ribbon", par: 0.07 },
  { sel: ".shield-ring.has-halo > img.fig-halo", kind: "halo", par: 0 },
];

function figures() {
  FIGS.forEach((f) => document.querySelectorAll(f.sel).forEach((img) => figure(img, f)));
}

function figure(img, f) {
  img.classList.add("mo-fig", "mo-fig-" + f.kind);
  const host = img.parentElement;
  if (getComputedStyle(host).position === "static") host.classList.add("mo-pos");
  // shimmer: luminance mask = the figure itself, so the light only passes over the satin / rope, never the dark ground
  let sh = null;
  if (f.kind !== "halo") {
    sh = layer("div", "mo-fig-shimmer mo-fig-shimmer-" + f.kind);
    const src = img.currentSrc || img.src;
    sh.style.setProperty("--mo-src", `url("${src}")`);
    img.after(sh);
    const place = () => {
      if (!img.offsetWidth) return;
      sh.style.left = img.offsetLeft + "px"; sh.style.top = img.offsetTop + "px";
      sh.style.width = img.offsetWidth + "px"; sh.style.height = img.offsetHeight + "px";
    };
    place();
    img.addEventListener("load", place);
    new ResizeObserver(place).observe(host);
  }
  if (f.kind === "halo") return;                     // the halo breathes on its own (CSS) and has no parallax
  let vis = false;
  observe(host, (v) => { vis = v; img.classList.toggle("mo-run", v); if (sh) sh.classList.toggle("mo-run", v); if (v) wake(); }, "60px");
  if (!f.par) return;
  addTick({
    active: () => vis,
    tick() {
      if (!desktop()) { img.style.translate = ""; return false; }
      const r = host.getBoundingClientRect();
      const d = (r.top + r.height / 2 - innerHeight / 2);
      const y = clamp(-d * f.par, -40, 40);
      const v = `0 ${y.toFixed(2)}px`;
      img.style.translate = v;
      if (sh) sh.style.translate = v;
      const c3 = host.querySelector(":scope > .mo3d");
      if (c3) c3.style.translate = v;
      return scroll.v !== 0;
    },
  });
}

/* ------------------------------------------------------------------ /proof: light travelling along the pulse line */
function pulseLine() {
  document.querySelectorAll("svg.pulse").forEach((svg) => {
    const path = svg.querySelector("path");
    if (!path || !path.getTotalLength) return;
    const len = path.getTotalLength();
    const NS = "http://www.w3.org/2000/svg";
    const g = document.createElementNS(NS, "g");
    g.setAttribute("class", "mo-pulse-run");
    g.setAttribute("aria-hidden", "true");
    const defs = document.createElementNS(NS, "defs");
    defs.innerHTML = `<filter id="mo-pulse-blur" x="-20%" y="-20%" width="140%" height="140%"><feGaussianBlur stdDeviation="3"/></filter>`;
    svg.appendChild(defs);
    [["mo-pulse-glow", 7, "url(#mo-pulse-blur)"], ["mo-pulse-core", 2.2, ""]].forEach(([cls, w, filt]) => {
      const p = path.cloneNode(false);
      p.removeAttribute("stroke");
      p.removeAttribute("style");          // scroll.js may be drawing the line in (inline dash styles): the clone keeps its own dash
      p.setAttribute("class", cls);
      p.setAttribute("stroke-width", w);
      if (filt) p.setAttribute("filter", filt);
      p.setAttribute("stroke-dasharray", `70 ${Math.ceil(len + 140)}`);
      p.style.setProperty("--mo-len", Math.ceil(len + 70));
      g.appendChild(p);
    });
    svg.appendChild(g);
    observe(svg, (v) => g.classList.toggle("mo-run", v));
  });
}
