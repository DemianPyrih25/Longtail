"""Manipulation checks (REFUSE 201-205). Pure functions of the bundle, the series and one episode.

A sell is a trade whose `from_token_address` is the covered mint (CoinGecko's `kind` is ignored). Shares are
measured on covered-token quantity, not USD, because USD values collapse during the crash itself.
Every check is always evaluated and recorded (fired / applicable / established, metrics, wallets, txs), even
after another check fired, so the evidence shows the full picture.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from . import rules as R
from .numeric import ctx, ppm, qprice, qstr
from .series import Series, hour_floor
from .triggers import Episode
from .types import EvidenceBundle, Trade

CODE_NAMES = {201: "R_DOMINANT_SELLER", 202: "R_SELF_DEALING", 203: "R_CROSS_POOL_DIVERGENCE",
              204: "R_SPIKE_AND_REVERT", 205: "R_ANOMALOUS_ONLY"}


@dataclass
class CheckResult:
    numeric: int
    episode: int
    applicable: bool
    fired: bool
    established: bool = True               # False: a data gap means the check could not be fully evaluated
    metrics: dict[str, int | str | None] = field(default_factory=dict)
    facts: dict = field(default_factory=dict)
    wallets: list[str] = field(default_factory=list)
    tx_sigs: list[str] = field(default_factory=list)
    pending: bool = False                  # needs more lookahead data (only before the final attempt)

    def to_public(self) -> dict:
        return {"code": CODE_NAMES[self.numeric], "numeric": self.numeric, "episode": self.episode,
                "applicable": self.applicable, "fired": self.fired, "established": self.established,
                "metrics": dict(sorted(self.metrics.items())), "facts": self.facts,
                "wallets": self.wallets, "tx_sigs": self.tx_sigs}


def cw_trades(bundle: EvidenceBundle, ep: Episode, pools: set[str] | None = None) -> list[Trade]:
    lo, hi = ep.cw
    return [t for t in bundle.trades if lo <= t.block_ts <= hi and (pools is None or t.pool in pools)]


def _sells(trades: list[Trade], *, include_anomalous: bool) -> list[Trade]:
    return [t for t in trades if t.side == "sell" and (include_anomalous or not t.is_anomalous) and t.token_qty > 0]


def _by_wallet(sells: list[Trade]) -> dict[str, Decimal]:
    out: dict[str, Decimal] = defaultdict(Decimal)
    for t in sells:
        out[t.wallet] += t.token_qty
    return out


def _sigs(trades: list[Trade], wallet: str | None = None, limit: int = 10) -> list[str]:
    seen: list[str] = []
    for t in trades:
        if (wallet is None or t.wallet == wallet) and t.tx_hash not in seen:
            seen.append(t.tx_hash)
        if len(seen) >= limit:
            break
    return seen


def ranked_sellers(sells: list[Trade]) -> list[tuple[str, Decimal]]:
    return sorted(_by_wallet(sells).items(), key=lambda kv: (-kv[1], kv[0]))


# ------------------------------------------------------------------------------------------------ 201
def _material(e, mint: str) -> bool:
    if e.asset == mint:
        return e.amount_raw > 0
    if e.asset == "SOL":
        return e.amount_raw >= R.FUND_MIN_LAMPORTS
    if e.asset in R.STABLE_MINTS:
        return e.amount_raw >= R.FUND_MIN_STABLE_RAW
    return False


def seller_entities(bundle: EvidenceBundle, sellers: list[str], before_ts: int) -> tuple[dict[str, str], list[dict]]:
    """Union-find over transfers between CW sellers (covered mint any amount, >= 0.05 SOL, >= 10 USDC/USDT) at or
    before `before_ts`. Returns (wallet -> entity id = smallest member) and the linking edges."""
    parent = {w: w for w in sellers}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    links = []
    for e in bundle.transfers:
        if e.src in parent and e.dst in parent and e.src != e.dst and e.block_ts <= before_ts \
                and _material(e, bundle.policy.mint):
            a, b = find(e.src), find(e.dst)
            if a != b:
                parent[max(a, b)] = min(a, b)
            links.append({"src": e.src, "dst": e.dst, "asset": e.asset, "amount_raw": str(e.amount_raw),
                          "block_ts": e.block_ts, "tx_sig": e.tx_sig})
    return {w: find(w) for w in sellers}, links


def dominant_seller(bundle: EvidenceBundle, ep: Episode) -> CheckResult:
    """201: one seller entity (a wallet, or wallets linked by transfers among themselves) > 50% of CW sells."""
    tr = cw_trades(bundle, ep)
    sells = _sells(tr, include_anomalous=False)
    res = CheckResult(201, ep.index, applicable=len(sells) >= R.DS_MIN_SELLS, fired=False)
    total = sum((t.token_qty for t in sells), Decimal(0))
    ranked = ranked_sellers(sells)
    res.metrics = {"threshold_ppm": R.DS_SHARE_PPM, "n_sells": len(sells), "n_sellers": len(ranked),
                   "total_sell_qty": qstr(total), "share_ppm": None, "top_wallet_share_ppm": None}
    if not res.applicable or total == 0:
        res.applicable = False
        return res
    with ctx():
        ent, links = seller_entities(bundle, [w for w, _ in ranked], ep.cw[1])
        by_ent: dict[str, Decimal] = defaultdict(Decimal)
        for w, q in ranked:
            by_ent[ent[w]] += q
        top_e, qty = sorted(by_ent.items(), key=lambda kv: (-kv[1], kv[0]))[0]
        members = sorted((w for w in ent if ent[w] == top_e), key=lambda w: (-_by_wallet(sells)[w], w))
        share = ppm(qty, total) or 0
        res.metrics["share_ppm"] = share
        res.metrics["top_wallet_share_ppm"] = ppm(ranked[0][1], total)
        res.fired = share > R.DS_SHARE_PPM
        res.facts = {"top_sellers": [{"wallet": w, "share_ppm": ppm(q, total), "qty": qstr(q),
                                      "n_sells": sum(1 for t in sells if t.wallet == w)} for w, q in ranked[:5]],
                     "entity": {"id": top_e, "wallets": members, "share_ppm": share,
                                "links": [lk for lk in links if lk["src"] in members and lk["dst"] in members][:20]},
                     "seller_is_creator": any(w in bundle.policy.terms.creators for w in members)}
    res.wallets = members
    res.tx_sigs = _sigs([t for t in sells if t.wallet in set(members)])
    return res


# ------------------------------------------------------------------------------------------------ 202
def funding_links(bundle: EvidenceBundle, wallet: str, before_ts: int) -> list[dict]:
    """One-hop funding links into `wallet` from the buyer or a creator, at or before `before_ts`."""
    buyer = bundle.policy.buyer
    creators = set(bundle.policy.terms.creators)
    links = []
    for e in bundle.transfers:
        if e.dst != wallet or e.block_ts > before_ts or e.src == wallet:
            continue
        if e.asset == "SOL":
            big = e.amount_raw >= R.FUND_MIN_LAMPORTS
        elif e.asset in R.STABLE_MINTS:
            big = e.amount_raw >= R.FUND_MIN_STABLE_RAW
        else:
            big = False
        if not big:
            continue
        if e.src == buyer:
            rel = "buyer_funded"
        elif e.src in creators:
            rel = "creator_funded"
        else:
            continue
        links.append({"relation": rel, "src": e.src, "dst": e.dst, "asset": e.asset,
                      "amount_raw": str(e.amount_raw), "block_ts": e.block_ts, "tx_sig": e.tx_sig})
    links.sort(key=lambda x: (x["block_ts"], x["tx_sig"]))
    return links


FUNDING_SCAN_KEY = "funding_scan"          # TermsDoc key that pins the 202 funding-scan version (default 1)


def funding_version(policy) -> int:  # noqa: ANN001 - PolicyView
    """202 funding-scan version pinned by the policy's TermsDoc (`"funding_scan": 2`); 1 when absent, so every
    policy settled before v2 existed re-verifies with v1."""
    raw = getattr(policy.terms, "raw", None) or {}
    try:
        return 2 if int(raw.get(FUNDING_SCAN_KEY, 1)) >= 2 else 1
    except (TypeError, ValueError):
        return 1


def self_dealing(bundle: EvidenceBundle, ep: Episode) -> CheckResult:
    if funding_version(bundle.policy) >= 2:
        return self_dealing_v2(bundle, ep)
    tr = cw_trades(bundle, ep)
    sells = _sells(tr, include_anomalous=True)
    total = sum((t.token_qty for t in sells), Decimal(0))
    res = CheckResult(202, ep.index, applicable=total > 0, fired=False)
    res.metrics = {"threshold_ppm": R.SD_OWN_MIN_PPM, "linked_share_ppm": 0, "total_sell_qty": qstr(total)}
    if not res.applicable:
        return res
    buyer = bundle.policy.buyer
    linked: dict[str, dict] = {}
    for w, q in ranked_sellers(sells):
        rel: list[dict] = []
        if w == buyer:
            rel.append({"relation": "buyer"})
        rel += funding_links(bundle, w, ep.cw[1])
        if rel:
            linked[w] = {"wallet": w, "qty": q, "links": rel}
    lq = sum((v["qty"] for v in linked.values()), Decimal(0))
    share = ppm(lq, total) or 0
    res.metrics["linked_share_ppm"] = share
    res.fired = share >= R.SD_OWN_MIN_PPM
    scans = {s.wallet: s for s in bundle.scans}
    scanned = [w for w, _ in ranked_sellers(sells)[:R.FUND_SCAN_MAX_SELLERS]
               if (ppm(_by_wallet(sells)[w], total) or 0) >= R.FUND_SCAN_MIN_SHARE_PPM]
    missing = [w for w in scanned if w != buyer and (w not in scans or not scans[w].complete)]
    res.established = res.fired or not missing
    res.facts = {"linked": [{"wallet": v["wallet"], "share_ppm": ppm(v["qty"], total), "links": v["links"]}
                            for v in sorted(linked.values(), key=lambda x: (-x["qty"], x["wallet"]))],
                 "scanned_sellers": scanned, "unscanned_sellers": missing,
                 "creators_known": bool(bundle.policy.terms.creators)}
    res.wallets = sorted(linked)
    res.tx_sigs = _sigs([t for t in sells if t.wallet in linked]) + \
        [lk["tx_sig"] for v in linked.values() for lk in v["links"] if "tx_sig" in lk][:10]
    return res


# 202 v2: the funding scan also reads each seller's first transactions (lifeline.rpc.funding.scan_funding_v2) and
# the seller's transfers to the buyer. Links (one hop, at or before the CW end, material amounts as for 201):
#   buyer           the seller is the policy buyer
#   buyer_funded    buyer -> seller (SOL / wSOL >= 0.05, USDC / USDT >= 10, or any amount of the covered token)
#   creator_funded  creator -> seller (same amounts)
#   funded_buyer    seller -> buyer (same amounts): the buyer is funded by a crash seller
# Every link carries the funder, the receiving wallet, asset, raw amount, block time, slot and tx signature.
def _material_v2(e, mint: str) -> bool:
    if e.asset == R.SOL_MINT:
        return e.amount_raw >= R.FUND_MIN_LAMPORTS
    return _material(e, mint)


def funding_links_v2(bundle: EvidenceBundle, wallet: str, before_ts: int) -> list[dict]:
    from ..rpc.funding import NULL_BUYERS
    buyer = bundle.policy.buyer
    has_buyer = bool(buyer) and buyer not in NULL_BUYERS
    creators = set(bundle.policy.terms.creators)
    links = []
    for e in bundle.transfers:
        if e.block_ts > before_ts or e.src == e.dst or not _material_v2(e, bundle.policy.mint):
            continue
        if e.dst == wallet and has_buyer and e.src == buyer:
            rel = "buyer_funded"
        elif e.dst == wallet and e.src in creators:
            rel = "creator_funded"
        elif e.src == wallet and has_buyer and e.dst == buyer:
            rel = "funded_buyer"
        else:
            continue
        links.append({"relation": rel, "src": e.src, "dst": e.dst, "asset": e.asset, "amount_raw": str(e.amount_raw),
                      "block_ts": e.block_ts, "slot": e.slot, "tx_sig": e.tx_sig})
    links.sort(key=lambda x: (x["block_ts"], x["tx_sig"], x["relation"], x["src"], x["dst"], x["asset"]))
    return links


def first_funder(bundle: EvidenceBundle, wallet: str, before_ts: int) -> dict | None:
    """The earliest SOL transfer into `wallet` (its funding), only meaningful when the scan reached the origin."""
    ins = [e for e in bundle.transfers if e.dst == wallet and e.asset in ("SOL", R.SOL_MINT) and e.block_ts <= before_ts]
    if not ins:
        return None
    e = min(ins, key=lambda e: (e.block_ts, e.slot, e.tx_sig, e.src, e.amount_raw))
    return {"funder": e.src, "asset": e.asset, "amount_raw": str(e.amount_raw), "block_ts": e.block_ts,
            "slot": e.slot, "tx_sig": e.tx_sig}


def self_dealing_v2(bundle: EvidenceBundle, ep: Episode) -> CheckResult:
    from ..rpc.funding import NULL_BUYERS, FundingScan
    tr = cw_trades(bundle, ep)
    sells = _sells(tr, include_anomalous=True)
    total = sum((t.token_qty for t in sells), Decimal(0))
    res = CheckResult(202, ep.index, applicable=total > 0, fired=False)
    res.metrics = {"threshold_ppm": R.SD_OWN_MIN_PPM, "linked_share_ppm": 0, "total_sell_qty": qstr(total),
                   "scan_version": 2}
    if not res.applicable:
        return res
    buyer = bundle.policy.buyer
    cw_end = ep.cw[1]
    ranked = ranked_sellers(sells)
    by_w = dict(ranked)
    linked: dict[str, dict] = {}
    for w, q in ranked:
        rel: list[dict] = []
        if w == buyer:
            rel.append({"relation": "buyer"})
        rel += funding_links_v2(bundle, w, cw_end)
        if rel:
            linked[w] = {"wallet": w, "qty": q, "links": rel}
    lq = sum((v["qty"] for v in linked.values()), Decimal(0))
    share = ppm(lq, total) or 0
    res.metrics["linked_share_ppm"] = share
    res.fired = share >= R.SD_OWN_MIN_PPM
    scans = {s.wallet: s for s in bundle.scans}
    scanned = [w for w, _ in ranked[:R.FUND_SCAN_MAX_SELLERS] if (ppm(by_w[w], total) or 0) >= R.FUND_SCAN_MIN_SHARE_PPM]
    missing = [w for w in scanned if w != buyer and
               (not isinstance(scans.get(w), FundingScan) or not scans[w].complete)]
    res.established = res.fired or not missing
    funding = []
    for w in scanned:
        s = scans.get(w)
        if w == buyer or not isinstance(s, FundingScan):
            continue
        funding.append({"wallet": w, "share_ppm": ppm(by_w[w], total), "complete": s.complete,
                        "txs_scanned": s.txs_scanned, "origin_reached": s.origin_reached,
                        "first_sig": s.first_sig,
                        "first_funder": first_funder(bundle, w, cw_end) if s.complete and s.origin_reached else None})
    res.facts = {"scan_version": 2,
                 "linked": [{"wallet": v["wallet"], "share_ppm": ppm(v["qty"], total), "links": v["links"]}
                            for v in sorted(linked.values(), key=lambda x: (-x["qty"], x["wallet"]))],
                 "scanned_sellers": scanned, "unscanned_sellers": missing, "funding": funding,
                 "creators_known": bool(bundle.policy.terms.creators),
                 "buyer_checked": bool(buyer) and buyer not in NULL_BUYERS}
    res.wallets = sorted(linked)
    link_sigs: list[str] = []
    for v in sorted(linked.values(), key=lambda x: (-x["qty"], x["wallet"])):
        for lk in v["links"]:
            if "tx_sig" in lk and lk["tx_sig"] not in link_sigs:
                link_sigs.append(lk["tx_sig"])
    res.tx_sigs = _sigs([t for t in sells if t.wallet in linked]) + link_sigs[:10]
    return res


# ------------------------------------------------------------------------------------------------ 203
def cross_pool_divergence(bundle: EvidenceBundle, series: Series, ep: Episode, threshold_ppm: int) -> CheckResult:
    pools = sorted(series.weights)
    res = CheckResult(203, ep.index, applicable=len(pools) >= 2, fired=False)
    res.metrics = {"threshold_ppm": R.DIV_MIN_WEIGHT_PPM, "healthy_ratio_ppm": R.DIV_HEALTHY_RATIO_PPM,
                   "healthy_weight_ppm": 0, "n_pools": len(pools)}
    if not res.applicable:
        return res
    tot_w = sum(series.weights.values())
    b0, b1 = ep.trigger_at, ep.trigger_at + R.HOUR
    look = [b for b in (b0, b1) if b <= series.horizon]
    crashed, healthy, per = [], [], []
    windows = [w for w in bundle.trade_windows if w.from_ts <= b0 - R.ACTIVITY_PAD_S and w.to_ts >= b0]
    for p in pools:
        ps = series.pools[p]
        r = {b: ps.ratio(b, series.ref_boundary) for b in look}
        nw = ppm(series.weights[p], tot_w) or 0
        n_act = sum(1 for t in bundle.trades if t.pool == p and not t.is_anomalous
                    and b0 - R.ACTIVITY_PAD_S <= t.block_ts <= b0 + R.ACTIVITY_PAD_S)
        is_crashed = r.get(b0) is not None and r[b0] <= threshold_ppm
        is_healthy = (not is_crashed and all(v is not None and v > R.DIV_HEALTHY_RATIO_PPM for v in r.values())
                      and n_act >= R.DIV_ACTIVE_MIN_TRADES)
        (crashed if is_crashed else healthy if is_healthy else []).append(p)
        per.append({"pool": p, "weight_ppm": nw, "ratio_ppm": [r.get(b) for b in look], "active_trades": n_act,
                    "crashed": is_crashed, "healthy": is_healthy})
    hw = sum(ppm(series.weights[p], tot_w) or 0 for p in healthy)
    res.metrics["healthy_weight_ppm"] = hw
    res.fired = bool(crashed) and hw >= R.DIV_MIN_WEIGHT_PPM
    res.established = bool(windows) or res.fired
    res.pending = len(look) < 2
    res.facts = {"pools": per, "crashed": crashed, "healthy": healthy, "boundaries": look}
    res.wallets = []
    return res


# ------------------------------------------------------------------------------------------------ 204
def spike_and_revert(bundle: EvidenceBundle, series: Series, ep: Episode, threshold_ppm: int) -> CheckResult:
    res = CheckResult(204, ep.index, applicable=True, fired=False)
    after = [b for b in series.boundaries if ep.trigger_at < b <= series.horizon and series.traded(b)]
    nxt = after[:R.SR_LOOKAHEAD_TRADED_HOURS]
    ratios = [series.ratio.get(b) for b in nxt]
    res.fired = any(r is not None and r >= R.SR_REVERT_RATIO_PPM for r in ratios)
    hold_done = series.horizon >= ep.trigger_at + R.TRIGGER_HOLD_S
    res.pending = not res.fired and len(nxt) < R.SR_LOOKAHEAD_TRADED_HOURS and not hold_done
    res.metrics = {"threshold_ppm": R.SR_REVERT_RATIO_PPM, "trigger_ratio_ppm": series.ratio.get(ep.trigger_at),
                   "max_next_ratio_ppm": max((r for r in ratios if r is not None), default=None),
                   "traded_hours_seen": len(nxt)}
    res.facts = {"next_traded_boundaries": nxt, "next_ratio_ppm": ratios}
    # printing wallets: sellers in the trigger hour, ranked by quantity
    hour = [t for t in bundle.trades if ep.trigger_at - R.HOUR < t.block_ts <= ep.trigger_at]
    sells = _sells(hour, include_anomalous=True)
    res.wallets = [w for w, _ in ranked_sellers(sells)[:5]]
    res.tx_sigs = _sigs(sorted(sells, key=lambda t: (-t.token_qty, t.tx_hash)))
    return res


# ------------------------------------------------------------------------------------------------ 205
def anomalous_only(bundle: EvidenceBundle, series: Series, ep: Episode, threshold_ppm: int) -> CheckResult:
    res = CheckResult(205, ep.index, applicable=False, fired=False)
    b_star = ep.trigger_at
    crashed = [p for p in sorted(series.weights)
               if (r := series.pools[p].ratio(b_star, series.ref_boundary)) is not None and r <= threshold_ppm]
    if not crashed:
        crashed = sorted(series.weights)
    tr = cw_trades(bundle, ep, set(crashed))
    all_sells = _sells(tr, include_anomalous=True)
    total = sum((t.token_qty for t in all_sells), Decimal(0))
    flagged = sum((t.token_qty for t in all_sells if t.is_anomalous), Decimal(0))
    flagged_share = ppm(flagged, total) if total else None
    res.metrics = {"threshold_ppm": threshold_ppm, "flagged_share_threshold_ppm": R.AO_FLAGGED_SHARE_PPM,
                   "flagged_sell_share_ppm": flagged_share, "min_ratio_without_anomalous_ppm": None,
                   "n_anomalous": sum(1 for t in tr if t.is_anomalous), "n_trades": len(tr)}
    if not tr:
        return res
    res.applicable = True
    pre_b = hour_floor(ep.cw[0])
    evals = [b for b in series.boundaries if max(bundle.policy.start_ts, ep.cs - R.HOUR) < b <= b_star]
    by_pool: dict[str, list[Trade]] = defaultdict(list)
    for t in tr:
        if not t.is_anomalous and t.price_usd > 0:
            by_pool[t.pool].append(t)
    tot_w = sum(series.weights.values())
    na_ratios: list[int | None] = []
    with ctx():
        for b in evals:
            num = Decimal(0)
            for p, w in sorted(series.weights.items()):
                c = series.pools[p].clean.get(b)
                if p in crashed:
                    last = [t for t in by_pool.get(p, []) if t.block_ts <= b]
                    c = last[-1].price_usd if last else series.pools[p].clean.get(pre_b, c)
                if c is None:
                    c = Decimal(0)
                num += Decimal(w) * c
            na_ratios.append(ppm(qprice(num / Decimal(tot_w)), series.ref_price) if tot_w else None)
    known = [r for r in na_ratios if r is not None]
    min_na = min(known) if known else None
    res.metrics["min_ratio_without_anomalous_ppm"] = min_na
    no_trigger_without = bool(known) and all(r > threshold_ppm for r in known)
    res.fired = no_trigger_without or (flagged_share is not None and flagged_share >= R.AO_FLAGGED_SHARE_PPM)
    res.facts = {"crashed_pools": crashed, "boundaries": evals, "ratio_without_anomalous_ppm": na_ratios}
    an = [t for t in tr if t.is_anomalous]
    res.wallets = [w for w, _ in ranked_sellers(_sells(an, include_anomalous=True))[:5]]
    res.tx_sigs = _sigs(an)
    return res
