/* Protect page: wallet tokens -> signed quote (premium, reasons, refusals, 90 s expiry with auto re-quote) ->
   wallet signs the backend-built buy transaction -> relay -> confirm -> policy page. */
(function () {
  "use strict";
  const L = window.LIFELINE, P = window.PROTECT;
  const $ = (id) => document.getElementById(id);
  const esc = L.esc;
  const MAX_AUTO_REQUOTES = 10;
  const state = { mint: null, quote: null, timer: null, skew: 0, busy: false, autoCount: 0, reqSeq: 0, tokens: [] };

  function buyer() { return L.wallet || ($("preview-input").value || "").trim() || null; }
  function setStep(n) {
    document.querySelectorAll("#steps .step").forEach((el) => {
      const k = +el.dataset.step;
      el.classList.toggle("done", k < n);
      el.classList.toggle("on", k === n);
    });
  }
  function show(which) { ["q-empty", "q-loading", "q-refused", "q-ok"].forEach((id) => $(id).classList.toggle("hidden", id !== which)); }
  function coverRaw() { return Math.round(Number($("cover").value) * 1e6); }
  function paintSlider() {
    const el = $("cover"), f = ((el.value - el.min) / (el.max - el.min)) * 100;
    el.style.setProperty("--fill", f + "%");
    $("cover-val").textContent = L.usd(coverRaw());
  }
  function symbolOf(mint, q) {
    const t = state.tokens.find((x) => x.mint === mint);
    return (q && q.symbol) || (t && t.symbol) || null;
  }

  /* ---------------------------------------------------------------- wallet tokens */
  async function loadTokens(owner) {
    const list = $("tok-list");
    $("tok-title").textContent = "Tokens in " + L.short(owner);
    list.innerHTML = `<div class="empty"><span class="spinner" style="display:inline-block;vertical-align:-2px;margin-right:8px"></span>Reading balances from mainnet RPC…</div>`;
    try {
      const d = await L.api("/web/api/wallet-tokens?owner=" + encodeURIComponent(owner));
      state.tokens = d.tokens;
      $("tok-count").textContent = `${d.count} token${d.count === 1 ? "" : "s"} · mainnet`;
      if (!d.tokens.length) { list.innerHTML = `<div class="empty">This wallet holds no SPL tokens on mainnet. Paste any mint above to see a price (demo cover up to 250 USDC is allowed on ${esc(L.cluster)} without holdings).</div>`; return; }
      list.innerHTML = d.tokens.map((t) => {
        const name = t.symbol || L.short(t.mint, 5);
        const lq = t.last_quote;
        let st = `<span class="chip na">not quoted</span>`;
        if (lq && lq.status === "refused") {
          const c = P.codes[lq.refusal_code] || {};
          st = `<span class="chip v-refuse" title="${esc(c.text || "")}">${esc(lq.refusal_code)}</span>`;
        } else if (lq) st = `<span class="chip good">${esc(lq.status)}</span>`;
        const amt = t.amount >= 1e6 ? (t.amount / 1e6).toFixed(2) + "M" : t.amount >= 1e3 ? (t.amount / 1e3).toFixed(1) + "k" : t.amount.toLocaleString("en-US", { maximumFractionDigits: 2 });
        return `<div class="tok" data-mint="${esc(t.mint)}" role="button" tabindex="0">
          <div class="who"><span class="avatar">${esc(name.slice(0, 1).toUpperCase())}</span>
            <div style="min-width:0"><div class="nm">${esc(name)}</div><div class="sub">${esc(L.short(t.mint, 6))}</div></div></div>
          <div class="amt">${esc(amt)}</div><div class="st">${st}</div></div>`;
      }).join("");
      markSelected();
    } catch (e) {
      list.innerHTML = `<div class="empty">Could not read the wallet's tokens (${esc(e.message)}). Paste a mint above instead.</div>`;
    }
  }
  function markSelected() { document.querySelectorAll(".tok").forEach((el) => el.classList.toggle("sel", el.dataset.mint === state.mint)); }

  /* ---------------------------------------------------------------- quote */
  async function requestQuote(mint, { auto = false } = {}) {
    const who = buyer();
    if (!mint) return;
    if (!who) {
      if (L.provider()) { try { await L.connect(); } catch (e) { L.toast(esc(e.message || e), "bad"); return; } }
      else { $("preview-box").classList.remove("hidden"); $("preview-input").focus(); L.toast("Connect a wallet, or enter an address to price for.", ""); return; }
    }
    state.mint = mint;
    markSelected();
    if (!auto) state.autoCount = 0;
    const seq = ++state.reqSeq;
    if (!state.quote || state.quote.mint !== mint) show("q-loading");
    setStep(2);
    try {
      const res = await L.api("/v1/quotes", { body: { mint, buyer: buyer(), cover_usdc: coverRaw() } });
      if (seq !== state.reqSeq) return;   // a newer request superseded this one
      state.skew = res.ok ? res.quote.issued_at - Math.floor(Date.now() / 1000) : 0;
      res.ok ? renderQuote(res) : renderRefusal(res, mint);
    } catch (e) {
      if (seq !== state.reqSeq) return;
      renderError(e, mint);
    }
  }

  function renderError(e, mint) {
    state.quote = null; clearInterval(state.timer);
    $("q-refused").innerHTML = `<div class="refusal"><span class="chip delay">ERROR · HTTP ${esc(e.status || "?")}</span>
      <h3>The quote could not be made.</h3><p class="muted" style="margin:0">${esc(e.message)}</p>
      <div><button class="btn" type="button" data-retry="${esc(mint)}">Try again</button></div></div>`;
    show("q-refused");
  }

  function renderRefusal(res, mint) {
    state.quote = null; clearInterval(state.timer);
    const r = res.refusal || {}, facts = (res.breakdown && res.breakdown.facts) || {};
    const sym = facts.symbol || symbolOf(mint) || L.short(mint, 5);
    const factRows = Object.entries(facts).filter(([k]) => k !== "symbol").map(([k, v]) =>
      `<div><span class="muted">${esc(k.replace(/_/g, " "))}</span><span class="v">${esc(typeof v === "object" ? JSON.stringify(v) : v)}</span></div>`).join("");
    const head = r.code === 1001 ? `We can't price ${esc(sym)} yet.` : r.code >= 4000 && r.code < 5000 ? `No cover available for ${esc(sym)} right now.` : `We won't cover ${esc(sym)}.`;
    $("q-refused").innerHTML = `
      <div class="q-head"><div style="min-width:0"><div class="q-title"><span class="avatar">${esc(sym.slice(0, 1).toUpperCase())}</span><h3>${esc(sym)}</h3>
        <span class="chip v-refuse">REFUSED · ${esc(r.code)} ${esc(r.name || "")}</span></div>
        <div class="q-meta">mint ${esc(mint)}</div></div></div>
      <div class="refusal">
        <h3>${head}</h3>
        <p class="muted" style="margin:0;font-size:15px;line-height:1.65;max-width:640px">${esc(r.text || "")}</p>
        ${factRows ? `<div class="facts">${factRows}</div>` : ""}
        <div class="facts"><div><span class="muted">Refusal code</span><span class="v">${esc(r.code)} · ${esc(r.name || "")}</span></div>
          ${((P.codes[r.code] || {}).text || "") !== (r.text || "") ? `<div><span class="muted">Rule</span><span class="v" style="font-family:var(--sans);text-align:right">${esc((P.codes[r.code] || {}).text || "")}</span></div>` : ""}
          <div><span class="muted">Kind</span><span class="v">quote refusal · offchain · no signature</span></div>
          <div><span class="muted">Published</span><span class="v"><a href="/policy/${esc(res.quote_id)}">${esc(L.short(res.quote_id, 8))}</a> · public book</span></div></div>
        <div style="display:flex;gap:14px;align-items:center;flex-wrap:wrap">
          <button class="btn" type="button" id="pick-another">← Pick another token</button>
          <span class="dim" style="font-size:12px">Deterministic: the same inputs give the same refusal. No premium, no signature.</span></div>
      </div>`;
    show("q-refused");
    $("reasons-section").classList.add("hidden");
    setStep(2);
  }

  function factorRows(b) {
    /* group the model's factors the way the design reads: base, loads, live signals (one row), fee */
    const fs = b.factors || [], out = [];
    for (const f of fs) if (["base", "adverse", "capital"].includes(f.key)) out.push(f);
    const sig = fs.filter((f) => f.key.startsWith("signal."));
    if (sig.length) {
      const fired = sig.filter((f) => /^x/.test(f.effect) && f.effect !== "x1.00").length;
      out.push({ key: "signals", label: "Live signals", value: `${fired} of ${sig.length} raise the price`,
        effect: b.signal_multiplier ? "×" + Number(b.signal_multiplier).toFixed(2) : "×1.00" });
    }
    for (const f of fs) if (f.key === "fee") out.push(f);
    return out;
  }

  function renderQuote(res) {
    const q = res.quote, b = res.breakdown || {};
    state.quote = Object.assign({}, q, { quote_id: res.quote_id, transaction: res.transaction, transaction_error: res.transaction_error, policy_pda: res.policy_pda });
    const sym = symbolOf(q.mint, q) || L.short(q.mint, 5);
    $("q-avatar").textContent = sym.slice(0, 1).toUpperCase();
    $("q-sym").textContent = sym;
    $("q-state").textContent = res.stub ? "QUOTED · STUB" : "QUOTED";
    $("q-meta").textContent = `mint ${q.mint} · ${q.tier} vault · model ${q.model_version}`;
    const chips = [];
    if (b.cell) chips.push(["Cell", b.cell]);
    chips.push(["P(event 24h)", L.pct(q.hazard)]);
    if (q.hazard_upper) chips.push(["95% upper", L.pct(q.hazard_upper)]);
    if (b.signal_multiplier) chips.push(["Signals", "×" + Number(b.signal_multiplier).toFixed(2)]);
    $("q-chips").innerHTML = chips.map(([k, v]) => `<span class="stat-chip">${esc(k)}<b>${esc(v)}</b></span>`).join("");
    $("premium").textContent = L.usd(q.premium_usdc);
    $("premium-rate").textContent = `${((q.premium_usdc / q.cover_usdc) * 100).toFixed(2)}% of ${L.usd(q.cover_usdc)} cover · paid once in USDC`;
    $("bd-title").textContent = `Why ${L.usd(q.premium_usdc)}`;
    const fs = factorRows(b);
    $("bd-rows").innerHTML = fs.map((f) => `<div class="bd-row"><span class="l"><i></i><span>${esc(f.label)}</span><small>${esc(f.value)}</small></span><span class="v">${esc(f.effect)}</span></div>`).join("")
      + ((b.factors || []).filter((f) => f.key === "floor" || f.key === "holdings").map((f) => `<div class="bd-row"><span class="l"><i style="background:transparent;border:1px solid rgba(236,234,230,.4)"></i><span>${esc(f.label)}</span><small>${esc(f.value)}</small></span><span class="v dim">${esc(f.effect)}</span></div>`).join(""));
    const w = { base: 5, adverse: 2.5, capital: 1, signals: 1.6, fee: 0.8 };
    $("bd-bar").innerHTML = fs.map((f) => `<span style="flex:${w[f.key] || 0.8}"></span>`).join("");
    $("bd-total").textContent = L.usd(q.premium_usdc);
    $("q-id").textContent = `quote ${L.short(res.quote_id, 6)} · test USDC · ${L.cluster}`;
    // reasons section
    $("reasons-title").textContent = `Why ${sym} costs ${L.usd(q.premium_usdc)}, in plain words`;
    $("reasons-model").textContent = `model v${q.model_version} · deterministic`;
    $("reasons").innerHTML = (b.factors || []).map((f) => `<div class="r"><div class="n">${esc(f.label)}<small>${esc(f.value)}</small></div>
      <div class="t">${esc(f.text)}</div><div class="e ${/^\+|^x1\.[1-9]|^x[2-9]/.test(f.effect) ? "amber" : ""}">${esc(f.effect)}</div></div>`).join("")
      || `<div class="r"><div class="t">${esc(b.explanation || "")}</div></div>`;
    const base = (b.factors || []).find((f) => f.key === "base");
    $("hazard-box").innerHTML = `<div class="kv">
        <div class="k">Model cell</div><div class="v">${esc(b.cell || "—")}</div>
        <div class="k">Base risk</div><div class="v">${esc(base ? base.value : L.pct(q.hazard))}</div>
        <div class="k">Priced P(event in 24 h)</div><div class="v">${esc(L.pct(q.hazard, 3))}</div>
        <div class="k">95% upper bound</div><div class="v">${esc(L.pct(q.hazard_upper, 3))}</div>
        <div class="k">Model version</div><div class="v">${esc(q.model_version)}</div></div>
      <p class="muted" style="font-size:12.5px;line-height:1.65;margin:16px 0 0">${esc(base ? base.text : "")}</p>`;
    $("reasons-section").classList.remove("hidden");
    // purchase availability
    const un = $("tx-unavail");
    if (!res.transaction) {
      un.innerHTML = `<b>Purchase is not available on ${esc(L.cluster)} right now.</b> ${esc(res.transaction_error || "The backend returned no transaction.")} The quote itself is real and published in the book.`;
      un.classList.remove("hidden");
    } else un.classList.add("hidden");
    updateBuyButton();
    show("q-ok");
    setStep(L.wallet ? 3 : 2);
    startTimer();
  }

  function updateBuyButton() {
    const q = state.quote, btn = $("buy-btn");
    if (!q) return;
    btn.classList.remove("busy");
    if (!L.wallet) { btn.disabled = !L.provider(); btn.innerHTML = L.provider() ? "Connect wallet to buy" : "Buying needs a Solana wallet"; return; }
    if (L.wallet !== q.buyer) { btn.disabled = false; btn.innerHTML = "Re-quote for the connected wallet"; return; }
    btn.disabled = !q.transaction || state.busy;
    btn.innerHTML = `Buy cover · ${L.usd(q.premium_usdc)} USDC · one signature <span aria-hidden="true">→</span>`;
  }

  function startTimer() {
    clearInterval(state.timer);
    const tick = () => {
      const q = state.quote;
      if (!q) return;
      const now = Math.floor(Date.now() / 1000) + state.skew;
      const ttl = Math.max(1, q.expires_at - q.issued_at), left = Math.max(0, q.expires_at - now);
      $("ring-t").textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
      $("ring-s").textContent = left ? `of ${ttl} s` : "expired";
      $("ring-arc").style.strokeDashoffset = String(326.7 * (1 - left / ttl));
      const head = $("ring-head"), ang = 2 * Math.PI * (left / ttl);
      if (head) { head.setAttribute("cx", (60 + 52 * Math.cos(ang)).toFixed(2)); head.setAttribute("cy", (60 + 52 * Math.sin(ang)).toFixed(2)); }
      if (left === 0 && !state.busy) {
        clearInterval(state.timer);
        if (state.autoCount < MAX_AUTO_REQUOTES && document.visibilityState === "visible") {
          state.autoCount++;
          requestQuote(q.mint, { auto: true });
        } else {
          $("q-state").textContent = "EXPIRED";
          $("buy-btn").disabled = false;
          $("buy-btn").innerHTML = "Quote expired · get a fresh quote";
        }
      }
    };
    tick();
    state.timer = setInterval(tick, 500);
  }

  /* ---------------------------------------------------------------- buy */
  function progress(step) {
    const order = ["quote", "sign", "send"], i = order.indexOf(step);
    document.querySelectorAll("#buy-progress .p").forEach((el) => {
      const k = order.indexOf(el.dataset.p);
      el.classList.toggle("done", k < i || step === "done");
      el.classList.toggle("on", k === i && step !== "done");
    });
  }
  async function confirmWithRetry(quoteId, sig) {
    let last;
    for (let i = 0; i < 8; i++) {
      try { return await L.api("/v1/policies/confirm", { body: { quote_id: quoteId, signature: sig } }); }
      catch (e) { last = e; if (e.status !== 409) throw e; await new Promise((r) => setTimeout(r, 2000)); }
    }
    throw last;
  }
  async function buy() {
    const q = state.quote;
    if (!q) return;
    if (!L.wallet) { await L.connect(); updateBuyButton(); return; }
    const now = Math.floor(Date.now() / 1000) + state.skew;
    if (L.wallet !== q.buyer || now >= q.expires_at - 3) { state.autoCount = 0; return requestQuote(q.mint); }
    state.busy = true;
    const btn = $("buy-btn");
    btn.disabled = true; btn.classList.add("busy");
    btn.innerHTML = `<span class="spinner"></span> Waiting for signature…`;
    $("buy-progress").classList.remove("hidden");
    progress("sign");
    try {
      const sig = await L.signAndRelay(q.transaction, (s) => {
        if (s === "send") { progress("send"); btn.innerHTML = `<span class="spinner"></span> Confirming onchain…`; }
      });
      progress("done");
      btn.innerHTML = `<span class="spinner"></span> Recording the policy…`;
      const pv = await confirmWithRetry(q.quote_id, sig);
      const pda = (pv.policy && pv.policy.policy_pda) || q.policy_pda || q.quote_id;
      L.toast(`Covered. <a href="${L.explorerTx(sig)}" target="_blank" rel="noopener">buy tx ${esc(L.short(sig, 6))}</a>`, "good");
      window.location.href = "/policy/" + encodeURIComponent(pda);
    } catch (e) {
      state.busy = false;
      $("buy-progress").classList.add("hidden");
      L.toast(`Purchase failed: ${esc(e.message || e)}`, "bad", 12000);
      updateBuyButton();
      startTimer();
    }
  }

  /* ---------------------------------------------------------------- vaults, balances, faucet */
  async function loadVaults() {
    const box = $("vault-box");
    try {
      const d = await L.api("/v1/vaults");
      if (!d.vaults || !d.vaults.length) { box.innerHTML = `<h3 style="margin-bottom:16px">Capacity in the vaults</h3><div class="muted" style="font-size:12px">No vault readable on ${esc(d.cluster)}${d.error ? ": " + esc(d.error) : ""}.</div>`; return; }
      const today = Math.floor(Date.now() / 86400000);
      box.innerHTML = `<h3 style="margin-bottom:16px">Capacity in the vaults</h3>` + d.vaults.map((v) => {
        const util = v.total_assets ? v.locked / ((v.total_assets * v.max_utilization_bps) / 1e4) : 0;
        const sold = v.day_index === today ? v.day_sold : 0, dcap = (v.total_assets * v.daily_cap_bps_of_assets) / 1e4;
        return `<div class="cap-row"><div class="top"><span>${esc(v.name)} · locked / ${v.max_utilization_bps / 100}% utilization cap</span><b>${L.usd(v.locked, 0)} / ${L.usd((v.total_assets * v.max_utilization_bps) / 1e4, 0)}</b></div><div class="meter"><span style="width:${Math.min(100, util * 100).toFixed(1)}%"></span></div></div>
          <div class="cap-row"><div class="top"><span>${esc(v.name)} · sold today / daily cap</span><b>${L.usd(sold, 0)} / ${L.usd(dcap, 0)}</b></div><div class="meter"><span style="width:${dcap ? Math.min(100, (sold / dcap) * 100).toFixed(1) : 0}%"></span></div></div>`;
      }).join("") + `<div class="muted" style="font-size:11px">Per policy max ${d.vaults.map((v) => `${esc(v.name)} ${L.usd(v.per_policy_max_usdc, 0)}`).join(" · ")} · read from ${esc(d.cluster)}</div>`;
    } catch (e) { box.innerHTML = `<h3 style="margin-bottom:16px">Capacity in the vaults</h3><div class="muted" style="font-size:12px">Vaults unavailable: ${esc(e.message)}</div>`; }
  }
  async function loadBalances() {
    if (!L.wallet) { $("bal-usdc").textContent = "connect a wallet"; $("bal-sol").textContent = "—"; return; }
    try {
      const d = await L.api("/web/api/balances?owner=" + encodeURIComponent(L.wallet));
      if (!d.available) { $("bal-usdc").textContent = "not readable"; $("bal-sol").textContent = "—"; return; }
      $("bal-usdc").textContent = L.usd(d.usdc_raw) + " test USDC";
      $("bal-sol").textContent = (d.sol_lamports / 1e9).toFixed(4) + " SOL";
    } catch (e) { $("bal-usdc").textContent = "—"; }
  }
  async function faucet() {
    if (!L.wallet && !(await L.connect())) return;
    const btn = $("faucet-btn");
    btn.disabled = true; btn.innerHTML = `<span class="spinner"></span> Minting test USDC…`;
    try {
      const d = await L.api("/v1/faucet", { body: { wallet: L.wallet } });
      L.toast(`Minted ${L.usd(d.amount_usdc, 0)} test USDC. <a href="${esc(d.tx_url)}" target="_blank" rel="noopener">tx</a>`, "good");
      loadBalances();
    } catch (e) { L.toast(`Faucet: ${esc(e.message)}`, "bad"); }
    btn.disabled = false; btn.textContent = "Get 1,000 test USDC";
  }

  /* ---------------------------------------------------------------- wiring */
  document.addEventListener("lifeline:wallet", (e) => {
    const pk = e.detail;
    setStep(pk ? (state.quote ? 3 : 2) : 1);
    if (pk) { $("preview-box").classList.add("hidden"); loadTokens(pk); if (P.prefill_mint && !state.mint) requestQuote(P.prefill_mint); }
    loadBalances();
    if (state.quote) updateBuyButton();
  });
  document.addEventListener("DOMContentLoaded", () => {
    paintSlider();
    if (!L.provider()) $("preview-box").classList.remove("hidden");
    $("mint-form").addEventListener("submit", (e) => { e.preventDefault(); const m = $("mint-input").value.trim(); if (m) requestQuote(m); });
    $("tok-list").addEventListener("click", (e) => { const t = e.target.closest(".tok"); if (t) { $("mint-input").value = t.dataset.mint; requestQuote(t.dataset.mint); } });
    $("tok-list").addEventListener("keydown", (e) => { const t = e.target.closest(".tok"); if (t && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); requestQuote(t.dataset.mint); } });
    let deb;
    $("cover").addEventListener("input", () => { paintSlider(); clearTimeout(deb); deb = setTimeout(() => state.mint && requestQuote(state.mint), 450); });
    $("buy-btn").addEventListener("click", buy);
    $("faucet-btn").addEventListener("click", faucet);
    document.addEventListener("click", (e) => {
      if (e.target.id === "pick-another") { show("q-empty"); state.mint = null; markSelected(); $("mint-input").focus(); }
      const r = e.target.closest("[data-retry]"); if (r) requestQuote(r.dataset.retry);
    });
    loadVaults();
    loadBalances();
    if (P.prefill_mint && buyer()) requestQuote(P.prefill_mint);
  });
})();
