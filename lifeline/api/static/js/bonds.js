/* /bonds: load a token's bond, post or withdraw with the wallet (backend builds the tx, wallet signs, backend relays),
   and list every Bond account of the program. All figures come from the program's own accounts. */
(function () {
  "use strict";
  const L = window.LIFELINE, B = window.BONDS || {};
  const $ = (id) => document.getElementById(id);
  const esc = L.esc;
  const state = { mint: null, bond: null, busy: false };

  function amountRaw() {
    const v = Number($("bond-amount").value);
    return Number.isFinite(v) && v > 0 ? Math.round(v * 1e6) : 0;
  }
  function addr(a) { return a ? `<a class="mono" href="${L.explorerAddr(a)}" target="_blank" rel="noopener" title="${esc(a)}">${esc(L.short(a, 6))}</a>` : "—"; }
  function mainnetAddr(a) { return a ? `<a class="mono" href="https://explorer.solana.com/address/${esc(a)}" target="_blank" rel="noopener" title="${esc(a)}">${esc(L.short(a, 6))}</a>` : "—"; }
  function poster(b) {
    const c = b.creator || {};
    if (c.verified) return `${addr(b.owner)} <span class="chip good" title="The posting wallet is the token's ${esc(c.role)} on mainnet">creator · ${esc(c.role)}</span>`;
    return `posted by ${addr(b.owner)}${c.checked ? "" : ' <span class="dim" title="mainnet RPC not readable">(creator not checked)</span>'}`;
  }
  function badge(b) { return b && b.exists ? `<span class="chip good" title="free bond capital / per-token cap">${esc(b.label)}</span>` : '<span class="chip na">No bond</span>'; }

  const CAN_ACT = !!$("post-btn");   // false while the deployed program has no bond instructions

  function updateButtons() {
    if (!CAN_ACT) return;
    const b = state.bond, w = L.wallet, amt = amountRaw(), now = Math.floor(Date.now() / 1000);
    let canPost = !!state.mint && amt >= (B.min_post_usdc || 10) * 1e6, canW = false, why = "";
    if (!state.mint) why = "Load a token to post or withdraw.";
    else if (!w) why = "Connect a wallet to post or withdraw.";
    else if (b && b.exists && b.owner !== w && (b.amount > 0 || b.reserved > 0)) { canPost = false; why = `This bond belongs to ${L.short(b.owner)}; only that wallet can add or withdraw.`; }
    else if (amt < (B.min_post_usdc || 10) * 1e6) why = `A post is at least ${B.min_post_usdc} test USDC.`;
    if (b && b.exists && w === b.owner) {
      if (b.free <= 0) why = why || "Nothing to withdraw: all bond capital is reserved by open policies.";
      else if (now < b.withdraw_after) why = why || `Withdraw opens ${L.utc(b.withdraw_after)} (cooldown after the latest post).`;
      else if (amt > b.free) why = why || `At most ${L.usd(b.free)} is free to withdraw.`;
      else canW = amt > 0;
    }
    $("post-btn").disabled = state.busy || !canPost || !w;
    $("withdraw-btn").disabled = state.busy || !canW;
    $("bond-why").textContent = why;
  }

  function renderBond(b) {
    state.bond = b;
    $("bond-badge").innerHTML = badge(b);
    $("bond-title").textContent = "Bond status";
    $("bond-sub").innerHTML = `token ${mainnetAddr(b.token_mint || state.mint)} · ${esc(b.cluster || L.cluster)}`;
    const set = (id, html) => ($(id).innerHTML = html);
    if (!b.exists) {
      ["b-amount", "b-reserved", "b-free", "b-paid", "b-owner", "b-after", "b-acct"].forEach((id) => set(id, "—"));
      set("b-cap", L.usd(b.per_token_cap));
      $("bond-sub").innerHTML += " · no bond posted yet";
    } else {
      set("b-amount", L.usd(b.amount) + " test USDC");
      set("b-reserved", L.usd(b.reserved));
      set("b-free", L.usd(b.free));
      set("b-cap", L.usd(b.per_token_cap));
      set("b-paid", L.usd(b.paid_total));
      set("b-owner", poster(b));
      set("b-after", L.utc(b.withdraw_after));
      set("b-acct", addr(b.pubkey));
    }
    updateButtons();
  }

  async function loadBond(mint) {
    mint = (mint || "").trim();
    if (!mint) return;
    state.mint = mint;
    $("bond-sub").textContent = "Reading…";
    try {
      renderBond(await L.api("/web/api/bonds/" + encodeURIComponent(mint)));
      history.replaceState(null, "", "/bonds?mint=" + encodeURIComponent(mint));
    } catch (e) {
      state.mint = null; state.bond = null;
      $("bond-sub").textContent = "Could not read: " + (e.message || e);
      updateButtons();
    }
  }

  async function loadList(fresh) {
    const body = $("bonds-rows");
    try {
      const d = await L.api("/web/api/bonds" + (fresh ? "?fresh=1" : ""));
      body.innerHTML = d.bonds.map((b) => `<tr>
        <td><a href="/bonds?mint=${encodeURIComponent(b.token_mint)}" data-mint="${esc(b.token_mint)}" class="mono">${esc(L.short(b.token_mint, 5))}</a></td>
        <td>${badge(b)}</td><td class="num">${L.usd(b.amount)}</td><td class="num">${L.usd(b.reserved)}</td><td class="num">${L.usd(b.paid_total)}</td>
        <td>${poster(b)}</td><td>${addr(b.pubkey)}</td></tr>`).join("")
        || `<tr><td colspan="7" class="dim">No bond has been posted on ${esc(d.cluster)} yet.</td></tr>`;
      body.querySelectorAll("a[data-mint]").forEach((a) => a.addEventListener("click", (ev) => {
        ev.preventDefault(); $("bond-mint").value = a.dataset.mint; loadBond(a.dataset.mint); window.scrollTo({ top: 0, behavior: "smooth" });
      }));
    } catch (e) {
      body.innerHTML = `<tr><td colspan="7" class="dim">Bonds unavailable: ${esc(e.message || e)}</td></tr>`;
    }
  }

  async function act(action) {
    if (!L.wallet && !(await L.connect())) return;
    const amt = amountRaw();
    const btn = $(action === "post" ? "post-btn" : "withdraw-btn");
    const label = btn.textContent;
    state.busy = true; updateButtons();
    btn.innerHTML = `<span class="spinner"></span> Building…`;
    try {
      const d = await L.api("/web/api/bonds/tx", { body: { action, owner: L.wallet, mint: state.mint, amount_usdc: amt } });
      btn.innerHTML = `<span class="spinner"></span> Waiting for signature…`;
      const sig = await L.signAndRelay(d.transaction, (s) => { if (s === "send") btn.innerHTML = `<span class="spinner"></span> Confirming…`; });
      L.toast(`${action === "post" ? "Bond posted" : "Bond withdrawn"}: ${esc(L.usd(amt))} test USDC. <a href="${L.explorerTx(sig)}" target="_blank" rel="noopener">tx ${esc(L.short(sig, 6))}</a>`, "good");
      await loadBond(state.mint);
      loadList(true);
    } catch (e) {
      L.toast(`${action === "post" ? "Post" : "Withdraw"} failed: ${esc(e.message || e)}`, "bad", 12000);
    } finally {
      state.busy = false; btn.textContent = label; updateButtons();
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    $("bond-mint-form").addEventListener("submit", (ev) => { ev.preventDefault(); loadBond($("bond-mint").value); });
    if (CAN_ACT) {
      $("bond-amount").addEventListener("input", updateButtons);
      $("post-btn").addEventListener("click", () => act("post"));
      $("withdraw-btn").addEventListener("click", () => act("withdraw"));
    }
    document.addEventListener("lifeline:wallet", updateButtons);
    if (B.prefill_mint) loadBond(B.prefill_mint);
    loadList(false);
    updateButtons();
  });
})();
