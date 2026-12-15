/* Vaults page (P1): the connected wallet's Position, then deposit / withdraw exactly like the buy on /protect:
   the backend builds the real instruction and simulates it, the wallet signs in the page, /web/api/send-tx relays. */
(function () {
  "use strict";
  const L = window.LIFELINE, V = window.VAULTS;
  const $ = (id) => document.getElementById(id);
  const esc = L.esc;
  const VS = 1000000n, VA = 1n;
  const state = { pos: null, posAt: 0, busy: false, tab: "deposit", useMax: false };

  /* ---------------------------------------------------------------- amounts (exact, no floats) */
  function parseUsdc(s) {
    s = String(s || "").trim().replace(/,/g, "");
    if (!/^\d*(\.\d{0,6})?$/.test(s) || s === "" || s === ".") return null;
    const [i, f = ""] = s.split(".");
    return BigInt(i || "0") * 1000000n + BigInt((f + "000000").slice(0, 6));
  }
  const usdc = (raw) => (raw == null ? "—" : (Number(raw) / 1e6).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
  const group = (n) => BigInt(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const utc = (t) => (t ? new Date(t * 1000).toUTCString().slice(5, 22) + " UTC" : "—");
  const dur = (s) => { s = Math.max(0, Math.floor(s)); const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60); return h ? `${h} h ${m} min` : `${m} min ${s % 60} s`; };
  const ta = () => BigInt(V.vault.total_assets), ts = () => BigInt(V.vault.total_shares);
  const sharesFor = (amt) => (amt * (ts() + VS)) / (ta() + VA);
  const assetsFor = (sh) => (sh * (ta() + VA)) / (ts() + VS);

  /* ---------------------------------------------------------------- errors */
  function programError(e) {
    const d = (e && e.data) || {};
    if (d.program_error) return d.program_error;
    const m = String((e && e.message) || "").match(/"Custom"\s*:\s*(\d+)|custom program error: 0x([0-9a-fA-F]+)/);
    if (!m) return null;
    const code = m[1] ? parseInt(m[1], 10) : parseInt(m[2], 16);
    return V.errors[String(code)] || { code, name: "error " + code, msg: "Program error " + code };
  }
  function showError(e, what) {
    const box = $("vx-err"), pe = programError(e);
    if (e && /User rejected|rejected the request/i.test(e.message || "")) { box.classList.add("hidden"); L.toast("Signature request rejected in the wallet.", ""); return; }
    box.innerHTML = pe
      ? `<b>${esc(pe.code)} ${esc(pe.name)}</b> · ${esc(what)} failed<p>${esc(pe.hint || pe.msg)}</p>${d(e) ? `<p class="mono" style="font-size:11.5px">${esc(d(e))}</p>` : ""}`
      : `<b>${esc(what)} failed</b><p>${esc((e && e.message) || e)}</p>`;
    box.classList.remove("hidden");
  }
  function d(e) { const m = (e && e.message) || ""; return /^\d{4} \w+: /.test(m) ? m.replace(/^\d{4} \w+: /, "") : ""; }
  function clearError() { $("vx-err").classList.add("hidden"); }

  /* ---------------------------------------------------------------- tabs and previews */
  function setTab(t) {
    state.tab = t;
    document.querySelectorAll(".vx-tabs [data-tab]").forEach((b) => { const on = b.dataset.tab === t; b.classList.toggle("on", on); b.setAttribute("aria-selected", on); });
    $("vx-pane-deposit").classList.toggle("hidden", t !== "deposit");
    $("vx-pane-withdraw").classList.toggle("hidden", t !== "withdraw");
    clearError();
  }
  function depPreview() {
    const amt = parseUsdc($("vx-dep-amt").value);
    // shares are raw program units; what they are worth today is the readable number, the raw count is in the tooltip
    const dsh = amt && amt > 0n ? sharesFor(amt) : null;
    const dEl = $("vx-dep-shares");
    dEl.textContent = dsh ? `≈ ${usdc(assetsFor(dsh))} test USDC of shares` : "—";
    dEl.title = dsh ? `${group(dsh)} shares (raw units)` : "";
    updateButtons();
  }
  function wdPreview() {
    const p = state.pos;
    if (!p || !p.shares) { $("vx-wd-shares").textContent = "—"; updateButtons(); return; }
    let sh = null;
    if (state.useMax) sh = BigInt(p.withdrawable_shares || 0);
    else {
      const amt = parseUsdc($("vx-wd-amt").value);
      if (amt && amt > 0n) { const num = ts() + VS, den = ta() + VA; sh = (amt * num + den - 1n) / den; if (sh > BigInt(p.shares)) sh = BigInt(p.shares); }
    }
    $("vx-wd-shares").textContent = sh ? `${group(sh)} → ${usdc(assetsFor(sh))} USDC` : "—";
    updateButtons();
  }

  function updateButtons() {
    const db = $("vx-dep-btn"), wb = $("vx-wd-btn");
    if (state.busy) return;
    if (!L.wallet) {
      db.disabled = wb.disabled = !L.provider();
      db.textContent = L.provider() ? "Connect wallet to deposit" : "Depositing needs a Solana wallet";
      wb.textContent = L.provider() ? "Connect wallet to withdraw" : "Withdrawing needs a Solana wallet";
      return;
    }
    const amt = parseUsdc($("vx-dep-amt").value);
    db.disabled = V.paused || !amt || amt <= 0n;
    db.textContent = V.paused ? "Deposits are paused" : amt && amt > 0n ? `Deposit ${usdc(amt)} test USDC` : "Enter an amount";
    const p = state.pos;
    const wamt = state.useMax ? BigInt((p && p.withdrawable_amount) || 0) : parseUsdc($("vx-wd-amt").value);
    if (!p || !p.shares) { wb.disabled = true; wb.textContent = "No shares in this vault"; }
    else if (p.blocked_by === "cooldown" && cooldownLeft() > 0) { wb.disabled = true; wb.textContent = `Opens in ${dur(cooldownLeft())}`; }
    else if (!p.withdrawable_amount) { wb.disabled = true; wb.textContent = "No free capital to withdraw now"; }
    else { wb.disabled = !wamt || wamt <= 0n; wb.textContent = wamt && wamt > 0n ? `Withdraw ${usdc(wamt)} test USDC` : "Enter an amount"; }
  }
  function cooldownLeft() { const p = state.pos; if (!p || !p.unlock_at) return 0; return p.unlock_at - (p.now + (Date.now() - state.posAt) / 1000); }

  /* ---------------------------------------------------------------- position */
  async function loadPosition() {
    const chip = $("vx-pos-chip"), body = $("vx-pos-body");
    if (!L.wallet) { state.pos = null; chip.className = "chip na"; chip.textContent = "no wallet"; body.innerHTML = `Connect a wallet to read its Position account in the ${esc(V.tier_name)} vault.`; $("vx-wd-avail").textContent = "connect a wallet"; updateButtons(); return; }
    body.innerHTML = `<span class="spinner" style="display:inline-block;vertical-align:-2px;margin-right:8px"></span>Reading the Position account on ${esc(V.cluster)}…`;
    try {
      const p = await L.api(`/web/api/vaults/position?owner=${encodeURIComponent(L.wallet)}&tier=${encodeURIComponent(V.tier_name)}`);
      state.pos = p; state.posAt = Date.now();
      renderPosition();
    } catch (e) {
      state.pos = null; chip.className = "chip bad"; chip.textContent = "error";
      body.innerHTML = `Could not read the position: ${esc(e.message)}`;
    }
    updateButtons(); wdPreview();
  }
  function renderPosition() {
    const p = state.pos, chip = $("vx-pos-chip"), body = $("vx-pos-body");
    const bal = `<div class="k">Wallet test USDC</div><div class="v">${p.usdc_raw == null ? "—" : usdc(p.usdc_raw)}</div><div class="k">Wallet SOL (fees)</div><div class="v">${(p.sol_lamports / 1e9).toFixed(4)}</div>`;
    if (!p.shares) {
      chip.className = "chip na"; chip.textContent = "no position";
      body.innerHTML = `<div class="kv">${bal}</div><p class="vx-s" style="margin:12px 0 0">This wallet has no shares in the ${esc(V.tier_name)} vault yet. A first deposit creates the Position account <span class="mono">${esc(L.short(p.position, 5))}</span> (rent paid in SOL).</p>`;
      $("vx-wd-avail").textContent = "no shares"; $("vx-wd-opens").textContent = "—";
      return;
    }
    const left = cooldownLeft();
    if (p.blocked_by === "cooldown" && left > 0) { chip.className = "chip delay"; chip.textContent = "cooldown"; }
    else if (p.blocked_by === "locked_capital") { chip.className = "chip v-refuse"; chip.textContent = "locked"; }
    else { chip.className = "chip good"; chip.textContent = "withdrawable"; }
    const h = p.history || {};
    let hist = "";
    if (h.complete) {
      hist = `<div class="k">Deposited (events)</div><div class="v">${usdc(h.deposited)}</div><div class="k">Withdrawn (events)</div><div class="v">${usdc(h.withdrawn)}</div>
        <div class="k">Your P&amp;L</div><div class="v ${h.pnl < 0 ? "amber" : ""}">${h.pnl >= 0 ? "+" : "−"}${usdc(Math.abs(h.pnl))}</div>`;
    } else if (h.error) hist = `<div class="k">History</div><div class="v">${esc(h.error)}</div>`;
    else hist = `<div class="k">Your P&amp;L</div><div class="v">not shown: the RPC did not return this position's full deposit history</div>`;
    body.innerHTML = `<div class="kv">
      <div class="k">Position</div><div class="v"><a href="${L.explorerAddr(p.position)}" target="_blank" rel="noopener">${esc(L.short(p.position, 6))}</a></div>
      <div class="k">Shares</div><div class="v">${group(p.shares)}</div>
      <div class="k">Share of the vault</div><div class="v">${p.share_of_vault_pct.toFixed(4)}%</div>
      <div class="k">Value now</div><div class="v">${usdc(p.value)}</div>
      <div class="k">Last deposit</div><div class="v">${utc(p.last_deposit_ts)}</div>
      <div class="k">Withdraw opens</div><div class="v" id="vx-pos-opens">${left > 0 ? `${utc(p.unlock_at)} · in ${dur(left)}` : "open"}</div>
      <div class="k">Withdrawable now</div><div class="v">${usdc(p.withdrawable_amount)}${p.blocked_by === "partly_locked" ? " · the rest is locked" : ""}</div>
      ${hist}${bal}</div>
      <div class="vx-src mono" style="margin-top:10px">Position + Vault accounts · program clock ${esc(utc(p.now))}${(h.txs || []).length ? ` · ${h.txs.length} deposit/withdraw tx` : ""}</div>`;
    $("vx-wd-avail").textContent = left > 0 ? `0.00 · cooldown (${usdc(p.free_withdrawable_after_cooldown)} after it)` : usdc(p.withdrawable_amount);
    $("vx-wd-opens").textContent = left > 0 ? `${utc(p.unlock_at)} (program clock)` : "open now";
  }

  /* ---------------------------------------------------------------- transactions */
  function progress(step) {
    const order = ["build", "sign", "send"], i = order.indexOf(step);
    $("vx-progress").classList.toggle("hidden", step === null);
    document.querySelectorAll("#vx-progress .p").forEach((el) => {
      const k = order.indexOf(el.dataset.p);
      el.classList.toggle("done", k < i || step === "done");
      el.classList.toggle("on", k === i && step !== "done");
    });
  }
  async function run(kind) {
    if (!L.wallet) { try { await L.connect(); } catch (e) { L.toast(esc(e.message || e), "bad"); } return; }
    clearError();
    const btn = kind === "deposit" ? $("vx-dep-btn") : $("vx-wd-btn");
    let body;
    if (kind === "deposit") {
      const amt = parseUsdc($("vx-dep-amt").value);
      if (!amt || amt <= 0n) return;
      body = { owner: L.wallet, tier: V.tier_name, amount_usdc: Number(amt) };
    } else {
      body = { owner: L.wallet, tier: V.tier_name };
      if (state.useMax) body.max = true;
      else { const amt = parseUsdc($("vx-wd-amt").value); if (!amt || amt <= 0n) return; body.amount_usdc = Number(amt); }
    }
    state.busy = true; btn.disabled = true; btn.classList.add("busy");
    btn.innerHTML = `<span class="spinner"></span> Building and simulating…`;
    progress("build");
    try {
      const built = await L.api(`/web/api/vaults/${kind}-tx`, { body });
      progress("sign");
      btn.innerHTML = `<span class="spinner"></span> Waiting for signature…`;
      const sig = await L.signAndRelay(built.transaction, (s) => { if (s === "send") { progress("send"); btn.innerHTML = `<span class="spinner"></span> Confirming onchain…`; } });
      progress("done");
      const what = kind === "deposit" ? `Deposited ${usdc(built.amount)} test USDC for ${group(built.shares)} shares` : `Withdrew ${usdc(built.amount)} test USDC (${group(built.shares)} shares burned)`;
      sessionStorage.setItem("lifeline:vault-last", JSON.stringify({ what, sig, at: Date.now(), tier: V.tier_name }));
      L.toast(`${esc(what)}. <a href="${L.explorerTx(sig)}" target="_blank" rel="noopener">tx ${esc(L.short(sig, 6))}</a>`, "good");
      /* a new query string forces a real reload (a hash-only change would not); fresh= skips the state cache */
      window.location.assign(`/vaults?tier=${encodeURIComponent(V.tier_name)}&fresh=${Date.now()}#vx-act`);
    } catch (e) {
      progress(null);
      showError(e, kind === "deposit" ? "Deposit" : "Withdrawal");
      state.busy = false; btn.classList.remove("busy");
      updateButtons();
      if (kind === "withdraw") loadPosition();
    }
  }
  function showLast() {
    try {
      const l = JSON.parse(sessionStorage.getItem("lifeline:vault-last") || "null");
      if (!l || l.tier !== V.tier_name || Date.now() - l.at > 10 * 60 * 1000) return;
      const box = $("vx-last");
      box.innerHTML = `Last transaction: ${esc(l.what)} · <a href="${L.explorerTx(l.sig)}" target="_blank" rel="noopener">${esc(L.short(l.sig, 8))}</a>`;
      box.classList.remove("hidden");
    } catch (e) {}
  }

  /* ---------------------------------------------------------------- wiring */
  document.addEventListener("lifeline:wallet", () => { loadPosition(); });
  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".vx-tabs [data-tab]").forEach((b) => b.addEventListener("click", () => setTab(b.dataset.tab)));
    $("vx-dep-amt").addEventListener("input", depPreview);
    $("vx-wd-amt").addEventListener("input", () => { state.useMax = false; wdPreview(); });
    $("vx-wd-max").addEventListener("click", () => {
      const p = state.pos;
      if (!p || !p.withdrawable_amount) return;
      state.useMax = true; $("vx-wd-amt").value = (Number(p.withdrawable_amount) / 1e6).toFixed(6).replace(/0+$/, "").replace(/\.$/, ""); wdPreview();
    });
    $("vx-dep-btn").addEventListener("click", () => run("deposit"));
    $("vx-wd-btn").addEventListener("click", () => run("withdraw"));
    if (location.hash === "#withdraw") setTab("withdraw");
    depPreview(); showLast(); loadPosition();
    setInterval(() => { if (state.pos && state.pos.blocked_by === "cooldown") { const el = $("vx-pos-opens"); const left = cooldownLeft(); if (el) el.textContent = left > 0 ? `${utc(state.pos.unlock_at)} · in ${dur(left)}` : "open"; if (left <= 0) { state.pos.blocked_by = "recheck"; loadPosition(); } else updateButtons(); } }, 1000);
  });
})();
