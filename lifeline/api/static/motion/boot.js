/* Lifeline motion layer, single entry point (design/MOTION.md).
   Wiring: ONE line in base.html, right after the lifeline.css <link> in <head>:
     <script src="/static/motion/boot.js"></script>
   It also works at the end of <body> or injected at runtime (then the first screen is not pre-hidden).

   What it does:
   1. marks <html> with .llm (motion on) or .llm-rm (prefers-reduced-motion: nothing moves, static final state);
   2. when it runs in <head>, pre-hides only the first-screen intro targets (inline critical CSS, html.llm-pre) so the
      M2 intro has no flash; a watchdog shows everything after 3 s if the motion layer never boots. Content is never
      hidden without this script, and real values are in the HTML from first paint;
   3. loads motion.css, the self-hosted vendor libraries (GSAP 3.15.1 + ScrollTrigger + SplitText, Lenis 1.3.30), then
      motion/scroll.js (scroll and UI motion), then the decorative-layer modules motion/backdrop.js and
      motion/objects3d.js. Each module gets the shared context `window.LLMotion` (also passed to an exported
      init(ctx) or default(ctx) function) and the `llm:ready` event on document.
   No CDN, no network calls besides our own static files. */
(function () {
  "use strict";
  if (window.__llmBoot) return;
  window.__llmBoot = true;

  const d = document.documentElement;
  const me = document.currentScript && document.currentScript.src;
  const BASE = new URL(".", me || new URL("/static/motion/boot.js", location.href).href).href;   // .../static/motion/
  const VENDOR = new URL("../vendor/", BASE).href;
  const mq = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : { matches: false };
  const RM = !!mq.matches;
  const inHead = document.readyState === "loading" && !document.body;
  const nav = navigator || {};
  const lowPower = (nav.hardwareConcurrency && nav.hardwareConcurrency <= 4) || (nav.deviceMemory && nav.deviceMemory <= 4)
    || !!(nav.connection && nav.connection.saveData);

  d.classList.add(RM ? "llm-rm" : "llm");
  /* Calm mode (app pages: <html data-motion="calm"> from base.html): content is visible at once and only subtle
     touches run, so nothing is pre-hidden and there is no smooth-scroll hijack. */
  const CALM = d.getAttribute("data-motion") === "calm";

  /* M2: first-screen intro targets start hidden only when we run before the body is parsed. Opacity only: no layout. */
  if (!RM && !CALM && inHead) {
    d.classList.add("llm-pre");
    const st = document.createElement("style");
    st.id = "llm-pre";
    st.textContent = [
      ".appbar-in > *", ".hero-light .hero-copy > *", ".page-head > *", ".proof-hero > :not(svg)", ".pol-hero > div > *",
      ".pol-hero > aside", ".protect-main > *", ".counters > *",
    ].map((s) => "html.llm-pre " + s).join(",") + "{opacity:0}";
    document.head.appendChild(st);
    setTimeout(() => { if (!window.__llmReady) d.classList.remove("llm-pre"); }, 3000);
  }

  function css(href) {
    if (document.querySelector('link[href="' + href + '"]')) return;
    const l = document.createElement("link");
    l.rel = "stylesheet"; l.href = href;
    (document.head || d).appendChild(l);
  }
  function js(src) {
    return new Promise((ok, fail) => {
      const s = document.createElement("script");
      s.src = src; s.async = false;
      s.onload = ok; s.onerror = () => fail(new Error("motion: could not load " + src));
      (document.head || d).appendChild(s);
    });
  }

  css(BASE + "motion.css");

  const ctx = (window.LLMotion = window.LLMotion || {});
  Object.assign(ctx, { RM, calm: CALM, lowPower, base: BASE, vendor: VENDOR, mq,
    fine: !!(window.matchMedia && matchMedia("(pointer: fine)").matches),
    pointer: { x: 0, y: 0, cx: innerWidth / 2, cy: innerHeight / 2 } });
  addEventListener("pointermove", (e) => {
    const p = ctx.pointer;
    p.cx = e.clientX; p.cy = e.clientY; p.x = (e.clientX / innerWidth) * 2 - 1; p.y = (e.clientY / innerHeight) * 2 - 1;
  }, { passive: true });

  function show() { d.classList.remove("llm-pre"); }

  const libs = (window.gsap ? Promise.resolve() : js(VENDOR + "gsap/gsap.min.js"))
    .then(() => Promise.all([
      window.ScrollTrigger ? 0 : js(VENDOR + "gsap/ScrollTrigger.min.js"),
      window.SplitText ? 0 : js(VENDOR + "gsap/SplitText.min.js"),
      RM || CALM || window.Lenis ? 0 : js(VENDOR + "lenis/lenis.min.js"),
    ]));
  if (!RM && !CALM) css(VENDOR + "lenis/lenis.css");

  const domReady = new Promise((r) => (document.readyState === "loading" ? document.addEventListener("DOMContentLoaded", r, { once: true }) : r()));
  const fontsReady = document.fonts ? Promise.race([document.fonts.ready, new Promise((r) => setTimeout(r, 700))]) : Promise.resolve();

  function initModule(m) {
    const f = m && (typeof m.init === "function" ? m.init : typeof m.default === "function" ? m.default : null);
    if (f) return f(ctx);
  }

  Promise.all([libs, domReady, fontsReady])
    .then(() => {
      Object.assign(ctx, { gsap: window.gsap, ScrollTrigger: window.ScrollTrigger, SplitText: window.SplitText, Lenis: window.Lenis });
      return import(BASE + "scroll.js").then(initModule);
    })
    .catch((e) => { console.warn(e && e.message ? e.message : e); })
    .then(() => {
      window.__llmReady = true;
      show();
      try { document.dispatchEvent(new CustomEvent("llm:ready", { detail: ctx })); } catch (e) { /* old browser */ }
      // decorative layers (the other half of the motion layer); each is optional and fails quietly
      ["backdrop.js", "objects3d.js"].forEach((f) => {
        import(BASE + f).then(initModule).catch((e) => console.warn("motion: " + f + " not loaded (" + (e && e.message ? e.message : e) + ")"));
      });
    });
})();
