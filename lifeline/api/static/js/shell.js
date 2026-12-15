/* Lifeline app shell: navigation dropdowns, the mobile menu panel, the wallet / demo state and the entry prompt.
   Loaded (deferred) by templates/base.html after common.js (window.LIFELINE: wallet) and entry.js (window.LifelineEntry,
   written by the landing page; optional here).

   Entry state lives on <html data-entry-state="out|demo|wallet">, set before first paint by the inline script in base.html:
   - "out":    not entered. The page still renders in full (deep links never block); a slim prompt offers
               "Connect wallet" and "Try the demo" and can be dismissed for the session.
   - "demo":   localStorage lifeline_entry = "demo". A "Demo · <cluster>" chip with an exit.
   - "wallet": entered with a wallet. A connected wallet always counts as entered, whatever the stored value.
   Arrival: when the landing's entry transition hands over, lightflow.js fades its pearl veil back and fires
   "lifeline:arrive"; the bar (held by html.arrive-wait) then slides in and its crest flares (html.arriving). Without the
   light module, entry.js's flag gives html.arriving.arrive-own: the shell's own light recedes into the bar.
   No network calls, no numbers: this file only reflects state the page already has. */
(function () {
  "use strict";
  const KEY = "lifeline_entry";
  const DISMISS = "lifeline_prompt_dismissed";
  const d = document.documentElement;
  const L = (window.LIFELINE = window.LIFELINE || {});
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const store = (s) => { try { return window[s]; } catch (e) { return null; } };
  const get = (s, k) => { try { const st = store(s); return st ? st.getItem(k) : null; } catch (e) { return null; } };
  const set = (s, k, v) => { try { const st = store(s); if (st) (v == null ? st.removeItem(k) : st.setItem(k, v)); } catch (e) { /* private mode */ } };
  const RM = !!(window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches);
  const mobileMQ = window.matchMedia ? matchMedia("(max-width: 960px)") : { matches: false, addEventListener() {} };
  const fine = !!(window.matchMedia && matchMedia("(hover: hover) and (pointer: fine)").matches);

  /* ------------------------------------------------------------------ entry state */
  function stored() { const m = get("localStorage", KEY); return m === "demo" || m === "wallet" ? m : null; }
  function render() {
    const mode = L.wallet ? "wallet" : stored() || "out";
    d.setAttribute("data-entry-state", mode);
    const btn = $("#wallet-btn");
    if (btn) btn.title = L.wallet ? "Connected: " + L.wallet + " (click to disconnect)" : "Connect a Solana wallet (Phantom, set to " + (L.cluster || "devnet") + ")";
  }

  /* Enter from inside the app. entry.js (landing) owns the transition: the light blooms from the clicked control and the
     browser comes back to THIS page (href = the current URL), so a deep link stays where it is and plays the arrival.
     Without entry.js the same state is written here and the bar's crest flares in place. */
  async function enter(mode, from) {
    const E = window.LifelineEntry;
    if (E && typeof E.enter === "function") {
      set("sessionStorage", DISMISS, null);
      await E.enter(mode, { from, href: location.pathname + location.search + location.hash });
      render();
      return;
    }
    if (mode === "wallet") {
      let pk = null;
      try { pk = L.connect ? await L.connect() : null; } catch (e) { L.toast && L.toast(L.esc ? L.esc(e && e.message ? e.message : e) : "Wallet error", "bad"); }
      if (!pk) return;
    }
    if (mode === "wallet" && !L.wallet) { render(); return; }      // the wallet did not connect: stay "out"
    set("localStorage", KEY, mode === "wallet" ? "wallet" : "demo");
    settle();
  }

  /* the prompt folds away and the bar takes the light */
  function settle() {
    const bar = $("#entry-bar");
    const wasOut = d.getAttribute("data-entry-state") === "out" && !d.classList.contains("entry-dismissed");
    if (bar && wasOut && !RM && bar.offsetHeight) {
      bar.style.height = bar.offsetHeight + "px";
      bar.classList.add("leaving");
      requestAnimationFrame(() => { bar.style.height = "0px"; });
      setTimeout(() => { bar.classList.remove("leaving"); bar.style.height = ""; }, 520);
      flare();
    }
    render();
  }
  function flare() {
    if (RM) return;
    const c = $(".appbar-crest");
    if (!c) return;
    c.classList.remove("flare"); void c.offsetWidth; c.classList.add("flare");
    setTimeout(() => c.classList.remove("flare"), 1700);
  }

  function exitDemo() {
    set("localStorage", KEY, null);
    set("sessionStorage", DISMISS, null);
    d.classList.remove("entry-dismissed");
    closeMobile();
    render();
    L.toast && L.toast("Demo closed. You can connect a wallet or try the demo again at any time.", "", 4000);
    const b = $("#entry-bar [data-enter='demo']");
    if (b) b.focus({ preventScroll: true });
  }

  /* ------------------------------------------------------------------ dropdowns (disclosure pattern) */
  const groups = $$("[data-nav-group]").map((g) => ({ g, btn: $(".nav-trigger", g), menu: $(".nav-menu", g), t: 0 }));
  function open(G, focusFirst) {
    groups.forEach((o) => { if (o !== G) close(o); });
    G.g.classList.add("open");
    G.btn.setAttribute("aria-expanded", "true");
    if (focusFirst) { const a = $("a", G.menu); a && a.focus(); }
  }
  function close(G, refocus) {
    if (!G.g.classList.contains("open")) return;
    G.g.classList.remove("open");
    G.btn.setAttribute("aria-expanded", "false");
    if (refocus) G.btn.focus();
  }
  groups.forEach((G) => {
    if (!G.btn || !G.menu) return;
    G.btn.addEventListener("click", () => {
      if (mobileMQ.matches) return;
      G.g.classList.contains("open") ? close(G) : open(G);
    });
    G.btn.addEventListener("keydown", (e) => {
      if (mobileMQ.matches) return;
      if (e.key === "ArrowDown") { e.preventDefault(); open(G, true); }
    });
    G.menu.addEventListener("keydown", (e) => {
      const items = $$("a", G.menu), i = items.indexOf(document.activeElement);
      if (e.key === "ArrowDown") { e.preventDefault(); items[(i + 1) % items.length].focus(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); if (i <= 0) G.btn.focus(); else items[i - 1].focus(); }
      else if (e.key === "Home") { e.preventDefault(); items[0].focus(); }
      else if (e.key === "End") { e.preventDefault(); items[items.length - 1].focus(); }
    });
    G.g.addEventListener("focusout", (e) => { if (!mobileMQ.matches && !G.g.contains(e.relatedTarget)) close(G); });
    if (fine) {
      G.g.addEventListener("pointerenter", (e) => { if (e.pointerType !== "mouse" || mobileMQ.matches) return; clearTimeout(G.t); G.t = setTimeout(() => open(G), 90); });
      G.g.addEventListener("pointerleave", (e) => { if (e.pointerType !== "mouse" || mobileMQ.matches) return; clearTimeout(G.t); G.t = setTimeout(() => { if (!G.g.contains(document.activeElement)) close(G); }, 220); });
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const G = groups.find((o) => o.g.classList.contains("open"));
    if (G) { close(G, G.g.contains(document.activeElement)); return; }
    if (d.classList.contains("menu-open")) { closeMobile(); const t = $("#nav-toggle"); t && t.focus(); }
  });
  document.addEventListener("pointerdown", (e) => {
    groups.forEach((G) => { if (!G.g.contains(e.target)) close(G); });
    const bar = $("#appbar");
    if (d.classList.contains("menu-open") && bar && !bar.contains(e.target)) closeMobile();
  });

  /* ------------------------------------------------------------------ mobile menu panel (<= 960 px) */
  const toggle = $("#nav-toggle");
  function closeMobile() {
    if (!d.classList.contains("menu-open")) return;
    d.classList.remove("menu-open");
    if (toggle) { toggle.setAttribute("aria-expanded", "false"); toggle.setAttribute("aria-label", "Open menu"); }
  }
  if (toggle) toggle.addEventListener("click", () => {
    const on = !d.classList.contains("menu-open");
    d.classList.toggle("menu-open", on);
    toggle.setAttribute("aria-expanded", String(on));
    toggle.setAttribute("aria-label", on ? "Close menu" : "Open menu");
    if (on) { const a = $("#nav-panel a"); a && a.focus({ preventScroll: true }); }
  });
  mobileMQ.addEventListener && mobileMQ.addEventListener("change", () => { closeMobile(); groups.forEach((G) => close(G)); });

  /* ------------------------------------------------------------------ wiring */
  document.addEventListener("click", (e) => {
    const en = e.target.closest("[data-enter]");
    if (en) { e.preventDefault(); closeMobile(); enter(en.getAttribute("data-enter"), en); return; }
    if (e.target.closest("[data-demo-exit]")) { e.preventDefault(); exitDemo(); return; }
    if (e.target.closest("#entry-dismiss")) {
      set("sessionStorage", DISMISS, "1");
      const bar = $("#entry-bar");
      if (bar && !RM) { bar.style.height = bar.offsetHeight + "px"; bar.classList.add("leaving"); requestAnimationFrame(() => { bar.style.height = "0px"; }); setTimeout(() => { d.classList.add("entry-dismissed"); bar.classList.remove("leaving"); bar.style.height = ""; }, 520); }
      else d.classList.add("entry-dismissed");
    }
  });
  document.addEventListener("lifeline:wallet", (e) => {
    const was = d.getAttribute("data-entry-state");
    if (e.detail && !stored()) set("localStorage", KEY, "wallet");
    if (e.detail && was === "out") settle(); else render();
  });
  /* another tab entered or exited */
  addEventListener("storage", (e) => { if (e.key === KEY) render(); });

  /* scrolled state for the bar (hairline + glass) */
  const appbar = $("#appbar");
  if (appbar) {
    let ticking = false;
    const upd = () => { ticking = false; appbar.classList.toggle("scrolled", scrollY > 4); };
    addEventListener("scroll", () => { if (!ticking) { ticking = true; requestAnimationFrame(upd); } }, { passive: true });
    upd();
  }

  /* arrival from the landing entry transition (classes set in base.html <head>) */
  function arrive() {
    if (!d.classList.contains("arrive-wait") && !d.classList.contains("arriving")) return;
    d.classList.remove("arrive-wait");
    d.classList.add("arriving");
    flare();
    setTimeout(() => d.classList.remove("arriving", "arrive-own"), 1900);   // nothing stays transformed
  }
  document.addEventListener("lifeline:arrive", arrive);
  if (d.classList.contains("arriving") || d.classList.contains("ll-arriving") || d.classList.contains("ll-arrived")) arrive();
  else if (d.classList.contains("arrive-wait")) setTimeout(arrive, 2500);  // the light never arrived: show the bar anyway

  render();
  L.shell = { enter, exitDemo, render };
})();
