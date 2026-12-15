/* Lifeline entry: how a visitor goes from the landing into the app (and how the app shell re-enters).

     window.LifelineEntry.enter(mode, {from, href})   mode "wallet" | "demo"; returns a Promise<boolean>
     window.LifelineEntry.mode()                       "wallet" | "demo" | null (localStorage lifeline_entry)
     window.LifelineEntry.leave()                      forget the entry (back to the landing state)

   "wallet": connects Phantom (or any injected Solana wallet) through common.js (window.LIFELINE.connect); if the
   visitor has no wallet or declines, nothing else happens and they stay where they are.
   "demo":   no wallet; the app runs on the program's cluster (devnet) with test USDC.
   Then the transition plays and the browser goes to `href` (default /protect):
   - with the Pearl light loaded (window.LifelineLight.expand, static/motion/lightflow.js) the light blooms from the
     clicked control and the next page plays its arrival;
   - otherwise a short pearl veil grows from the control (Web Animations, no library);
   - prefers-reduced-motion: no animation, straight there.
   Any element with data-entry="wallet" | "demo" is wired automatically; its href (if any) is the destination, so the
   links still work without JavaScript. Sets sessionStorage lifeline_entered_at for the shell's first-arrival motion. */
(function () {
  "use strict";
  if (window.LifelineEntry) return;

  const KEY = "lifeline_entry";
  const RM = () => !!(window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches);
  const store = {
    get(k, s) { try { return (s ? sessionStorage : localStorage).getItem(k); } catch (e) { return null; } },
    set(k, v, s) { try { (s ? sessionStorage : localStorage).setItem(k, v); } catch (e) { /* private mode */ } },
    del(k) { try { localStorage.removeItem(k); } catch (e) { /* private mode */ } },
  };
  let busy = false;

  function origin(from) {
    if (from && from.getBoundingClientRect) { const r = from.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; }
    if (from && isFinite(from.x)) return { x: +from.x, y: +from.y };
    return { x: innerWidth / 2, y: innerHeight / 2 };
  }

  /* Fallback veil when the light module is not on the page: a pearl disc grows from the control, then the ground. */
  function veil(from) {
    const o = origin(from);
    const v = document.createElement("div");
    v.setAttribute("aria-hidden", "true");
    v.style.cssText = "position:fixed;inset:0;z-index:2147483000;pointer-events:all;" +
      "background:radial-gradient(circle at " + o.x + "px " + o.y + "px,#98938A 0,#8A8681 8%,#605D54 22%,#4F463D 34%,#2A201E 50%,#141416 72%);";
    document.body.appendChild(v);
    const R = Math.hypot(Math.max(o.x, innerWidth - o.x), Math.max(o.y, innerHeight - o.y)) + 40;
    const at = " at " + o.x.toFixed(0) + "px " + o.y.toFixed(0) + "px)";
    if (!v.animate) return Promise.resolve();
    return v.animate([{ clipPath: "circle(0px" + at }, { clipPath: "circle(" + R.toFixed(0) + "px" + at }],
      { duration: 850, easing: "cubic-bezier(.6,0,.25,1)", fill: "forwards" }).finished.catch(() => {});
  }

  function go(href) { location.assign(href); }

  function play(from, href) {
    if (RM()) { go(href); return Promise.resolve(); }
    const LL = window.LifelineLight;
    document.dispatchEvent(new CustomEvent("lifeline:entering", { detail: { href } }));
    if (LL && typeof LL.expand === "function") {
      // the light navigates when its bloom is done; the timer is only a safety net if it never finishes
      const safety = new Promise((res) => setTimeout(res, 2600)).then(() => go(href));
      return Promise.race([Promise.resolve(LL.expand({ from, href })), safety]);
    }
    return veil(from).then(() => go(href));
  }

  /* "Opening Phantom…" on the clicked control while the wallet asks; restored if the visitor declines. */
  function pending(el, on) {
    if (!el || !el.classList) return;
    if (on) {
      if (el.dataset.label == null) el.dataset.label = el.innerHTML;
      el.classList.add("is-pending");
      el.setAttribute("aria-busy", "true");
      el.innerHTML = '<span class="dot" aria-hidden="true"></span>Opening the wallet… set it to ' + ((window.LIFELINE || {}).cluster || "devnet");
    } else if (el.dataset.label != null) {
      el.innerHTML = el.dataset.label;
      delete el.dataset.label;
      el.classList.remove("is-pending");
      el.removeAttribute("aria-busy");
    }
  }

  async function enter(mode, opts) {
    opts = opts || {};
    const href = opts.href || "/protect";
    if (busy) return false;
    busy = true;
    try {
      if (mode === "wallet") {
        const L = window.LIFELINE || {};
        if (typeof L.connect !== "function") throw new Error("wallet code not loaded");
        const hasProvider = typeof L.provider === "function" ? !!L.provider() : true;
        if (!L.wallet && hasProvider) pending(opts.from, true);
        let pk;
        try { pk = L.wallet || (await L.connect()); } finally { pending(opts.from, false); }
        if (!pk) { busy = false; return false; }      // no wallet installed: common.js already said how to get one
        store.set(KEY, "wallet");
      } else {
        store.set(KEY, "demo");
      }
      store.set("lifeline_entered_at", String(Date.now()), true);
      await play(opts.from, href);
      return true;
    } catch (e) {
      busy = false;
      const L = window.LIFELINE || {};
      const msg = String((e && (e.message || e)) || "could not connect");
      const declined = /reject|declin|denied|cancel|closed/i.test(msg) || (e && e.code === 4001);
      const text = declined
        ? "The wallet did not connect, so nothing was shared. Try again, or look around with the demo first (" + ((L.cluster) || "devnet") + ", test USDC)."
        : "Wallet: " + (L.esc ? L.esc(msg) : msg);
      if (L.toast) L.toast(text, declined ? "" : "bad", 6000);
      return false;
    }
  }

  window.LifelineEntry = {
    enter,
    mode: () => store.get(KEY),
    leave() { store.del(KEY); },
  };

  document.addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest("[data-entry]");
    if (!b || e.defaultPrevented || e.button > 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    enter(b.getAttribute("data-entry"), { from: b, href: b.getAttribute("data-href") || b.getAttribute("href") || "/protect" });
  });
})();
