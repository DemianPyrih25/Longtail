/* Lifeline motion layer: scroll and UI motion on the EXISTING markup (design/MOTION.md ids in comments).
   Attaches by selectors; never changes the static design. Rules:
   - only transform / opacity / filter / clip-path and transparent-at-rest background layers are animated;
   - DOM is only split temporarily (SplitText is reverted when a reveal ends) or overlaid with aria-hidden layers
     (digit roll) that are removed when they finish;
   - real values are in the HTML from first paint: the roll is a visual layer, live values never roll from zero;
   - "Data by CoinGecko API" (.cg) is never hidden; the REPLAY chip appears together with its subject;
   - prefers-reduced-motion: init() returns at once, the page stays exactly as served;
   - calm mode (app pages, <body data-motion="calm">): content is visible at once and is never hidden, delayed or
     re-typed. Only subtle touches run: card spotlight on hover, the verdict sweep (no hiding), live values that change,
     the response to a quote the visitor asked for, the countdown pulse, section seams, button sheen. */

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

export function init(ctx) {
  const { gsap, ScrollTrigger, SplitText, Lenis } = ctx;
  if (ctx.RM || !gsap || !ScrollTrigger) return;
  gsap.registerPlugin(ScrollTrigger);
  if (SplitText) gsap.registerPlugin(SplitText);
  gsap.config({ nullTargetWarn: false });

  const E = { quint: "power4.out", inout: "power2.inOut", expo: "expo.out", snap: "power3.out" };
  const T0 = performance.now();
  const intro = () => performance.now() - T0 < 400;              // reveals fired by the first refresh = M2 intro
  const vh = () => window.innerHeight;
  const desktop = () => window.matchMedia("(min-width: 981px)").matches;
  const root = getComputedStyle(document.documentElement);
  const C = { muted: (root.getPropertyValue("--sl-text-3") || "#8C8A85").trim() };
  const handled = new WeakSet();          // elements owned by one reveal (avoid double animation)
  const inside = (el, set) => { for (let p = el.parentElement; p; p = p.parentElement) if (set.has(p)) return true; return false; };
  const area = (el) => { const r = el.getBoundingClientRect(); return r.width * r.height; };
  const once = (el, fn, start = "top 88%") => ScrollTrigger.create({ trigger: el, start, once: true, onEnter: () => fn(el) });
  ctx.ease = E;
  const calm = (ctx.calm = ctx.calm || document.body.dataset.motion === "calm" || document.documentElement.dataset.motion === "calm");

  /* ------------------------------------------------------------------ M1 smooth scroll */
  if (Lenis && !calm) {
    const lenis = new Lenis({ lerp: 0.1, wheelMultiplier: 1, syncTouch: false, autoRaf: false, allowNestedScroll: true, anchors: { offset: -24, duration: 1.2 } });
    lenis.on("scroll", ScrollTrigger.update);
    gsap.ticker.add((t) => lenis.raf(t * 1000));
    gsap.ticker.lagSmoothing(0);
    ctx.lenis = lenis;
  }
  ctx.onScroll = (fn) => (ctx.lenis ? ctx.lenis.on("scroll", (l) => fn(l.scroll, l.velocity)) : addEventListener("scroll", () => fn(scrollY, 0), { passive: true }));

  /* ------------------------------------------------------------------ M5 + M7 word sharpen, then ink sweep */
  function sharpen(el, { delay = 0, ink = true } = {}) {
    if (!SplitText || el.__llm) return reveal(el, delay);
    el.__llm = 1;
    const color = getComputedStyle(el).color;
    const split = SplitText.create(el, { type: "words", wordsClass: "llm-w", aria: "auto" });
    const words = split.words;
    const inkWords = ink ? words.filter((w) => w.parentElement === el) : [];
    inkWords.forEach((w) => Object.assign(w.style, {
      backgroundImage: `linear-gradient(90deg, ${color} 0%, ${color} 42%, ${C.muted} 58%, ${C.muted} 100%)`,
      backgroundSize: "250% 100%", backgroundPosition: "100% 0", backgroundRepeat: "no-repeat",
      webkitBackgroundClip: "text", backgroundClip: "text", webkitTextFillColor: "transparent",
    }));
    gsap.set(el, { opacity: 1 });
    const tl = gsap.timeline({ delay, onComplete: () => split.revert() });
    tl.fromTo(words, { opacity: 0, filter: "blur(12px)", y: "0.3em" },
      { opacity: 1, filter: "blur(0px)", y: 0, duration: 0.9, ease: E.quint, stagger: 0.055 });
    if (inkWords.length) tl.to(inkWords, { backgroundPosition: "0% 0", duration: 0.55, ease: "none", stagger: 0.05 }, Math.min(0.45, words.length * 0.05));
    return tl;
  }

  /* ------------------------------------------------------------------ M6 line rise (falls back to a block rise if
     splitting would move a single pixel) */
  function lines(el, delay = 0) {
    if (!SplitText || el.__llm) return reveal(el, delay);
    el.__llm = 1;
    const h0 = el.getBoundingClientRect().height;
    const split = SplitText.create(el, { type: "lines", mask: "lines", linesClass: "llm-ln", aria: "auto" });
    if (Math.abs(el.getBoundingClientRect().height - h0) > 0.5 || !split.lines.length) { split.revert(); el.__llm = 0; return reveal(el, delay, 16); }
    gsap.set(el, { opacity: 1 });
    return gsap.fromTo(split.lines, { yPercent: 105 }, { yPercent: 0, duration: 0.7, ease: E.quint, stagger: 0.07, delay, onComplete: () => split.revert() });
  }

  /* plain fade-rise (eyebrows, badges, small blocks) */
  function reveal(el, delay = 0, y = 10) {
    return gsap.fromTo(el, { opacity: 0, y }, { opacity: 1, y: 0, duration: 0.6, delay, ease: E.quint, clearProps: "transform" });
  }

  /* ------------------------------------------------------------------ M18 card lift + one sheen pass */
  function liftFrom(el) { return area(el) < 520000 ? { y: 28, scale: 0.985, filter: "blur(8px)", opacity: 0 } : { y: 28, opacity: 0 }; }
  function lift(items, { delay = 0, stagger = 0.09 } = {}) {
    items = items.filter(Boolean);
    if (!items.length) return;
    items.forEach((el) => gsap.set(el, liftFrom(el)));
    return gsap.to(items, { y: 0, scale: 1, filter: "blur(0px)", opacity: 1, duration: 0.8, delay, ease: E.quint, clearProps: "transform,filter,opacity",
      stagger: { each: stagger, onComplete() { sheen(this.targets()[0]); } } });
  }
  function sheen(el) {
    if (!el || !el.classList.contains("llm-card")) return;
    el.classList.remove("llm-sheen-run"); void el.offsetWidth; el.classList.add("llm-sheen-run");
    setTimeout(() => el.classList.remove("llm-sheen-run"), 1400);
  }

  /* ------------------------------------------------------------------ M8 digit roll (odometer). The real text stays
     in place (made transparent) under an aria-hidden copy whose digits roll; the copy is removed at the end. */
  function roll(el, delay = 0) {
    if (!el || el.__roll || !/\d/.test(el.textContent)) return;
    el.__roll = 1;
    const cs = getComputedStyle(el);
    const ov = document.createElement("span");
    ov.className = "llm-roll"; ov.setAttribute("aria-hidden", "true");
    el.childNodes.forEach((n) => ov.appendChild(n.cloneNode(true)));
    ov.style.setProperty("--llm-c", cs.color);
    ov.style.padding = cs.padding; ov.style.textAlign = cs.textAlign; ov.style.whiteSpace = "nowrap";
    if (cs.display.includes("flex")) { ov.style.display = cs.display; ov.style.alignItems = cs.alignItems; ov.style.justifyContent = cs.justifyContent; ov.style.gap = cs.gap; }
    const walker = document.createTreeWalker(ov, NodeFilter.SHOW_TEXT);
    const texts = []; while (walker.nextNode()) texts.push(walker.currentNode);
    const cols = [];
    texts.forEach((t) => {
      if (!/\d/.test(t.nodeValue)) return;
      const frag = document.createDocumentFragment();
      let buf = "";
      for (const ch of t.nodeValue) {
        if (ch >= "0" && ch <= "9") {
          if (buf) { frag.appendChild(document.createTextNode(buf)); buf = ""; }
          const col = document.createElement("span"); col.className = "llm-col";
          const g = document.createElement("span"); g.className = "llm-ghost"; g.textContent = ch;
          const strip = document.createElement("span"); strip.className = "llm-strip";
          const dgt = +ch, seq = "0123456789" + "0123456789".slice(0, dgt + 1);
          for (const k of seq) { const b = document.createElement("span"); b.textContent = k; strip.appendChild(b); }
          col.append(g, strip); frag.appendChild(col); cols.push({ col, strip, n: 10 + dgt });
        } else buf += ch;
      }
      if (buf) frag.appendChild(document.createTextNode(buf));
      t.parentNode.replaceChild(frag, t);
    });
    if (!cols.length) { el.__roll = 0; return; }
    const wasStatic = cs.position === "static";
    if (wasStatic) el.classList.add("llm-rel");
    el.classList.add("llm-rolling");
    el.appendChild(ov);
    cols.forEach((c) => {
      const h = c.col.getBoundingClientRect().height || parseFloat(cs.lineHeight) || 20;
      c.h = h;
      Array.from(c.strip.children).forEach((b) => { b.style.height = h + "px"; b.style.lineHeight = h + "px"; });
    });
    let done = false;
    const finish = () => { if (done) return; done = true; mo.disconnect(); tl.kill(); ov.remove(); el.classList.remove("llm-rolling"); if (wasStatic) el.classList.remove("llm-rel"); };
    const mo = new MutationObserver((ms) => { if (ms.some((m) => Array.from(m.addedNodes).concat(Array.from(m.removedNodes)).some((n) => n !== ov))) finish(); });
    mo.observe(el, { childList: true, characterData: true, subtree: false });
    const tl = gsap.timeline({ delay, onComplete: finish });
    cols.slice().reverse().forEach((c, i) => tl.fromTo(c.strip, { y: 0 }, { y: -c.n * c.h, duration: 0.95, ease: E.quint }, i * 0.04));
    return tl;
  }
  ctx.roll = roll;

  /* live values (book counters refresh, protect premium): when the real value changes, the new one sharpens in.
     It never rolls from zero and never invents an intermediate number. */
  function watchLive(el) {
    let last = el.textContent;
    new MutationObserver(() => {
      if (el.querySelector(".llm-roll")) return;
      const now = el.textContent;
      if (now === last) return;
      last = now;
      gsap.fromTo(el, { opacity: 0.25, filter: "blur(5px)", y: 5 }, { opacity: 1, filter: "blur(0px)", y: 0, duration: 0.55, ease: E.quint, clearProps: "filter,transform,opacity" });
    }).observe(el, { childList: true, characterData: true, subtree: true });
  }

  /* ------------------------------------------------------------------ M9 typewriter for terminals and commands */
  function typeTerm(body, delay = 0) {
    if (body.__typed) return; body.__typed = 1;
    const cs = getComputedStyle(body);
    const lh = parseFloat(cs.lineHeight) || 20, pt = parseFloat(cs.paddingTop) || 0, pl = parseFloat(cs.paddingLeft) || 0;
    const box = body.getBoundingClientRect(), W = box.width, H = box.height;
    const first = body.querySelector("b");
    const fw = first ? first.getBoundingClientRect().width : W - pl;
    const n = Math.max(1, Math.round((H - pt - (parseFloat(cs.paddingBottom) || 0)) / lh));
    const chars = first ? first.textContent.length : 20;
    const static0 = cs.position === "static";
    if (static0) body.classList.add("llm-rel");
    const caret = document.createElement("i"); caret.className = "llm-caret"; caret.setAttribute("aria-hidden", "true");
    body.appendChild(caret);
    const cw = parseFloat(cs.fontSize) * 0.6 || 8;
    const s = { x: 0, line: 1 };
    const paint = () => {
      const right = s.line <= 1 ? Math.max(0, W - pl - s.x - cw) : 0;
      const bottom = Math.max(0, H - pt - lh * s.line);
      body.style.clipPath = `inset(0 ${right}px ${bottom}px 0)`;
      caret.style.left = (pl + s.x) + "px";
      caret.style.top = (pt + lh * (s.line - 1)) + "px";
    };
    paint();
    const end = () => { caret.remove(); if (static0) body.classList.remove("llm-rel"); };
    const tl = gsap.timeline({ delay, onComplete: () => { body.style.clipPath = ""; if (n > 1) end(); else { caret.classList.add("blink"); setTimeout(end, 3100); } } });
    tl.to(s, { x: fw, duration: Math.min(1.3, chars * 0.022), ease: `steps(${Math.max(1, chars)})`, onUpdate: paint });
    if (n > 1) tl.add(() => { caret.style.opacity = 0; }, ">+0.1").to(s, { line: n, duration: (n - 1) * 0.07, ease: `steps(${n - 1})`, onUpdate: paint }, ">");
    return tl;
  }
  function typeLine(el, delay = 0) {
    if (el.__typed) return; el.__typed = 1;
    const n = Math.max(8, el.textContent.length);
    return gsap.fromTo(el, { clipPath: "inset(0 100% 0 0)" }, { clipPath: "inset(0 0% 0 0)", duration: Math.min(0.9, n * 0.02), delay, ease: `steps(${Math.min(60, n)})`, clearProps: "clipPath" });
  }

  /* ------------------------------------------------------------------ charts draw themselves (M22 / M23) */
  function prepChart(svg) {
    if (svg.__prep) return svg.__prep;
    const vb = svg.viewBox && svg.viewBox.baseVal;
    const VW = vb && vb.width ? vb.width : 1000;
    const stroke = [], area = [], dots = [], bars = [], dashed = [];
    $$("path, polyline", svg).forEach((p) => {
      const fill = (p.getAttribute("fill") || "").trim();
      if (fill === "none" && p.getAttribute("stroke") && !p.getAttribute("stroke-dasharray")) stroke.push(p);
      else if (fill && fill !== "none") area.push(p);
    });
    $$("circle", svg).forEach((c) => dots.push(c));
    // bars = a series of same-width rects (backgrounds, windows and label boxes are left alone)
    const byW = {};
    $$("rect", svg).forEach((r) => { const w = +r.getAttribute("width") || 0, h = +r.getAttribute("height") || 0; if (w > 0 && h > 0 && w < VW * 0.4) (byW[w.toFixed(2)] = byW[w.toFixed(2)] || []).push(r); });
    Object.values(byW).forEach((g) => { if (g.length >= 2) bars.push(...g); });
    $$("line[stroke-dasharray]", svg).forEach((l) => dashed.push(l));
    // whiskers (vertical interval lines) grow out of their point
    const whisk = $$("line:not([stroke-dasharray])", svg).filter((l) => l.getAttribute("x1") === l.getAttribute("x2") && Math.abs((+l.getAttribute("y1")) - (+l.getAttribute("y2"))) > 2);
    const xs = dots.map((c) => +c.getAttribute("cx") || 0);
    const x0 = Math.min(...xs, 0), x1 = Math.max(...xs, 1);
    stroke.forEach((p) => { const L = p.getTotalLength ? p.getTotalLength() : 1000; p.__L = L; gsap.set(p, { strokeDasharray: L, strokeDashoffset: L }); });
    gsap.set(area, { opacity: 0 });
    gsap.set(dots, { scale: 0, transformOrigin: "50% 50%" });
    gsap.set(bars, { scaleY: 0, transformOrigin: "50% 100%" });
    gsap.set(dashed, { opacity: 0 });
    gsap.set(whisk, { scaleY: 0, transformOrigin: "50% 50%" });
    const play = (delay = 0.1) => {
      const D = 1.4, tl = gsap.timeline({ delay });
      stroke.forEach((p) => tl.to(p, { strokeDashoffset: 0, duration: D, ease: E.inout, onComplete: () => { p.style.strokeDasharray = ""; p.style.strokeDashoffset = ""; } }, 0));
      tl.to(area, { opacity: 1, duration: 0.9, ease: "power1.out" }, 0.35);
      dots.forEach((c, i) => {
        const k = x1 > x0 ? ((+c.getAttribute("cx") || 0) - x0) / (x1 - x0) : i / Math.max(1, dots.length);
        tl.to(c, { scale: 1, duration: 0.35, ease: "back.out(2.2)", clearProps: "transform" }, 0.05 + (stroke.length ? D * 0.92 * k : i * 0.05));
      });
      whisk.forEach((l, i) => {
        const k = x1 > x0 ? ((+l.getAttribute("x1") || 0) - x0) / (x1 - x0) : i / Math.max(1, whisk.length);
        tl.to(l, { scaleY: 1, duration: 0.5, ease: E.quint, clearProps: "transform" }, 0.15 + (stroke.length ? D * 0.92 * Math.min(1, Math.max(0, k)) : i * 0.05));
      });
      tl.to(bars, { scaleY: 1, duration: 0.5, ease: E.quint, stagger: 0.06, clearProps: "transform" }, 0);
      tl.to(dashed, { opacity: 1, duration: 0.5, ease: "power1.out", stagger: 0.1 }, stroke.length ? D * 0.7 : 0.4);
      return tl;
    };
    svg.__prep = play;
    return play;
  }
  function chart(svg) {
    if (svg.__chart) return; svg.__chart = 1;
    const play = prepChart(svg);
    once(svg, () => play(0.15), "top 85%");
  }
  /* containers whose chart is re-rendered by page JS (book #chart): re-prepare until it has been seen */
  function chartHost(host) {
    let seen = false;
    const prep = () => { const s = $("svg", host); if (s && !seen) prepChart(s); };
    prep();
    new MutationObserver(prep).observe(host, { childList: true });
    once(host, () => { seen = true; const s = $("svg", host); if (s && s.__prep) s.__prep(0.15); }, "top 85%");
  }

  /* ------------------------------------------------------------------ table rows stagger (M18 rows: first 12, 30 ms) */
  function tbody(tb) {
    if (tb.__llm) return; tb.__llm = 1;
    let seen = false;
    // inside a scroll box a moved row would add scrollable overflow (a transient scrollbar): fade + blur only there
    const boxed = !!tb.closest(".scroll-x, .chart-scroll");
    const from = boxed ? { opacity: 0, filter: "blur(4px)" } : { opacity: 0, y: 10 };
    const hide = () => { if (!seen) gsap.set($$(":scope > tr", tb).slice(0, 12), from); };
    hide();
    new MutationObserver(hide).observe(tb, { childList: true });
    once(tb, () => {
      seen = true;
      const rows = $$(":scope > tr", tb).slice(0, 12);
      gsap.to(rows, { ...(boxed ? { filter: "blur(0px)" } : { y: 0 }), opacity: 1, duration: 0.55, ease: E.quint, stagger: 0.03, delay: intro() ? 0.5 : 0.15, clearProps: "transform,opacity,filter" });
    }, "top 92%");
  }

  /* ------------------------------------------------------------------ bars grow to their real width */
  function bars(els, { delay = 0, stagger = 0.08, axis = "x" } = {}) {
    els = els.filter((b) => !b.__bar);
    if (!els.length) return;
    els.forEach((b) => (b.__bar = 1));
    const from = axis === "x" ? { scaleX: 0, transformOrigin: "0% 50%" } : { scaleY: 0, transformOrigin: "50% 100%" };
    return gsap.fromTo(els, from, { scaleX: 1, scaleY: 1, duration: 0.9, delay, stagger, ease: E.quint, clearProps: "transform" });
  }

  /* ================================================================== attach to the page */
  const main = $("main") || document.body;
  const lifted = new Set();

  /* M2 nav intro (first screen only) */
  const navKids = calm ? [] : $$(".appbar-in > *");
  if (navKids.length) gsap.fromTo(navKids, { opacity: 0, y: -10 }, { opacity: 1, y: 0, duration: 0.7, ease: E.quint, stagger: 0.08, delay: 0.05, clearProps: "transform" });

  /* M3 companion: hero copy lifts away and fades a little as the hero leaves (scrubbed; content stays readable) */
  if (!calm) $$(".hero-light").forEach((hero) => {
    const copy = $(".hero-copy", hero);
    if (!copy || !desktop()) return;
    gsap.to(copy, { y: -64, opacity: 0.5, ease: "none", scrollTrigger: { trigger: hero, start: "top top", end: "bottom top", scrub: 0.6 } });
  });

  /* card sets (M18), revealed in batches so a row of cards staggers */
  const CARD_SEL = [
    "main .panel", ".counters > div", ".stat-row", ".mini-stats > div", "main .term", ".limit", ".pay",
    ".hero-stats > div", "main > .wrap > .notice", ".protect-main > *",
  ].join(",");
  const cards = calm ? [] : $$(CARD_SEL).filter((el) => !el.closest(".hidden") || el.id === "quote-panel");
  const cardSet = new Set(cards);
  const topCards = cards.filter((el) => !inside(el, cardSet));
  topCards.forEach((el) => { lifted.add(el); handled.add(el); gsap.set(el, liftFrom(el)); });
  ScrollTrigger.batch(topCards, {
    start: "top 92%", once: true,
    onEnter: (batch) => lift(batch, { delay: intro() ? 0.45 : 0, stagger: 0.09 }),
  });

  /* card hover: M31 spotlight (+ slight tilt on small cards), M18 sheen layer */
  const SPOT_SEL = "main .panel, .counters > div, main .term, .pay, .stat-row";
  $$(SPOT_SEL).forEach((el) => {
    if (el.style.background || el.style.backgroundImage) return;           // inline backgrounds keep their own look
    el.classList.add("llm-card");
  });
  if (ctx.fine) {
    const TILT_SEL = ".counters > div, .terms-strip > .panel, .pay, .pol-hero > aside, .vx-tier, .flow > .panel";
    $$(".llm-card, .pol-hero > aside").forEach((el) => {
      const tilt = !calm && el.matches(TILT_SEL) && el.getBoundingClientRect().width < 560;
      const sx = gsap.quickTo(el, "--llm-spot", { duration: 0.25, ease: "power2.out" });
      let rx, ry;
      if (tilt) {
        el.classList.add("llm-tilt");
        gsap.set(el, { transformPerspective: 1000 });
        rx = gsap.quickTo(el, "rotationX", { duration: 0.45, ease: E.snap });
        ry = gsap.quickTo(el, "rotationY", { duration: 0.45, ease: E.snap });
      }
      el.addEventListener("pointermove", (e) => {
        const r = el.getBoundingClientRect();
        const x = e.clientX - r.left, y = e.clientY - r.top;
        el.style.setProperty("--llm-mx", x + "px"); el.style.setProperty("--llm-my", y + "px");
        sx(1);
        if (tilt) { const k = el.matches(".pol-hero > aside") ? 2 : 3; ry(((x / r.width) - 0.5) * 2 * k); rx(-((y / r.height) - 0.5) * 2 * k); }
      });
      el.addEventListener("pointerleave", () => { sx(0); if (tilt) { rx(0); ry(0); } });
    });
  }

  /* headings M5/M7 (h1, h2 outside cards), eyebrows, ledes M6, actions */
  const units = [];
  if (!calm) {
  $$("main h1, main h2").forEach((h) => { if (!inside(h, cardSet) && !h.closest(".hidden")) units.push([h, "head"]); });
  $$("main .eyebrow, main .section-eyebrow, .hero-chips, .status-row, .book-hero .live, .proof-hero > div:last-child, .vx-hero-meta").forEach((el) => { if (!inside(el, cardSet)) units.push([el, "fade"]); });
  $$("main .lede").forEach((p) => { if (!inside(p, cardSet) && !p.closest(".hidden")) units.push([p, "lines"]); });
  $$(".hero-actions, .protect-hero .steps, .page-head > form").forEach((el) => { if (!inside(el, cardSet)) units.push([el, "kids"]); });
  units.forEach(([el, kind]) => {
    if (handled.has(el)) return;
    handled.add(el);
    gsap.set(el, { opacity: 0 });
    const top = el.getBoundingClientRect().top < vh();
    // first screen: one choreography (M2, <= 1.6 s): eyebrow 0.1, headline 0.2, copy 0.55, actions 0.75
    const d0 = top ? ({ fade: 0.1, head: 0.2, lines: 0.55, kids: 0.75 })[kind] : 0;
    const run = () => {
      if (kind === "head") return sharpen(el, { delay: d0, ink: el.tagName === "H1" || el.tagName === "H2" });
      if (kind === "lines") return lines(el, d0 + (top ? 0 : 0.15));
      if (kind === "kids") {
        gsap.set(el, { opacity: 1 });
        const kids = Array.from(el.children).filter((k) => !k.classList.contains("cg"));
        return gsap.fromTo(kids, { opacity: 0, y: 14 }, { opacity: 1, y: 0, duration: 0.7, delay: d0, ease: E.quint, stagger: 0.08, clearProps: "transform" });
      }
      if (el.classList.contains("status-row")) {
        gsap.set(el, { opacity: 1 });
        const chips = $$(".chip", el);
        gsap.fromTo(chips, { opacity: 0, y: 6 }, { opacity: 1, y: 0, duration: 0.45, delay: d0 + 0.1, stagger: 0.06, ease: E.quint, clearProps: "transform,opacity" });
        const on = $(".chip.on", el);
        if (on) gsap.fromTo(on, { scale: 1 }, { scale: 1.08, duration: 0.22, yoyo: true, repeat: 1, delay: d0 + 0.9, ease: "power2.out", onComplete: () => gsap.set(on, { clearProps: "transform" }) });
        return;
      }
      return reveal(el, d0, 8);
    };
    top ? run() : once(el, run, "top 90%");
  });
  }

  /* step lists light in order (M20 without a pin: the page has no pinned scene) */
  if (!calm) $$(".ol").forEach((ol) => {
    const steps = Array.from(ol.children);
    gsap.set(steps, { opacity: 0.25 });
    once(ol, () => gsap.to(steps, { opacity: 1, duration: 0.5, stagger: 0.28, delay: 0.3, ease: "power1.out", clearProps: "opacity" }), "top 85%");
  });

  /* M8 numbers */
  const NUM_SEL = ".counters .v, .stat-row .n, .mini-stats .n, .hero-stats .n, .score .big .a, .score .big .b, .pol-hero .bignum, .chart-foot .n, .vx-stats .n, .vx-stats .v";
  $$(NUM_SEL).forEach((el) => {
    const top = el.getBoundingClientRect().top < vh();
    if (!calm) once(el, () => roll(el, top ? 0.6 : 0.25), "top 92%");
    if (el.id && el.closest(".counters")) watchLive(el);
  });

  /* charts and bars */
  if (!calm) {
  $$("svg.chart").forEach((svg) => { if (!svg.closest("#chart")) chart(svg); });
  $$("#chart").forEach(chartHost);
  $$("main .table tbody").forEach(tbody);
  $$(".sellers").forEach((s) => once(s, () => bars($$(".bar span", s), { delay: 0.9, stagger: 0.1 }), "top 95%"));
  $$(".band").forEach((band) => {
    const range = $(".range", band), pred = $(".pred", band), real = $(".real", band);
    if (!range || !pred || !real) return;
    gsap.set(range, { scaleX: 0, transformOrigin: "0% 50%" }); gsap.set(pred, { opacity: 0, y: -12 }); gsap.set(real, { opacity: 0 });
    once(band, () => {
      const dx = pred.getBoundingClientRect().left - real.getBoundingClientRect().left - real.getBoundingClientRect().width / 2;
      gsap.timeline({ delay: 0.3 })
        .to(range, { scaleX: 1, duration: 0.6, ease: E.quint, clearProps: "transform" })
        .to(pred, { opacity: 1, y: 0, duration: 0.4, ease: "back.out(2)", clearProps: "transform" }, "-=0.2")
        .fromTo(real, { opacity: 1, x: dx }, { x: 0, duration: 1.1, ease: "power3.inOut", clearProps: "transform" }, "+=0.1");
    }, "top 90%");
  });
  $$(".cellbar").forEach((cb, i) => {
    const r = $(".real", cb), rg = $(".range", cb);
    if (!r) return;
    gsap.set(r, { scale: 0 }); if (rg) gsap.set(rg, { scaleX: 0, transformOrigin: "0% 50%" });
    once(cb, () => { if (rg) gsap.to(rg, { scaleX: 1, duration: 0.6, delay: 0.2 + (i % 12) * 0.04, ease: E.quint, clearProps: "transform" }); gsap.to(r, { scale: 1, duration: 0.4, delay: 0.5 + (i % 12) * 0.04, ease: "back.out(2.4)", clearProps: "transform" }); }, "top 95%");
  });
  $$(".proof-hero .pulse path").forEach((p) => {
    const L = p.getTotalLength(); gsap.set(p, { strokeDasharray: L, strokeDashoffset: L });
    gsap.to(p, { strokeDashoffset: 0, duration: 2.2, delay: 0.5, ease: E.inout, onComplete: () => { p.style.strokeDasharray = ""; p.style.strokeDashoffset = ""; } });
  });
  }

  /* terminals and copy commands (M9) */
  if (!calm) $$("main .term-body").forEach((b) => once(b, () => typeTerm(b, 0.35), "top 85%"));
  if (!calm) $$("main .copy").forEach((c) => { if (!c.closest(".hidden")) once(c, () => typeLine(c, intro() ? 1.4 : 0.3), "top 95%"); });

  /* M28 VerdictReveal on the policy verdict card: sweep in the verdict colour, stamp, kv rows, sellers */
  $$(".verdict-reveal").forEach((card) => {
    card.classList.add("llm-vsweep");
    if (calm) { once(card, () => gsap.delayedCall(0.2, () => sheen(card)), "top 85%"); return; }   // sweep only, nothing hidden
    const big = $(".verdict-big, .bignum", card);
    const rows = $$(".kv > div", card);
    const note = $(".notice", card);
    if (big) gsap.set(big, { opacity: 0 });
    gsap.set(rows, { opacity: 0 });
    if (note) gsap.set(note, { opacity: 0, y: 10 });
    const run = () => {
      const tl = gsap.timeline({ delay: intro() ? 0.55 : 0.2 });
      tl.add(() => sheen(card), 0.15);
      if (big) tl.fromTo(big, { opacity: 0, scale: 1.06, filter: "blur(6px)" }, { opacity: 1, scale: 1, filter: "blur(0px)", duration: 0.35, ease: "power2.out", transformOrigin: "0% 50%", clearProps: "transform,filter" }, 0.25);
      tl.to(rows, { opacity: 1, duration: 0.35, stagger: 0.025, ease: "power1.out", clearProps: "opacity" }, 0.5);
      if (note) tl.to(note, { opacity: 1, y: 0, duration: 0.6, ease: E.quint, clearProps: "transform,opacity" }, 0.75);
    };
    card.getBoundingClientRect().top < vh() ? run() : once(card, run, "top 85%");
  });

  /* M27 CountdownRing: the ring turns in on first view; head breathes (CSS); last 10 s of a quote pulse at 1 Hz */
  $$(".cring").forEach((ring) => {
    const svg = $("svg", ring), c = $(".c", ring);
    if (!svg) return;
    const run = () => {
      // the independent CSS `rotate` property composes with the ring's own transform: rotate(-90deg)
      svg.style.rotate = "var(--llm-r, 0deg)";
      gsap.fromTo(svg, { "--llm-r": "-110deg", opacity: 0 }, { "--llm-r": "0deg", opacity: 1, duration: 1.2, ease: E.inout, clearProps: "opacity", onComplete: () => { svg.style.rotate = ""; } });
      if (c) gsap.fromTo(c, { opacity: 0, filter: "blur(6px)" }, { opacity: 1, filter: "blur(0px)", duration: 0.7, delay: 0.4, ease: E.quint, clearProps: "filter,opacity" });
    };
    if (!calm && !ring.closest(".hidden")) (ring.getBoundingClientRect().top < vh() ? gsap.delayedCall(0.5, run) : once(ring, run, "top 90%"));
    ring.__run = run;
    const t = $("#ring-t", ring);
    if (t) new MutationObserver(() => {
      const m = /^(\d+):(\d\d)$/.exec(t.textContent.trim());
      const left = m ? +m[1] * 60 + +m[2] : 99;
      ring.classList.toggle("llm-pulse", left > 0 && left <= 10);
    }).observe(t, { childList: true, characterData: true, subtree: true });
  });

  /* M26 ShieldRing: the wordmark ring takes one extra turn on hover; the protected token's ring ripples on a quote */
  $$(".wordmark").forEach((w) => {
    const ring = $(".shield-ring", w);
    if (!ring) return;
    let busy = false;
    w.addEventListener("pointerenter", () => { if (busy) return; busy = true; gsap.fromTo(ring, { rotation: 0 }, { rotation: 360, duration: 1.2, ease: E.inout, onComplete: () => { busy = false; gsap.set(ring, { clearProps: "transform" }); } }); });
  });
  function ripple(host) {
    if (!host) return;
    const r = document.createElement("i"); r.className = "llm-ripple"; r.setAttribute("aria-hidden", "true");
    host.appendChild(r);
    gsap.fromTo(r, { scale: 1, opacity: 0.9 }, { scale: 1.7, opacity: 0, duration: 1.1, ease: "power2.out", onComplete: () => r.remove() });
    gsap.fromTo(host, { scale: 1 }, { scale: 1.05, duration: 0.18, yoyo: true, repeat: 1, ease: "power2.out", onComplete: () => gsap.set(host, { clearProps: "transform" }) });
  }

  /* /protect: the quote workspace is rendered by protect.js; animate each new state as it lands (M32, M28 step 2) */
  const qp = $("#quote-panel");
  if (qp) {
    let pending = 0;
    const onQuote = () => {
      const ok = $("#q-ok");
      if (!ok || ok.classList.contains("hidden")) return;
      const rows = $$("#bd-rows .bd-row");
      gsap.fromTo(rows, { opacity: 0, x: -8 }, { opacity: 1, x: 0, duration: 0.45, ease: E.quint, stagger: 0.09, clearProps: "transform,opacity" });
      $$("#bd-bar span").forEach((s) => (s.__bar = 0));
      bars($$("#bd-bar span"), { stagger: 0.07, delay: 0.1 });
      gsap.fromTo($$("#q-chips .stat-chip, #q-bond > *"), { opacity: 0, y: 6 }, { opacity: 1, y: 0, duration: 0.4, stagger: 0.04, ease: E.quint, clearProps: "transform,opacity" });
      ripple($(".q-title .shield-ring"));
      const ring = $(".cring", ok); if (ring && ring.__run && !ring.__ran) { ring.__ran = 1; ring.__run(); }
    };
    const onRefused = () => {
      const box = $("#q-refused");
      if (!box || box.classList.contains("hidden") || !box.firstElementChild) return;
      const kids = $$(".refusal > *", box);
      gsap.fromTo(kids, { opacity: 0, y: 12, filter: "blur(6px)" }, { opacity: 1, y: 0, filter: "blur(0px)", duration: 0.6, stagger: 0.08, ease: E.quint, clearProps: "transform,filter,opacity" });
      const chip = $(".chip", box);
      if (chip) gsap.fromTo(chip, { scale: 1.08 }, { scale: 1, duration: 0.35, ease: "power2.out", clearProps: "transform" });
      sheen(qp.classList.contains("llm-card") ? qp : null);
    };
    const onReasons = () => {
      const sec = $("#reasons-section");
      if (!sec || sec.classList.contains("hidden")) return;
      gsap.fromTo($$("#reasons .r"), { opacity: 0, y: 12 }, { opacity: 1, y: 0, duration: 0.5, ease: E.quint, stagger: 0.04, delay: 0.15, clearProps: "transform,opacity" });
      gsap.fromTo($$("#hazard-box .kv > div"), { opacity: 0 }, { opacity: 1, duration: 0.4, stagger: 0.02, delay: 0.2, clearProps: "opacity" });
      ScrollTrigger.refresh();
    };
    const schedule = (fn) => { cancelAnimationFrame(pending); pending = requestAnimationFrame(fn); };
    new MutationObserver((ms) => {
      const ids = new Set(ms.map((m) => m.target.id).filter(Boolean));
      if (ids.has("bd-rows") || ids.has("q-ok")) schedule(onQuote);
      if (ids.has("q-refused")) requestAnimationFrame(onRefused);
    }).observe(qp, { childList: true, subtree: true, attributes: true, attributeFilter: ["class"] });
    const rs = $("#reasons-section");
    if (rs) new MutationObserver(() => requestAnimationFrame(onReasons)).observe(rs, { attributes: true, attributeFilter: ["class"] });
    const prem = $("#premium"); if (prem) watchLive(prem);
    const tl = $("#tok-list");
    if (tl) new MutationObserver(() => gsap.fromTo($$(".tok", tl), { opacity: 0, x: -8 }, { opacity: 1, x: 0, duration: 0.45, stagger: 0.04, ease: E.quint, clearProps: "transform,opacity" })).observe(tl, { childList: true });
    const vb = $("#vault-box");
    if (vb) new MutationObserver(() => { bars($$(".meter span", vb), { stagger: 0.1, delay: 0.1 }); gsap.fromTo($$(".cap-row", vb), { opacity: 0, y: 8 }, { opacity: 1, y: 0, duration: 0.5, stagger: 0.06, ease: E.quint, clearProps: "transform,opacity" }); }).observe(vb, { childList: true });
    const steps = $$("#steps .step .n");
    if (steps.length) gsap.fromTo(steps, { scale: 0.4, opacity: 0 }, { scale: 1, opacity: 1, duration: 0.45, stagger: 0.2, delay: 0.9, ease: "back.out(2)", clearProps: "transform,opacity" });
  }

  /* M4 light seam: a crest travels along each section boundary once as it comes into view (nothing stays drawn) */
  $$("main .section, main .book-sec, .footer").forEach((s) => {
    if (getComputedStyle(s).position === "static") return;
    s.classList.add("llm-seam");
    once(s, () => {
      const w = s.getBoundingClientRect().width;
      gsap.timeline()
        .fromTo(s, { "--llm-seam-x": "-260px", "--llm-seam-o": 0 }, { "--llm-seam-x": `${w}px`, duration: 1.6, ease: E.inout })
        .to(s, { "--llm-seam-o": 1, duration: 0.35, ease: "power1.out" }, 0)
        .to(s, { "--llm-seam-o": 0, duration: 0.45, ease: "power1.in" }, 1.15);
    }, "top 92%");
  });

  /* M39 footer: columns rise, the ids strip lifts, the word band rises; the attribution line never animates */
  const ft = calm ? null : $(".footer");
  if (ft) {
    const cols = $$(".footer-top > div", ft), ids = $(".ids", ft), disc = $(".disclaimer", ft), band = $(".wordband", ft);
    gsap.set(cols, { opacity: 0, y: 16 });
    if (ids) gsap.set(ids, { opacity: 0, y: 16 });
    if (disc) gsap.set(disc, { opacity: 0 });
    once(ft, () => {
      gsap.to(cols, { opacity: 1, y: 0, duration: 0.7, ease: E.quint, stagger: 0.06, clearProps: "transform,opacity" });
      if (ids) gsap.to(ids, { opacity: 1, y: 0, duration: 0.7, delay: 0.25, ease: E.quint, clearProps: "transform,opacity" });
      if (disc) gsap.to(disc, { opacity: 1, duration: 0.8, delay: 0.4, clearProps: "opacity" });
    }, "top 92%");
    if (band) { gsap.set(band, { yPercent: 45, opacity: 0 }); once(band, () => gsap.to(band, { yPercent: 0, opacity: 1, duration: 1.4, ease: E.expo, clearProps: "transform,opacity" }), "top 98%"); }
  }

  /* M29 magnetic pull on the hero CTAs (independent `translate`, so the existing hover transform still applies) */
  if (ctx.fine && !calm) {
    $$(".hero-actions .btn").forEach((b) => {
      gsap.set(b, { "--llm-tx": "0px", "--llm-ty": "0px" });
      b.style.translate = "var(--llm-tx, 0px) var(--llm-ty, 0px)";
      const qx = gsap.quickTo(b, "--llm-tx", { duration: 0.5, ease: E.snap, unit: "px" }), qy = gsap.quickTo(b, "--llm-ty", { duration: 0.5, ease: E.snap, unit: "px" });
      addEventListener("pointermove", (e) => {
        const r = b.getBoundingClientRect();
        const dx = e.clientX - (r.left + r.width / 2), dy = e.clientY - (r.top + r.height / 2);
        const near = Math.abs(dx) < r.width / 2 + 80 && Math.abs(dy) < r.height / 2 + 80;
        qx(near ? Math.max(-6, Math.min(6, dx * 0.12)) : 0); qy(near ? Math.max(-6, Math.min(6, dy * 0.18)) : 0);
      }, { passive: true });
    });
  }

  /* keep trigger positions right when page JS changes heights (book rows, protect reasons, vault boxes) */
  if (window.ResizeObserver) {
    let t = 0;
    new ResizeObserver(() => { clearTimeout(t); t = setTimeout(() => ScrollTrigger.refresh(), 200); }).observe(document.body);
  }
  ScrollTrigger.refresh();
  ctx.ready = true;
}

export default init;
