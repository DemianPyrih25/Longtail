/* P1 creator bonds: "Bonded X%" badges on pages that do not own bond logic (docs/CONTRACTS.md section 8).
   - /book: each row of #rows gets the token's badge, or for a policy bought with a bond the bond share recorded
     onchain for that policy (BondCover). Rows are re-rendered by the page; processed rows are marked.
   - /protect: when a quote is shown (#q-meta "mint <mint> · ..."), #q-bond shows the token's badge and the
     first-loss split for the selected cover (bond first, then vault).
   Read-only: GET /web/api/bonds/badges and /web/api/bonds/{mint}. Fails silently when bonds are not readable. */
(function () {
  "use strict";
  const L = window.LIFELINE || {};
  const esc = L.esc || ((s) => String(s ?? ""));
  const usd = L.usd || ((r) => "$" + (Number(r) / 1e6).toFixed(2));
  const B58 = /^[1-9A-HJ-NP-Za-km-z]{32,44}$/;

  async function getJSON(url) {
    const r = await fetch(url);
    if (!r.ok) throw new Error("HTTP " + r.status);
    return r.json();
  }

  /* ------------------------------------------------------------------ /book rows */
  function bookRows() {
    const body = document.getElementById("rows");
    if (!body) return;
    let timer = null;
    async function run() {
      const rows = [...body.querySelectorAll("tr")].filter((tr) => !tr.dataset.bond && tr.querySelector('a[href^="/policy/"]'));
      if (!rows.length) return;
      const info = rows.map((tr) => {
        const a = tr.querySelector('a[href^="/policy/"]');
        const id = decodeURIComponent(a.getAttribute("href").slice(8));
        return { tr, a, mint: a.getAttribute("title") || "", policy: B58.test(id) ? id : null };
      });
      rows.forEach((tr) => (tr.dataset.bond = "1"));
      const mints = [...new Set(info.map((i) => i.mint).filter((m) => B58.test(m)))];
      const pols = [...new Set(info.map((i) => i.policy).filter(Boolean))];
      if (!mints.length && !pols.length) return;
      let d;
      try { d = await getJSON(`/web/api/bonds/badges?mints=${mints.join(",")}&policies=${pols.join(",")}`); } catch (e) { return; }
      for (const i of info) {
        const pc = i.policy && d.policies[i.policy];
        const mb = d.mints[i.mint];
        let html = "";
        if (pc && pc.amount > 0) {
          html = `<span class="chip good" title="Bond share fixed at purchase, paid first on PAYOUT (${esc(pc.status)})">bond ${esc(usd(pc.amount))}</span>`;
        } else if (mb && mb.bonded_bps > 0 && !pc) {
          html = `<span class="chip good" title="Current bond: free capital ${esc(usd(mb.free))} / per-token cap">${esc(mb.label)}</span>`;
        }
        if (html) i.a.insertAdjacentHTML("afterend", " " + html);
      }
    }
    new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(run, 150); }).observe(body, { childList: true });
    run();
  }

  /* ------------------------------------------------------------------ /protect quote */
  function protectQuote() {
    const meta = document.getElementById("q-meta"), box = document.getElementById("q-bond");
    if (!meta || !box) return;
    const cover = document.getElementById("cover");
    let last = "", timer = null;
    async function run() {
      const m = /mint\s+([1-9A-HJ-NP-Za-km-z]{32,44})/.exec(meta.textContent || "");
      const raw = cover ? Math.round(Number(cover.value) * 1e6) : 0;
      const key = m ? m[1] + ":" + raw : "";
      if (key === last) return;
      last = key;
      if (!m) { box.innerHTML = ""; return; }
      let b;
      try { b = await getJSON(`/web/api/bonds/${m[1]}` + (raw > 0 ? `?cover=${raw}` : "")); } catch (e) { box.innerHTML = ""; return; }
      if (key !== last) return;
      if (!b.exists) {
        if (b.supported !== true) { box.innerHTML = ""; return; }   // program without bonds: nothing to post
        box.innerHTML = `<span class="stat-chip">First loss<b>vault</b></span><span class="stat-chip">Bond<b>none</b></span> <a class="dim" href="/bonds?mint=${esc(m[1])}" style="font-size:12px">post a bond</a>`;
        return;
      }
      const c = b.creator || {};
      const who = c.verified ? `creator (${esc(c.role)})` : `posted by ${esc(L.short ? L.short(b.owner) : b.owner)}`;
      const split = b.for_cover
        ? `<span class="stat-chip">First loss<b>bond ${esc(usd(b.for_cover.from_bond))}</b></span><span class="stat-chip">Then<b>vault ${esc(usd(b.for_cover.from_vault))}</b></span>`
        : "";
      box.innerHTML = `<span class="chip good" title="free bond capital / per-token cap">${esc(b.label)}</span> ${split}
        <a class="dim" href="/bonds?mint=${esc(m[1])}" style="font-size:12px">bond ${esc(usd(b.free))} free · ${who}</a>`;
    }
    const kick = () => { clearTimeout(timer); timer = setTimeout(run, 250); };
    new MutationObserver(kick).observe(meta, { childList: true, characterData: true, subtree: true });
    if (cover) cover.addEventListener("change", kick);
    run();
  }

  document.addEventListener("DOMContentLoaded", () => { bookRows(); protectQuote(); });
})();
