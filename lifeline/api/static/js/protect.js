/* Protect page: wallet tokens -> signed quote (premium, reasons, refusals, 90 s expiry with auto re-quote) ->
   wallet signs the backend-built buy transaction -> relay -> confirm -> policy page. */
(function () {
  "use strict";
  const L = window.LIFELINE, P = window.PROTECT;
  const $ = (id) => document.getElementById(id);
  const esc = L.esc;
  const MAX_AUTO_REQUOTES = 10;
  const state = { mint: null, quote: null, timer: null, skew: 0, busy: false, autoCount: 0, reqSeq: 0, tokens: [] };

  /* Entry state from the app shell (<html data-entry-state="out|demo|wallet">, static/js/shell.js). Without a wallet
     (demo or not) a quote is priced read-only for a placeholder buyer, or for an address typed in the preview box;
     buying always needs a wallet. Nothing opens the wallet until the visitor asks to buy or to connect. */
  const isDemo = () => document.documentElement.getAttribute("data-entry-state") === "demo";
  function buyer() { return L.wallet || ($("preview-input").value || "").trim() || READ_ONLY_BUYER; }
  function roNote() {
    const el = $("ro-note");
    if (!el) return;
    const typed = ($("preview-input").value || "").trim();
    const on = !L.wallet;
    el.classList.toggle("hidden", !on);
    if (on) el.textContent = typed && typed !== READ_ONLY_BUYER
      ? `Read-only: priced for ${L.short(typed)}. Connect a wallet to buy.`
      : `Read-only: priced for a placeholder buyer (no wallet). The quote is real and goes into the public book; connect a wallet to buy.`;
  }
  function netState() {
    const el = $("net-state");
    if (!el) return;
    el.textContent = L.wallet ? `${L.cluster} · ${L.short(L.wallet)}` : isDemo() ? `demo · ${L.cluster} · no wallet` : `${L.cluster} · no wallet`;
    el.classList.toggle("on", !!L.wallet);
  }
  /* plain words for the model's cell, e.g. "30-90d | $1k-10k" -> "30–90 days old, trading $1k–10k a day" */
  function cellText(c) {
    if (!c) return "—";
    const [a, v] = String(c).split("|").map((x) => x.trim());
    const age = a.replace(/-/g, "–").replace(/d$/, " days old");
    return v ? `${age}, trading ${v.replace(/-/g, "–")} a day` : age;
  }
  function setStep(n) {
    document.querySelectorAll("#steps .step").forEach((el) => {
      const k = +el.dataset.step;
      el.classList.toggle("done", k < n);
      el.classList.toggle("on", k === n);
    });
  }
  function show(which) { ["q-empty", "q-loading", "q-refused", "q-bought", "q-ok"].forEach((id) => $(id).classList.toggle("hidden", id !== which)); }
  const READ_ONLY_BUYER = "11111111111111111111111111111111";   // placeholder buyer for read-only pricing (system address)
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
    if (!mint) return;
    roNote();
    state.mint = mint;
    markSelected();
    if (!auto) state.autoCount = 0;
    const seq = ++state.reqSeq;
    if (!state.quote || state.quote.mint !== mint) show("q-loading");
    setStep(1);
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
    $("q-refused").innerHTML = `<div class="refusal"><div><span class="chip delay">ERROR · HTTP ${esc(e.status || "?")}</span></div>
      <h3>The quote could not be made.</h3><p class="muted" style="margin:0;line-height:1.6">${esc(e.message)}</p>
      <p class="dim" style="margin:0;font-size:12.5px">Nothing was signed or published. Check the mint address, then try again.</p>
      <div style="display:flex;gap:12px;flex-wrap:wrap"><button class="btn" type="button" data-retry="${esc(mint)}">Try again</button>
        <button class="btn" type="button" id="pick-another">Pick another token</button></div></div>`;
    show("q-refused");
  }

  function renderRefusal(res, mint) {
    state.quote = null; clearInterval(state.timer);
    const r = res.refusal || {}, facts = (res.breakdown && res.breakdown.facts) || {};
    const sym = facts.symbol || symbolOf(mint) || L.short(mint, 5);
    const initial = facts.symbol || symbolOf(mint) ? sym.slice(0, 1).toUpperCase() : "";
    const minAge = P.pricing && P.pricing.MIN_AGE_D;
    const factText = (k, v) => {
      if (k === "age_days" && isFinite(v)) {
        let t = `${Number(v).toFixed(1)} days`;
        if (minAge) { t += ` · minimum ${minAge}`; if (v < minAge) t += ` · priceable in about ${(minAge - v).toFixed(1)} days`; }
        return ["Token age", t];
      }
      return [k.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()), typeof v === "object" ? JSON.stringify(v) : v];
    };
    const factRows = Object.entries(facts).filter(([k]) => k !== "symbol").map(([k, v]) => { const [lab, val] = factText(k, v);
      return `<div><span class="muted">${esc(lab)}</span><span class="v">${esc(val)}</span></div>`; }).join("");
    const head = r.code === 1001 ? `We can't price ${esc(sym)} yet.` : r.code >= 4000 && r.code < 5000 ? `No cover available for ${esc(sym)} right now.` : `We won't cover ${esc(sym)}.`;
    const rule = (P.codes[r.code] || {}).text || "";
    $("q-refused").innerHTML = `
      <div class="sec"><div class="q-head"><div style="min-width:0"><div class="q-title"><span class="avatar">${esc(initial)}</span><h3>${esc(sym)}</h3>
        <span class="chip v-refuse">REFUSED · ${esc(r.code)} ${esc(r.name || "")}</span></div>
        <div class="q-meta" style="margin-bottom:0">mint ${esc(mint)}</div></div></div></div>
      <div class="refusal">
        <div class="code-big"><b>${esc(r.code)}</b><span>${esc(r.name || "")}<br>refusal code</span></div>
        <h3>${head}</h3>
        <p class="muted" style="margin:0;font-size:15px;line-height:1.65;max-width:640px">${esc(r.text || "")}</p>
        ${factRows ? `<div class="facts">${factRows}</div>` : ""}
        <div class="facts">
          ${rule && rule !== (r.text || "") ? `<div><span class="muted">Rule</span><span class="v" style="font-family:var(--sans)">${esc(rule)}</span></div>` : ""}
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

  /* How the premium is built, in test USDC, from the quote's own terms and the published premium formula (the same
     constants as lifeline/model/premium.py, sent by the page). The parts add up to the signed premium. */
  function priceBuild(q, b) {
    const C = P.pricing;
    if (!C || q.hazard == null) return null;
    const cover = q.cover_usdc / 1e6, h = +q.hazard, hu = +(q.hazard_upper || q.hazard), m = Math.max(1, +(b.signal_multiplier || 1));
    const risk = h * (1 + C.ADVERSE_LOAD), cap = C.CAPITAL_CHARGE_K * (hu - h), net = (risk + cap) * m;
    const gross = cover * net / (1 - C.PROTOCOL_FEE_BPS / 1e4), prem = q.premium_usdc / 1e6;
    const floorBinds = gross < C.MIN_PREMIUM_USDC;
    const parts = [["base", "Base risk", cover * h], ["adverse", "Adverse-selection load", cover * h * C.ADVERSE_LOAD],
      ["capital", "Uncertainty charge", cover * cap], ["signals", "Live signals", cover * (net - risk - cap)],
      ["fee", "Protocol fee", gross - cover * net]];
    const rest = prem - gross;
    // the top-up is shown as what is left once the other parts are rounded to the cent, so the rows add up exactly
    if (floorBinds && rest > 0) parts.push(["floor", "Raised to the minimum premium", Math.max(0, prem - parts.reduce((t, x) => t + Math.round(x[2] * 100) / 100, 0))]);
    else if (rest > 0.00005) parts.push(["round", "Rounded up to the cent", rest]);
    return { parts: parts.filter((x) => x[2] > 0), gross, prem, floorBinds, min: C.MIN_PREMIUM_USDC, feePct: C.PROTOCOL_FEE_BPS / 100 };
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
    const known = symbolOf(q.mint, q);
    const sym = known || L.short(q.mint, 5);
    $("q-avatar").textContent = known ? sym.slice(0, 1).toUpperCase() : "";
    $("q-sym").textContent = sym;
    $("q-state").textContent = res.stub ? "QUOTED · STUB" : "QUOTED";
    $("q-meta").textContent = `mint ${q.mint} · ${q.tier} vault · model ${q.model_version}`;
    const chips = [];
    if (b.cell) chips.push(["History of tokens", cellText(b.cell)]);
    chips.push(["Crash chance, 24 h", L.pct(q.hazard)]);
    if (q.hazard_upper) chips.push(["95% upper", L.pct(q.hazard_upper)]);
    if (b.signal_multiplier) chips.push(["Signals", "×" + Number(b.signal_multiplier).toFixed(2)]);
    $("q-chips").innerHTML = chips.map(([k, v]) => `<span class="stat-chip">${esc(k)}<b>${esc(v)}</b></span>`).join("");
    $("premium").textContent = L.usd(q.premium_usdc);
    $("premium-rate").textContent = `${((q.premium_usdc / q.cover_usdc) * 100).toFixed(2)}% of ${L.usd(q.cover_usdc)} cover · paid once in test USDC`;
    $("bd-title").textContent = `Why ${L.usd(q.premium_usdc)}`;
    const fs = factorRows(b), pb = priceBuild(q, b);
    const readOnly = q.buyer === READ_ONLY_BUYER;
    const holdings = (b.factors || []).find((f) => f.key === "holdings");
    const holdRow = holdings ? `<div class="bd-row bd-aside"><span class="l"><i></i><span>Your balance of this token</span><small>${esc(readOnly ? "not checked (read-only price)" : holdings.text || holdings.value)}</small></span><span class="v dim"></span></div>` : "";
    const sigInfo = (() => { const sig = (b.factors || []).filter((f) => f.key.startsWith("signal."));
      const fired = sig.filter((f) => f.effect && f.effect !== "x1.00"); const neutral = sig.length - fired.length;
      return fired.map((f) => `${f.label} ${f.value} ${f.effect.replace(/^x/, "×")}`).concat(neutral ? [`${neutral} neutral`] : []).join(" · "); })();
    if (pb) {
      const money = (v) => (v >= 0.005 ? "+$" + v.toFixed(2) : "+<$0.01");
      const sub = { signals: sigInfo, fee: `${pb.feePct}% of the premium`, floor: `every premium is at least $${pb.min.toFixed(2)}` };
      $("bd-rows").innerHTML = pb.parts.map(([k, lab, v]) => `<div class="bd-row" data-k="${k}"><span class="l"><i></i><span>${esc(lab)}</span><small>${esc(sub[k] || "")}</small></span><span class="v">${money(v)}</span></div>`).join("") + holdRow;
      const tot = pb.parts.reduce((a, x) => a + x[2], 0) || 1;
      $("bd-bar").innerHTML = pb.parts.map(([k, , v]) => `<span data-k="${k}" style="flex:${(v / tot * 100).toFixed(2)} 1 0"></span>`).join("");
      const note = $("bd-note");
      note.textContent = pb.floorBinds ? `The model's price was $${pb.gross.toFixed(2)}; every premium is at least $${pb.min.toFixed(2)}, so it was raised to ${L.usd(q.premium_usdc)}.`
        : `Model price $${pb.gross.toFixed(4)}, rounded up to the cent.`;
      note.classList.remove("hidden");
    } else {
      $("bd-rows").innerHTML = fs.map((f) => `<div class="bd-row"><span class="l"><i></i><span>${esc(f.label)}</span><small>${esc(f.value)}</small></span><span class="v">${esc(f.effect)}</span></div>`).join("") + holdRow;
      $("bd-bar").innerHTML = "";
      $("bd-note").classList.add("hidden");
    }
    $("bd-total").textContent = L.usd(q.premium_usdc);
    $("q-id").textContent = `quote ${L.short(res.quote_id, 6)} · test USDC · ${L.cluster}` + (q.buyer === READ_ONLY_BUYER ? " · read-only (placeholder buyer)" : "");
    // reasons section
    $("reasons-title").textContent = `Why ${sym} costs ${L.usd(q.premium_usdc)}, in plain words`;
    $("reasons-model").textContent = `model v${q.model_version} · deterministic`;
    $("reasons").innerHTML = (b.factors || []).map((f) => `<div class="r"><div class="n">${esc(f.label)}<small>${esc(f.value)}</small></div>
      <div class="t">${esc(f.text)}</div><div class="e ${/^\+|^x1\.[1-9]|^x[2-9]/.test(f.effect) ? "amber" : ""}">${esc(f.effect)}</div></div>`).join("")
      || `<div class="r"><div class="t">${esc(b.explanation || "")}</div></div>`;
    const base = (b.factors || []).find((f) => f.key === "base");
    $("hazard-box").innerHTML = `<div class="kv">
        <div class="k">History of tokens</div><div class="v">${esc(cellText(b.cell))}</div>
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
    roNote();
    startTimer();
  }

  function updateBuyButton() {
    const q = state.quote, btn = $("buy-btn");
    if (!q) return;
    btn.classList.remove("busy");
    if (!L.wallet) { btn.disabled = !L.provider(); btn.innerHTML = L.provider() ? "Connect a wallet to buy" : `Buying needs a Solana wallet on ${esc(L.cluster)}`; return; }
    if (L.wallet !== q.buyer) { btn.disabled = false; btn.innerHTML = "Re-quote for the connected wallet"; return; }
    btn.disabled = !q.transaction || state.busy;
    btn.innerHTML = `Buy cover · ${L.usd(q.premium_usdc)} USDC · one signature <span aria-hidden="true">→</span>`;
  }

  function startTimer() {
    clearInterval(state.timer);
    const tick = () => {
      const q = state.quote;
      if (!q) return;
      if (!$("ring-t")) { clearInterval(state.timer); return; }   // the card is gone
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
      clearInterval(state.timer);
      $("q-bought").innerHTML = `<div class="bought">
        <span class="chip good">ACTIVE · ${esc(L.cluster)} · test USDC</span>
        <h3>Covered. ${esc(L.usd(q.cover_usdc))} for 24 hours.</h3>
        <p class="muted" style="margin:0;line-height:1.6">Policy <span class="mono">${esc(L.short(pda, 6))}</span> is onchain.
          <a href="${L.explorerTx(sig)}" target="_blank" rel="noopener" class="amber">buy tx ${esc(L.short(sig, 6))}</a></p>
        <div class="progress"><span class="spinner"></span> Opening your policy page…</div>
        <a class="btn primary" href="/policy/${encodeURIComponent(pda)}">Open the policy →</a></div>`;
      show("q-bought");
      L.toast(`Covered. <a href="${L.explorerTx(sig)}" target="_blank" rel="noopener">buy tx ${esc(L.short(sig, 6))}</a>`, "good");
      setTimeout(() => { window.location.href = "/policy/" + encodeURIComponent(pda); }, 1600);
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
    if (!L.wallet) { $("bal-usdc").textContent = "no wallet connected"; $("bal-sol").textContent = "—"; return; }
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
    setStep(state.quote ? (pk ? 3 : 2) : 1);
    $("preview-box").classList.toggle("hidden", !!pk);
    $("suggest").classList.toggle("hidden", !!pk || !$("suggest-list").children.length);
    roNote();
    if (pk) { loadTokens(pk); if (P.prefill_mint && !state.mint) requestQuote(P.prefill_mint); }
    netState();
    loadBalances();
    if (state.quote) updateBuyButton();
  });
  document.addEventListener("DOMContentLoaded", () => {
    paintSlider();
    if (!L.wallet) $("preview-box").classList.remove("hidden");
    netState();
    new MutationObserver(() => { netState(); if (state.quote) updateBuyButton(); }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-entry-state"] });
    $("readonly-btn").addEventListener("click", () => {
      $("preview-input").value = READ_ONLY_BUYER;
      const m = $("mint-input").value.trim() || state.mint;
      if (m) requestQuote(m); else { $("mint-input").focus(); L.toast("Read-only pricing is on. Paste a mint to get a quote.", ""); }
    });
    $("preview-input").addEventListener("keydown", (e) => { if (e.key === "Enter") { const m = $("mint-input").value.trim(); if (m) requestQuote(m); } });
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
    $("preview-input").addEventListener("input", roNote);
    $("suggest-list").addEventListener("click", (e) => { const b = e.target.closest("[data-mint]"); if (b) { $("mint-input").value = b.dataset.mint; requestQuote(b.dataset.mint); } });
    loadVaults();
    loadBalances();
    loadSuggestions().then((first) => {
      if (P.prefill_mint) return;
      // the demo opens on a real result: the first suggestion is priced once per session, read-only
      let done = null;
      try { done = sessionStorage.getItem("lifeline_demo_priced"); } catch (e) { /* private mode */ }
      if (first && isDemo() && !L.wallet && !done && !state.mint) {
        try { sessionStorage.setItem("lifeline_demo_priced", "1"); } catch (e) { /* private mode */ }
        $("mint-input").value = first;
        requestQuote(first);
      }
    });
    if (P.prefill_mint) requestQuote(P.prefill_mint);
  });

  /* A few real tokens from the public book, so a visitor without a wallet or a mint has something to click: the latest
     priced live quote, the latest Q_TOO_YOUNG refusal, then other recently priced tokens. Read from /v1/book. */
  async function loadSuggestions() {
    const box = $("suggest"), list = $("suggest-list");
    try {
      const d = await L.api("/v1/book?limit=200");
      const rows = (d.rows || []).filter((r) => r.mint && !r.replay && !r.stub);
      const picks = [], seen = new Set();
      const add = (r, note) => { if (r && !seen.has(r.mint) && picks.length < 4) { seen.add(r.mint); picks.push({ r, note }); } };
      add(rows.find((r) => !r.house && r.premium_usdc != null), "priced");
      add(rows.find((r) => r.refusal_code === 1001), "refused 1001");
      rows.filter((r) => r.premium_usdc != null).forEach((r) => add(r, "priced"));
      if (!picks.length) return null;
      list.innerHTML = picks.map(({ r, note }) => `<button type="button" class="sg" data-mint="${esc(r.mint)}" title="${esc(r.mint)}">
        <span class="mono">${esc(r.symbol || L.short(r.mint))}</span><small class="${note.startsWith("refused") ? "v-refuse" : ""}">${esc(note === "priced" ? "last " + L.usd(r.premium_usdc) : note)}</small></button>`).join("");
      box.classList.toggle("hidden", !!L.wallet);
      return picks[0].r.mint;
    } catch (e) { return null; }
  }
})();
