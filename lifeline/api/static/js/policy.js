/* Policy page: window countdown, wallet-signed claim for PAYOUT, and a light poll that reloads on a new verdict. */
(function () {
  "use strict";
  const L = window.LIFELINE, P = window.POLICY;
  const $ = (id) => document.getElementById(id);

  function clock() {
    const el = $("clock");
    if (!el) return;
    const end = +el.dataset.end, start = +el.dataset.start;
    const tick = () => {
      const now = Date.now() / 1000, left = Math.max(0, Math.floor(end - now));
      const h = Math.floor(left / 3600), m = Math.floor((left % 3600) / 60), s = left % 60;
      $("clock-t").textContent = `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
      const frac = Math.min(1, Math.max(0, (now - start) / Math.max(1, end - start)));
      $("clock-arc").style.strokeDashoffset = String(578 * frac);
      const head = $("clock-head"), ang = 2 * Math.PI * (1 - frac);
      if (head) { head.setAttribute("cx", (100 + 92 * Math.cos(ang)).toFixed(2)); head.setAttribute("cy", (100 + 92 * Math.sin(ang)).toFixed(2)); }
      if (!left) $("clock-s").textContent = "window closed · settling (lookahead 15 min)";
    };
    tick();
    setInterval(tick, 1000);
  }

  async function claim(btn) {
    const buyer = btn.dataset.buyer;
    try {
      if (!L.wallet) await L.connect();
      if (!L.wallet) return;
      if (L.wallet !== buyer) { L.toast(`Connect the buyer wallet ${L.esc(L.short(buyer))} to claim (connected: ${L.esc(L.short(L.wallet))}).`, "bad", 9000); return; }
      btn.disabled = true; btn.classList.add("busy");
      btn.innerHTML = `<span class="spinner"></span> Building the claim…`;
      const d = await L.api(`/v1/policies/${encodeURIComponent(btn.dataset.ident)}/claim-tx`);
      btn.innerHTML = `<span class="spinner"></span> Waiting for signature…`;
      const sig = await L.signAndRelay(d.transaction, (s) => { if (s === "send") btn.innerHTML = `<span class="spinner"></span> Confirming onchain…`; });
      L.toast(`Claimed. <a href="${L.explorerTx(sig)}" target="_blank" rel="noopener">claim tx ${L.esc(L.short(sig, 6))}</a>`, "good", 12000);
      btn.innerHTML = "Claimed · the settler loop will mark the policy CLAIMED";
    } catch (e) {
      L.toast(`Claim failed: ${L.esc(e.message || e)}`, "bad", 12000);
      btn.disabled = false; btn.classList.remove("busy");
      btn.innerHTML = "Try the claim again";
    }
  }

  async function poll() {
    if (!["ACTIVE", "DELAY", "PAYOUT"].includes(P.status)) return;
    try {
      const pv = await L.api(`/v1/policies/${encodeURIComponent(P.ident)}`);
      const pol = pv.policy || {};
      const nv = (pv.verdicts || []).length;
      if (pol.status && (pol.verdict !== P.verdict || nv !== (window.__nv ?? nv) || (P.status === "PAYOUT" && pol.status === "claimed"))) {
        window.location.reload();
        return;
      }
      window.__nv = nv;
    } catch (e) { /* offline: try again later */ }
    setTimeout(poll, 30000);
  }

  /* On narrow screens the price chart scrolls sideways; open it on the trigger episode (mark + callout), not the left edge. */
  function focusEvidence() {
    document.querySelectorAll(".chart-scroll").forEach((box) => {
      if (box.scrollWidth <= box.clientWidth + 1) return;
      const marks = box.querySelectorAll(".ep-mark");
      if (!marks.length) return;
      const br = box.getBoundingClientRect();
      let lo = Infinity, hi = -Infinity;
      marks.forEach((m) => { const r = m.getBoundingClientRect(); lo = Math.min(lo, r.left); hi = Math.max(hi, r.right); });
      const mid = box.scrollLeft + (lo + hi) / 2 - br.left;
      box.scrollLeft = Math.max(0, Math.min(box.scrollWidth - box.clientWidth, mid - box.clientWidth / 2));
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    clock();
    focusEvidence();
    const btn = $("claim-btn");
    if (btn) btn.addEventListener("click", () => claim(btn));
    setTimeout(poll, 30000);
  });
})();
