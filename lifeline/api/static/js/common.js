/* Shared helpers for the Lifeline pages: formatting, toasts, Phantom wallet, sign-and-relay. */
(function () {
  "use strict";
  const L = (window.LIFELINE = window.LIFELINE || {});

  L.esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  L.usd = (raw, dp = 2) => (raw == null ? "—" : "$" + (Number(raw) / 1e6).toLocaleString("en-US", { minimumFractionDigits: dp, maximumFractionDigits: dp }));
  L.short = (a, n = 4) => (!a ? "—" : a.length <= 2 * n + 1 ? a : a.slice(0, n) + "…" + a.slice(-n));
  L.pct = (x, dp = 2) => (x == null ? "—" : (Number(x) * 100).toFixed(dp) + "%");
  L.utc = (t) => (t ? new Date(t * 1000).toISOString().slice(0, 16).replace("T", " ") + " UTC" : "—");
  L.explorerTx = (sig) => `https://explorer.solana.com/tx/${sig}${L.explorer_suffix || ""}`;
  L.explorerAddr = (a) => `https://explorer.solana.com/address/${a}${L.explorer_suffix || ""}`;

  L.toast = function (html, kind = "", ms = 7000) {
    const box = document.getElementById("toast");
    if (!box) return;
    const el = document.createElement("div");
    el.className = "toast " + kind;
    el.innerHTML = html;
    box.appendChild(el);
    setTimeout(() => el.remove(), ms);
  };

  L.api = async function (path, opts = {}) {
    const init = { method: opts.method || "GET", headers: {} };
    if (opts.body !== undefined) { init.method = opts.method || "POST"; init.headers["content-type"] = "application/json"; init.body = JSON.stringify(opts.body); }
    const r = await fetch(path, init);
    let data = null;
    try { data = await r.json(); } catch (e) { data = { error: `HTTP ${r.status}` }; }
    if (!r.ok) { const err = new Error((data && (data.error || data.detail && JSON.stringify(data.detail))) || `HTTP ${r.status}`); err.status = r.status; err.data = data; throw err; }
    return data;
  };

  document.addEventListener("click", (e) => {
    const c = e.target.closest("[data-copy]");
    if (!c) return;
    navigator.clipboard && navigator.clipboard.writeText(c.getAttribute("data-copy"));
    c.classList.add("done");
    setTimeout(() => c.classList.remove("done"), 1600);
  });

  /* ---------------------------------------------------------------- wallet (Phantom or any injected Solana provider) */
  L.provider = function () {
    if (window.phantom && window.phantom.solana) return window.phantom.solana;
    if (window.solana) return window.solana;
    return null;
  };
  L.wallet = null;
  function setWallet(pk) {
    L.wallet = pk;
    const btn = document.getElementById("wallet-btn"), lab = document.getElementById("wallet-label");
    if (btn && lab) { btn.classList.toggle("on", !!pk); lab.textContent = pk ? L.short(pk) : "Connect wallet"; }
    document.dispatchEvent(new CustomEvent("lifeline:wallet", { detail: pk }));
  }
  L.connect = async function () {
    const p = L.provider();
    if (!p) {
      L.toast('No Solana wallet found. Install <a href="https://phantom.app" target="_blank" rel="noopener">Phantom</a>, switch it to Devnet (Settings → Developer settings → Testnet mode), then reload.', "bad", 10000);
      return null;
    }
    const res = await p.connect();
    const pk = (res && res.publicKey ? res.publicKey : p.publicKey).toString();
    setWallet(pk);
    return pk;
  };
  L.disconnect = async function () { const p = L.provider(); try { p && (await p.disconnect()); } catch (e) {} setWallet(null); };
  document.addEventListener("DOMContentLoaded", () => {
    const btn = document.getElementById("wallet-btn");
    if (btn) btn.addEventListener("click", () => (L.wallet ? L.disconnect() : L.connect().catch((e) => L.toast(L.esc(e.message || e), "bad"))));
    const p = L.provider();
    if (p && p.connect) {
      p.connect({ onlyIfTrusted: true }).then((r) => setWallet((r && r.publicKey ? r.publicKey : p.publicKey).toString())).catch(() => {});
      if (p.on) p.on("accountChanged", (pk) => setWallet(pk ? pk.toString() : null));
    }
  });

  const b64ToBytes = (b64) => Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  const bytesToB64 = (u8) => { let s = ""; for (let i = 0; i < u8.length; i += 0x8000) s += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000)); return btoa(s); };

  /* Sign an unsigned base64 legacy transaction (built by the backend) with the wallet, then relay it to the
     program cluster through the backend, which waits for confirmation. Returns the signature. */
  L.signAndRelay = async function (txB64, onStep) {
    if (!window.solanaWeb3) throw new Error("wallet library not loaded");
    const p = L.provider();
    if (!p) throw new Error("no wallet");
    const tx = window.solanaWeb3.Transaction.from(b64ToBytes(txB64));
    onStep && onStep("sign");
    const signed = await p.signTransaction(tx);
    onStep && onStep("send");
    const raw = signed.serialize({ requireAllSignatures: true, verifySignatures: false });
    const res = await L.api("/web/api/send-tx", { body: { transaction: bytesToB64(raw) } });
    onStep && onStep("confirmed", res.signature);
    return res.signature;
  };
})();
