/* Lifeline landing "/" motion and live data (templates/landing.html, css/landing.css).

   Rules: every number and line is already in the HTML (server-rendered from the running system); this file only
   animates it, keeps the book live, and fills the vault and bond status from the backend's own JSON endpoints.
   - Libraries: self-hosted GSAP + ScrollTrigger + SplitText and Lenis (static/vendor). Without them, or under
     prefers-reduced-motion, nothing moves and the page is complete as served.
   - Desktop (>= 901 px): the PAYOUT and REFUSE scenes are pinned and scrubbed by the scroll; the Fair Settle rules
     assemble with the scroll. Narrow screens: the same timelines play once when they come into view, nothing pins.
   - Content is never hidden waiting for the scroll: cards, verdicts, named wallets and terminal lines are in their
     final layout from the start (dimmed at most) and motion only adds emphasis. Only plain counters count up, and
     only once; prices, percentages and amounts are always shown at their real value.
   - The light (window.LifelineLight from static/js/light.js + static/motion/lightflow.js) is one steady stage for the
     whole page: no scene changes and no pulses on scroll, it only keeps flowing in random directions. Entry buttons are wired by static/js/entry.js. */
(function () {
  "use strict";

  const D = document.documentElement;
  const RM = !!(window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches);
  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const LL = () => window.LifelineLight || null;

  /* ---------------------------------------------------------------- numbers, formatted exactly like the server */
  function fmt(el, v) {
    const dp = +el.dataset.dp || 0;
    return (el.dataset.prefix || "") + Number(v).toLocaleString("en-US", { minimumFractionDigits: dp, maximumFractionDigits: dp }) + (el.dataset.suffix || "");
  }
  /* Counters only (quotes, refusals, policies, commits): count once from 0 when first seen. A live refresh during the
     count stops it and shows the new value; later refreshes just swap the number. */
  function countUp(el, dur) {
    const to = parseFloat(el.dataset.count);
    if (!window.gsap || RM || !isFinite(to) || el.dataset.counted) return null;
    el.dataset.counted = "1";
    const o = { v: 0 };
    el.textContent = fmt(el, 0);
    el._tw = gsap.to(o, { v: to, duration: dur || 1.6, ease: "power3.out", onUpdate: () => { el.textContent = fmt(el, o.v); },
      onComplete: () => { el._tw = null; el.textContent = fmt(el, parseFloat(el.dataset.count)); } });
    return el._tw;
  }
  function setNum(el, v) {
    if (!el || v == null) return;
    if (el._tw) { el._tw.kill(); el._tw = null; }
    el.dataset.counted = "1";
    el.dataset.count = v;
    el.textContent = fmt(el, v);
  }

  /* ---------------------------------------------------------------- live book (no motion needed) */
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const usd = (raw) => (raw == null ? "—" : "$" + (raw / 1e6).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
  const shortA = (a) => (!a ? "—" : a.length <= 9 ? a : a.slice(0, 4) + "…" + a.slice(-4));
  const hhmm = (t) => (t ? new Date(t * 1000).toISOString().slice(11, 16) : "—");

  function feedRow(r) {   // mirrors pages._feed_row
    const kind = r.house ? "HOUSE" : r.replay ? "REPLAY" : "LIVE";
    let state, cls;
    if (r.quote_status === "refused") { state = "refused " + r.refusal_code; cls = "refuse"; }
    else if (r.verdict) { state = r.verdict + (r.verdict_code ? " " + r.verdict_code : ""); cls = { PAYOUT: "payout", REFUSE: "refuse", NO_EVENT: "noevent" }[r.verdict] || "delay"; }
    else if (r.policy_status) { state = r.policy_status; cls = "delay"; }
    else { state = r.quote_status || "—"; cls = "na"; }
    const id = r.policy_pda || r.quote_id;
    const tok = r.symbol || shortA(r.mint);
    return { id, sig: [tok, kind, r.cover_usdc, r.premium_usdc, state].join("|"), tok, kind, stub: !!r.stub, state, cls,
      cover: usd(r.cover_usdc), premium: usd(r.premium_usdc), t: hhmm(r.created_at), count: 1 };
  }
  function feedHtml(f) {
    return `<span class="mono t">${f.t}</span><span class="tokc"><a class="mono tok" href="/policy/${esc(f.id)}">${esc(f.tok)}</a>` +
      `<span class="tag k-${f.kind.toLowerCase()}">${f.kind.toLowerCase()}</span>${f.stub ? '<span class="tag k-stub">stub</span>' : ""}` +
      `${f.count > 1 ? `<span class="tag rep" title="${f.count} identical rows in a row">×${f.count}</span>` : ""}</span>` +
      `<span class="mono">${f.cover}</span><span class="mono">${f.premium}</span><span class="chip ${f.cls}">${esc(f.state)}</span>`;
  }
  function renderFeed(rows) {   // mirrors pages._group_feed: identical consecutive rows collapse into one "×N"
    const ul = $("#feed");
    if (!ul || !rows) return;
    const groups = [];
    for (const r of rows) {
      const f = feedRow(r);
      const last = groups[groups.length - 1];
      if (last && last.sig === f.sig) { last.count++; continue; }
      groups.push(f);
      if (groups.length > 8) break;
    }
    const have = new Set($$("li[data-id]", ul).map((li) => li.dataset.id));
    const frag = document.createDocumentFragment();
    const fresh = [];
    groups.slice(0, 8).forEach((f) => {
      const li = document.createElement("li");
      li.dataset.id = f.id;
      li.innerHTML = feedHtml(f);
      if (have.size && !have.has(f.id)) { li.classList.add("fresh"); fresh.push(li); }
      frag.appendChild(li);
    });
    ul.replaceChildren(frag);
    if (fresh.length && window.gsap && !RM) gsap.from(fresh, { y: -14, opacity: 0, duration: 0.6, stagger: 0.06, ease: "expo.out" });
  }
  function renderStats(s) {
    $$('[data-stat="signed"] .num').forEach((el) => setNum(el, Math.max(0, (s.quotes || 0) - (s.refusals || 0))));
    $$('[data-stat="refusals"] .num').forEach((el) => setNum(el, s.refusals));
    $$('[data-stat="policies"] .num').forEach((el) => setNum(el, s.policies));
    $$('[data-stat="commits"]').forEach((dd) => { setNum($(".num", dd), s.book.onchain); const sm = $("small", dd); if (sm) sm.textContent = "/ " + s.book.commits; });
  }
  async function refreshBook() {
    try {
      const [stats, book] = await Promise.all(["/v1/book/stats", "/v1/book?limit=60"].map((u) => fetch(u).then((r) => (r.ok ? r.json() : Promise.reject(r.status)))));
      renderStats(stats);
      renderFeed(book.rows);
      const u = $("#feed-upd");
      if (u) u.textContent = "updated " + new Date().toISOString().slice(11, 19) + " UTC";
    } catch (e) {
      const u = $("#feed-upd");
      if (u) u.textContent = "offline, retrying";
    }
  }

  /* ---------------------------------------------------------------- vault and bonds, read from the program */
  async function loadVault() {
    const card = $("#vault-card");
    if (!card) return;
    try {
      const st = await fetch("/web/api/vaults/state?tier=core").then((r) => (r.ok ? r.json() : Promise.reject(r.status)));
      const v = st && st.available && st.vault;
      if (!v) throw new Error("unavailable");
      const put = (k, html) => { const el = $(`[data-vault="${k}"]`, card); if (el) el.innerHTML = html; };
      put("total_assets", usd(v.total_assets));
      put("locked", usd(v.locked));
      put("share_price", (v.share_price_micro / 1e6).toFixed(6));
      put("util", (v.utilization_pct != null ? v.utilization_pct.toFixed(2) : "—") + "% of " + (v.max_utilization_bps / 100).toFixed(0) + "% max");
      const bar = $("#util-bar"), mx = $("#util-max");
      if (bar) bar.style.width = Math.min(100, v.utilization_pct || 0).toFixed(2) + "%";
      const pnl = st.pnl && st.pnl.total;
      const fin = $('[data-flow="in"]', card), fout = $('[data-flow="out"]', card);
      if (pnl && fin) { fin.textContent = usd(pnl.premiums_net); fin.title = "Premiums net of the protocol fee, live and REPLAY policies"; }
      if (pnl && fout) { fout.textContent = usd(pnl.payouts); fout.title = "Payouts of live and REPLAY policies"; }
      if (mx) mx.style.left = (v.max_utilization_bps / 100) + "%";
      const rd = $("#vault-read");
      if (rd) rd.textContent = st.cluster + " · read " + new Date(st.read_at * 1000).toISOString().slice(11, 16) + " UTC";
    } catch (e) {
      const rd = $("#vault-read");
      if (rd) rd.textContent = "vault not readable right now";
    }
  }
  async function loadBonds() {
    const st = $("#bond-state"), note = $("#bond-note");
    try {
      const b = await fetch("/web/api/bonds").then((r) => (r.ok ? r.json() : Promise.reject(r.status)));
      if (b.supported) {
        st.textContent = b.cluster + " · " + b.count + " bond" + (b.count === 1 ? "" : "s");
        note.textContent = b.count ? b.count + " creator bond" + (b.count === 1 ? " is" : "s are") + " posted on " + b.cluster + "." : "Bonds are live on " + b.cluster + "; none is posted yet.";
      } else {
        st.textContent = b.cluster + " · not live yet";
        note.textContent = "Not live on " + b.cluster + " yet: the deployed program is the P0 build. Bonds are built and tested, and switch on with the program upgrade; until then no policy is sold with a bond.";
      }
    } catch (e) {
      if (st) st.textContent = "status unavailable";
    }
  }

  /* ---------------------------------------------------------------- the light, per section */
  const SCENE = { hero: "hero", payout: "payout", settle: "proof", refuse: "refuse", quote: "quote", verify: "verify", book: "book", under: "vault", not: "calm", cta: "cta" };
  // the reading scrim darkens the left column; scenes whose crest sits left or centre thin it (their cards carry their own ground)
  const SCRIM = { hero: 1, payout: 1, settle: 0.6, refuse: 1, quote: 0.45, verify: 0.8, book: 0.45, under: 1, not: 0.9, cta: 0.4 };
  let curScene = null;
  function scene(name) {
    if (name === curScene) return;
    curScene = name;
    D.style.setProperty("--scrim", SCRIM[name] != null ? SCRIM[name] : 1);
    const l = LL();
    if (l && typeof l.setScene === "function") l.setScene(SCENE[name] || "default", { duration: 1600 });
  }
  // verdicts land on the cards only; the background light does not react, so it stays steady while scrolling
  function pulse() {}

  /* ---------------------------------------------------------------- helpers for the chart scenes */
  function lenAtX(path, x) {   // arc length where the path first reaches x (paths go left to right)
    const total = path.getTotalLength();
    let lo = 0, hi = total;
    for (let i = 0; i < 22; i++) { const mid = (lo + hi) / 2; if (path.getPointAtLength(mid).x < x) lo = mid; else hi = mid; }
    return { at: hi, total };
  }
  function prevX(svg, hitX) {   // x of the hourly close just before the trigger hour
    const d = (svg.querySelector(".line") || {}).getAttribute ? svg.querySelector(".line").getAttribute("d") : "";
    const xs = (d.match(/[ML]([\d.]+),/g) || []).map((s) => parseFloat(s.slice(1)));
    let p = xs[0] || 0;
    xs.forEach((x) => { if (x < hitX - 0.5) p = x; });
    return p;
  }

  function chartTimeline(card, opts) {
    const svg = $("svg.lchart", card);
    const tl = gsap.timeline({ paused: true, defaults: { ease: "power2.out" } });
    if (!svg) return tl;
    const line = $(".line", svg), area = $(".area", svg), hit = $(".hit", svg);
    const hitDot = hit && $(".hit-dot", hit);
    const hx = hitDot ? parseFloat(hitDot.getAttribute("cx")) : null;
    const L = lenAtX(line, hx != null ? prevX(svg, hx) + 0.5 : 1e9);
    const Lhit = hx != null ? lenAtX(line, hx - 0.01).at : L.total;
    // the frame (reference, trigger, axis) is there from the start; only the price line draws
    gsap.set(line, { strokeDasharray: L.total + 1, strokeDashoffset: L.total + 1 });
    gsap.set(area, { opacity: 0 });
    if (hit) gsap.set(hit, { opacity: 0, scale: 0.2, transformOrigin: "50% 50%" });
    tl.to(line, { strokeDashoffset: L.total + 1 - L.at, duration: opts.slow || 1.6, ease: "none" }, 0)
      .to(area, { opacity: 1, duration: 1.4 }, 0.2)
      .addLabel("crash")
      .to(line, { strokeDashoffset: L.total + 1 - Lhit, duration: 0.3, ease: "power2.in" }, "crash")
      .to(line, { strokeDashoffset: 0, duration: 0.4, ease: "none" }, "crash+=0.3");
    if (hit) tl.to(hit, { opacity: 1, scale: 1, duration: 0.4, ease: "back.out(2.5)" }, "crash+=0.25");
    return tl;
  }

  /* ---------------------------------------------------------------- motion */
  function motion() {
    const { gsap: G, ScrollTrigger: ST } = window;
    G.registerPlugin(ST);

    // smooth scroll, one clock
    let lenis = null;
    if (window.Lenis) {
      lenis = new window.Lenis({ lerp: 0.12, smoothWheel: true });
      lenis.on("scroll", ST.update);
      G.ticker.add((t) => lenis.raf(t * 1000));
      G.ticker.lagSmoothing(0);
      window.LifelineLanding = { lenis };   // for programmatic scrolling (lenis.scrollTo)
      document.addEventListener("click", (e) => {
        const a = e.target.closest && e.target.closest('a[href^="#"]');
        if (a && a.getAttribute("href").length > 1) { e.preventDefault(); lenis.scrollTo(a.getAttribute("href"), { offset: -64 }); }
      });
    }

    // header
    const head = $("#lhead");
    const headUpd = () => head && head.classList.toggle("scrolled", (window.scrollY || 0) > 24);   // also at the very bottom
    addEventListener("scroll", headUpd, { passive: true });
    headUpd();

    // first screen: the title lines rise, then the real verdicts and the quote assemble on the light, then the counters
    const heroEls = $$(".hero .hero-el");
    const tickets = $$("#tickets .ticket");
    G.set(heroEls, { opacity: 0, y: 18 });
    G.set(".hero-title .hl-i", { yPercent: 108 });
    G.set(".lhead > *", { opacity: 0, y: -10 });
    if (tickets.length) G.set(tickets, { opacity: 0, y: 26, rotateX: -18, transformPerspective: 900, transformOrigin: "50% 0%" });
    D.classList.remove("ll-pre");
    const intro = G.timeline({ delay: 0.1, defaults: { ease: "expo.out" } });
    intro.to(".lhead > *", { opacity: 1, y: 0, duration: 0.9, stagger: 0.08 }, 0)
      .to($(".pill-note"), { opacity: 1, y: 0, duration: 0.9 }, 0.05)
      .to(".hero-title .hl-i", { yPercent: 0, duration: 1.1, stagger: 0.12 }, 0.1)
      .to([".hero-lede", ".hero .hero-cta", ".hero-fine"].map((s) => $(s)).filter(Boolean), { opacity: 1, y: 0, duration: 1, stagger: 0.08 }, 0.45)
      .to($("#hero-proof"), { opacity: 1, y: 0, duration: 1 }, 0.7)
      .add(() => $$("#hero-proof .num").forEach((el) => countUp(el, 1.6)), 0.75);
    if (tickets.length) {
      intro.to(".tickets .tk-cg", { opacity: 1, duration: 0.6 }, 0.9);
      tickets.forEach((t, k) => {
        intro.to(t, { opacity: 1, y: 0, rotateX: 0, duration: 0.9 }, 0.8 + k * 0.32)
          .add(() => { t.classList.add("lit"); pulse(t.dataset.ticket === "QUOTE" ? "NO_EVENT" : t.dataset.ticket, $(".chip", t)); }, 0.95 + k * 0.32);
      });
    }

    // the first screen recedes as the story starts
    G.to(".hero-in", { yPercent: -10, opacity: 0.2, ease: "none", scrollTrigger: { trigger: ".hero", start: "top top", end: "bottom 25%", scrub: true } });

    // thin-film bands draw across between scenes
    $$(".film").forEach((f) => G.fromTo(f, { scaleX: 0 }, { scaleX: 1, ease: "none", scrollTrigger: { trigger: f, start: "top 98%", end: "top 60%", scrub: true } }));

    // section titles and their text: one short, time-based rise the first time they come near; nothing is masked or
    // left half-way, whatever the scroll speed
    $$(".reveal-title, .kicker, .sec-head .lede, .h3x").forEach((el) => {
      if (el.closest(".hero")) return;
      G.from(el, { opacity: 0, y: 22, duration: 0.7, ease: "expo.out", scrollTrigger: { trigger: el, start: "top 94%", once: true } });
    });

    // the light is one still stage for the whole landing: it never changes scene while you scroll, it only keeps
    // flowing in its random directions behind the content
    scene("hero");

    const mm = G.matchMedia();

    /* ---- 1 · crash -> PAYOUT: the chart is scrubbed; the verdict card is already there and lights up on PAYOUT */
    const payCard = $("#payout-card");
    if (payCard) {
      const steps = $$("#payout-steps li");
      const verdict = $("#payout-verdict");
      const drop = $(".drop", payCard);
      const setStep = (i) => steps.forEach((li, k) => li.classList.toggle("on", k === i));
      const build = () => {
        const tl = chartTimeline(payCard, { slow: 1.6 });
        if (drop) { G.set(drop, { opacity: 0.18 }); tl.to(drop, { opacity: 1, duration: 0.3 }, "crash+=0.25"); }
        G.set(verdict, { opacity: 0.4, filter: "saturate(0)" });
        tl.addLabel("verdict", "crash+=0.8")
          .to(verdict, { opacity: 1, filter: "saturate(1)", duration: 0.5, ease: "power2.out" }, "verdict")
          .to({}, { duration: 0.3 });
        return tl;
      };
      let fired = false;
      const onProgress = (tl) => {
        const t = tl.time(), c = tl.labels.crash, v = tl.labels.verdict;
        setStep(t < c ? 0 : t < v ? 1 : 2);
        verdict.classList.toggle("lit", t >= v);
        if (t >= v && !fired) { fired = true; pulse("PAYOUT", verdict); }
        if (t < v - 0.2) fired = false;
      };
      mm.add("(min-width: 901px)", () => {
        const tl = build();
        tl.eventCallback("onUpdate", () => onProgress(tl));
        ST.create({ trigger: $("#payout .pin"), start: "top top", end: "+=95%", pin: true, scrub: 0.6, animation: tl });
        return () => { tl.kill(); G.set([verdict, drop].filter(Boolean), { clearProps: "all" }); };
      });
      mm.add("(max-width: 900px)", () => {
        const tl = build();
        tl.eventCallback("onUpdate", () => onProgress(tl));
        ST.create({ trigger: payCard, start: "top 80%", once: true, onEnter: () => tl.timeScale(1.4).play() });
        return () => { tl.progress(1).kill(); };
      });
    }

    /* ---- 2 · Fair Settle rules: a short one-shot assembly (no rotation, small stagger) */
    const rules = $("#rules");
    if (rules) {
      const trg = $$(".rule", rules), checks = $$(".checks li", rules);
      G.from(trg, { y: 26, opacity: 0, duration: 0.7, ease: "expo.out", stagger: 0.06, scrollTrigger: { trigger: rules, start: "top 88%", once: true } });
      G.from(checks, { y: 30, opacity: 0, duration: 0.7, ease: "expo.out", stagger: 0.05, scrollTrigger: { trigger: $(".checks", rules) || rules, start: "top 92%", once: true } });
    }

    /* ---- 2b · REFUSE 201: verdict and named wallets are there, dimmed; the selling grows against the limit, then the
            verdict lights up */
    const refCard = $("#refuse-card");
    if (refCard) {
      const bars = $$(".bar i", refCard), limit = $(".limit", refCard);
      const group = $(".group", refCard);
      const verdict = $("#refuse-verdict"), named = $("#refuse-named");
      const build = () => {
        const tl = chartTimeline(refCard, { slow: 1.2 });
        G.set(bars, { scaleX: 0.04 });
        if (group) G.set(group, { opacity: 0.35 });
        G.set([verdict, named].filter(Boolean), { opacity: 0.4, filter: "saturate(0)" });
        tl.addLabel("sellers", 0.15)
          .to(bars, { scaleX: 1, duration: 0.9, ease: "power3.out", stagger: 0.06 }, "sellers")
          .to(group, { opacity: 1, duration: 0.4 }, "sellers+=0.6");
        if (limit) tl.fromTo(limit, { opacity: 0.4 }, { opacity: 1, duration: 0.3 }, "sellers+=0.5");
        tl.addLabel("verdict", Math.max(tl.labels.crash + 0.6, 1.3))
          .to([verdict, named].filter(Boolean), { opacity: 1, filter: "saturate(1)", duration: 0.5, stagger: 0.1 }, "verdict")
          .to({}, { duration: 0.3 });
        return tl;
      };
      let fired = false;
      const onProgress = (tl) => {
        const v = tl.labels.verdict;
        verdict.classList.toggle("lit", tl.time() >= v);
        if (tl.time() >= v && !fired) { fired = true; pulse("REFUSE", verdict); }
        if (tl.time() < v - 0.2) fired = false;
      };
      mm.add("(min-width: 901px)", () => {
        const tl = build();
        tl.eventCallback("onUpdate", () => onProgress(tl));
        ST.create({ trigger: $(".refuse-pin"), start: "top top", end: "+=95%", pin: true, scrub: 0.6, animation: tl });
        return () => { tl.kill(); G.set([verdict, named, group].filter(Boolean), { clearProps: "all" }); G.set(bars, { clearProps: "transform" }); };
      });
      mm.add("(max-width: 900px)", () => {
        const tl = build();
        tl.eventCallback("onUpdate", () => onProgress(tl));
        ST.create({ trigger: refCard, start: "top 82%", once: true, onEnter: () => tl.timeScale(1.4).play() });
        return () => { tl.progress(1).kill(); };
      });
    }

    /* ---- 3 · the price build assembles itself; the refusal is stamped */
    const q = $("#qcard");
    if (q) {
      const segs = $$(".pb-bar i", q), rows = $$(".pb-rows li", q);
      const tl = G.timeline({ paused: true, defaults: { ease: "expo.out" } });
      tl.from(segs, { scaleX: 0, transformOrigin: "0% 50%", duration: 0.55, stagger: 0.12, ease: "power3.out" }, 0)
        .from(rows, { opacity: 0.25, x: -8, duration: 0.5, stagger: 0.12 }, 0.05)
        .from($(".pb-note", q), { opacity: 0.25, duration: 0.5 }, 0.05 + rows.length * 0.12);
      ST.create({ trigger: q, start: "top 85%", once: true, onEnter: () => tl.play() });
    }
    const rc = $("#rcard");
    if (rc) {
      const tl = G.timeline({ paused: true, defaults: { ease: "expo.out" } });
      tl.from($(".r-name", rc), { scale: 1.25, duration: 0.6, ease: "back.out(1.6)", transformOrigin: "0% 50%" }, 0)
        .from($(".age-track i", rc), { scaleX: 0, duration: 1, ease: "power3.out" }, 0.15)
        .add(() => pulse("REFUSE", $(".r-name", rc)), 0.1);
      ST.create({ trigger: rc, start: "top 85%", once: true, onEnter: () => tl.play() });
    }

    /* ---- 4 · the terminal: the recorded output is already there, dimmed; the command types fast, then the lines light */
    const term = $("#term");
    if (term) {
      const typed = $(".typed", term), lines = $$(".ln:not(.cmd)", term);
      const text = typed ? typed.dataset.text || typed.textContent : "";
      G.set(lines, { opacity: 0.22 });
      ST.create({ trigger: term, start: "top 85%", once: true, onEnter: () => {
        const light = () => lines.forEach((ln, k) => G.to(ln, { opacity: 1, duration: 0.2, delay: 0.1 + k * 0.08,
          onStart: () => { if (ln.classList.contains("match")) pulse("NO_EVENT", ln); } }));
        if (!typed) return light();
        const caret = document.createElement("span");
        caret.className = "caret";
        typed.textContent = "";
        typed.after(caret);
        const per = Math.max(2, Math.ceil(text.length / 26));    // the whole command in ~0.7 s
        let i = 0;
        const tick = () => {
          i = Math.min(text.length, i + per);
          typed.textContent = text.slice(0, i);
          if (i < text.length) return setTimeout(tick, 26);
          setTimeout(() => { caret.remove(); light(); }, 120);
        };
        tick();
      } });
    }

    /* ---- 5 · book and calibration */
    $$("#counters > div").forEach((c) => {
      ST.create({ trigger: "#counters", start: "top 92%", once: true, onEnter: () => $$(".num", c).forEach((n) => countUp(n, 1.3)) });
    });
    const cal = $("#cal-card");
    if (cal) {
      const diag = $(".rel .diag", cal), pts = $$(".rel .pt", cal), wh = $$(".rel .whisk", cal), tag = $(".rel .tag", cal);
      const tl = G.timeline({ paused: true });
      if (diag) { const len = Math.hypot(diag.x2.baseVal.value - diag.x1.baseVal.value, diag.y2.baseVal.value - diag.y1.baseVal.value); G.set(diag, { strokeDasharray: len, strokeDashoffset: len }); tl.to(diag, { strokeDashoffset: 0, duration: 0.9, ease: "power2.inOut" }, 0); }
      tl.from(wh, { scaleY: 0, transformOrigin: "50% 50%", duration: 0.45, stagger: 0.08, ease: "power2.out" }, 0.3)
        .from(pts, { scale: 0, transformOrigin: "50% 50%", duration: 0.45, stagger: 0.08, ease: "back.out(2.4)" }, 0.35);
      if (tag) tl.from(tag, { opacity: 0, x: 8, duration: 0.4 }, 0.8);
      ST.create({ trigger: cal, start: "top 88%", once: true, onEnter: () => tl.play() });
    }

    /* ---- 6 · vault and bond cards */
    if ($(".tranche")) G.from(".tranche .tr", { opacity: 0, x: 24, duration: 0.7, stagger: 0.12, ease: "expo.out", scrollTrigger: { trigger: ".tranche", start: "top 92%", once: true } });

    // entering the app: the page steps back while the light blooms (entry.js / LifelineLight.expand)
    document.addEventListener("lifeline:entering", () => {
      if (lenis) lenis.stop();
      G.to("main, .lfoot, .lhead", { opacity: 0, scale: 0.985, duration: 0.6, ease: "power2.in", transformOrigin: "50% 40%" });
    });

    // triggers were created per feature, not in page order: let the pins push everything below them, then measure
    if (ST.sort) ST.sort();
    ST.refresh();
    // fonts change line breaks: measure again once they are in
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => ST.refresh());
  }

  function init() {
    setInterval(refreshBook, 20000);   // the first paint is already current (server-rendered)
    loadVault();
    loadBonds();
    if (RM || !window.gsap || !window.ScrollTrigger) {
      D.classList.remove("ll-pre");
      return;
    }
    try { motion(); } catch (e) {
      D.classList.remove("ll-pre");
      if (window.console) console.warn("landing motion off:", e && e.message ? e.message : e);
    }
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
