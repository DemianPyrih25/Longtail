/* Policy page: window countdown, wallet-signed claim for PAYOUT, and a light poll that reloads on a new verdict.
   My policy (/policy): the connected wallet's policies, filtered by buyer from the public book (/v1/book). */
(function () {
  "use strict";
  const L = window.LIFELINE, P = window.POLICY || {};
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
    if (!P.ident || !["ACTIVE", "DELAY", "PAYOUT"].includes(P.status)) return;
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

  /* ---------------------------------------------------------------- My policy: the wallet's own policies */
  const VCLS = { PAYOUT: "v-payout", NO_EVENT: "v-noevent", REFUSE: "v-refuse" };
  let mySeq = 0;
  async function myPolicies() {
    const list = $("my-list");
    if (!list) return;
    const esc = L.esc, pk = L.wallet, seq = ++mySeq;
    const demo = document.documentElement.getAttribute("data-entry-state") === "demo";
    if (!pk) {
      $("my-count").textContent = "";
      $("my-sub").textContent = "Policies bought by the connected wallet, read from the public book.";
      list.innerHTML = `<div class="empty">${demo
        ? `You are in the demo without a wallet, so there are no policies of your own. Open any policy from the list below, or paste an id above.`
        : `Connect the wallet you bought with to list its policies here.`}
        <div style="margin-top:14px;display:flex;gap:10px;flex-wrap:wrap"><button class="btn primary small" type="button" id="my-connect">Connect wallet</button>
        <a class="btn small" href="/protect">Protect a token</a></div></div>`;
      return;
    }
    $("my-sub").textContent = `Policies bought by ${L.short(pk)}, read from the latest 500 rows of the public book.`;
    list.innerHTML = `<div class="empty"><span class="spinner" style="display:inline-block;vertical-align:-2px;margin-right:8px"></span>Reading the public book…</div>`;
    try {
      const d = await L.api("/v1/book?limit=500");
      if (seq !== mySeq) return;
      const rows = (d.rows || []).filter((r) => r.buyer === pk && r.policy_status);
      $("my-count").textContent = `${rows.length} polic${rows.length === 1 ? "y" : "ies"}`;
      if (!rows.length) {
        list.innerHTML = `<div class="empty">No policies bought by ${esc(L.short(pk))} in the book yet.
          <div style="margin-top:14px"><a class="btn primary small" href="/protect">Protect a token →</a></div></div>`;
        return;
      }
      list.innerHTML = rows.map((r) => {
        const id = r.policy_pda || r.quote_id, name = r.symbol || L.short(r.mint, 5);
        const st = String(r.policy_status || "").toUpperCase();
        const verdict = r.verdict ? `<span class="chip ${VCLS[r.verdict] || ""}">${esc(r.verdict)}${r.verdict_code ? " " + esc(r.verdict_code) : ""}</span>` : `<span class="chip">${esc(st)}</span>`;
        return `<a class="row" href="/policy/${encodeURIComponent(id)}">
          <span class="tk"><span class="avatar">${esc(name.slice(0, 1).toUpperCase())}</span><span style="min-width:0"><b>${esc(name)}</b><small>${esc(L.short(id, 6))}${r.replay ? " · REPLAY" : ""}</small></span></span>
          <span class="num hide-m">${esc(L.usd(r.cover_usdc))} cover</span>
          <span class="mono dim hide-m" style="font-size:12px">${esc(L.utc(r.start_ts || r.created_at))}</span>
          <span>${verdict}</span>
          <span class="go" aria-hidden="true">→</span></a>`;
      }).join("");
    } catch (e) {
      if (seq !== mySeq) return;
      list.innerHTML = `<div class="empty">Could not read the public book (${esc(e.message)}). Paste a policy id above instead.</div>`;
    }
  }

  document.addEventListener("lifeline:wallet", myPolicies);
  document.addEventListener("click", (e) => {
    if (e.target.closest("#my-connect")) L.connect().catch((err) => L.toast(L.esc(err.message || err), "bad"));
  });

  document.addEventListener("DOMContentLoaded", () => {
    myPolicies();
    let lastEntry = document.documentElement.getAttribute("data-entry-state");
    if ($("my-list")) new MutationObserver(() => {
      const m = document.documentElement.getAttribute("data-entry-state");
      if (m !== lastEntry) { lastEntry = m; myPolicies(); }
    }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-entry-state"] });
    clock();
    focusEvidence();
    const btn = $("claim-btn");
    if (btn) btn.addEventListener("click", () => claim(btn));
    setTimeout(poll, 30000);
  });
})();
