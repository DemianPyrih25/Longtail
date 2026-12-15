"""The landing page "/" (templates/landing.html): no app nav, two entry buttons, real service values only,
REPLAY labels on replay cases, attribution; and the book still served at /book."""
from __future__ import annotations

import re

from lifeline.api import pages
from tests.test_api_service import BUYER, MINT, T0
from tests.test_web_pages import YOUNG, SELLER, _buy, env  # noqa: F401  (pytest fixture)


def _stat(text: str, name: str) -> str:
    m = re.search(rf'data-stat="{name}"><span class="num" data-count="([^"]*)"', text)
    assert m, name
    return m.group(1)


def test_landing_is_served_without_app_nav_and_with_both_entries(env):
    r = env.client.get("/")
    assert r.status_code == 200
    t = r.text
    head = t.split("<header", 1)[1].split("</header>", 1)[0]
    for link in ('href="/book"', 'href="/proof"', 'href="/vaults"', 'href="/bonds"', 'href="/policy"'):
        assert link not in head, link                       # logo + two buttons only, no nav bar
    assert 'class="nav' not in t
    for mode, label in (("wallet", "Connect wallet"), ("demo", "Try the demo")):
        assert t.count(f'data-entry="{mode}"') == 3, mode    # header, hero, final CTA
        assert label in t
    assert "Data by CoinGecko API" in t
    assert "/static/js/entry.js" in t and "/static/js/landing.js" in t


def test_landing_stats_are_the_service_values(env):
    _buy(env)
    env.svc.create_quote(YOUNG, BUYER, 50_000_000, now=env.now)        # a 1001 refusal
    s = env.svc.stats()
    t = env.client.get("/").text
    assert s["quotes"] == 2 and s["refusals"] == 1
    assert int(_stat(t, "signed")) == s["quotes"] - s["refusals"] == 1   # refusals are never signed
    assert int(_stat(t, "refusals")) == s["refusals"] == 1
    assert int(_stat(t, "policies")) == s["policies"] == 1
    assert int(_stat(t, "commits")) == s["book"]["onchain"]
    # the quote card and the refusal card come from the book, not from samples
    assert "Q_TOO_YOUNG" in t and "1001" in t


def test_landing_without_data_shows_dashes_not_samples(env, tmp_path, monkeypatch):
    monkeypatch.setattr(pages, "ROOT", tmp_path)            # no calibration artifact, no recorded verify run
    t = env.client.get("/").text
    assert re.search(r'data-stat="crashes">\s*—', t)
    assert "Data by CoinGecko API" in t


def test_landing_replay_cases_are_labelled(env):
    q1, _ = _buy(env)
    q2, _ = _buy(env)
    env.resolver.script[MINT] = [(1, 0), (3, 201)]
    env.now = T0 + 86_400 + 15 * 60
    out = env.svc.settle_once(now=env.now)
    assert {o["verdict"] for o in out} == {"PAYOUT", "REFUSE"}
    for q in (q1, q2):                                       # mark both as REPLAY policies once decided
        env.svc.db.update("quotes", "quote_id", q["quote_id"], {"flags": 1})
    t = env.client.get("/").text
    payout = t.split('id="payout"', 1)[1].split('id="settle"', 1)[0]
    refuse = t.split('class="pin refuse-pin"', 1)[1].split('id="quote"', 1)[0]
    assert 'class="chip replay"' in payout and "PAYOUT" in payout and "Data by CoinGecko API" in payout
    assert 'class="chip replay"' in refuse and "REFUSE 201" in refuse and SELLER in refuse


def test_book_moved_to_book_route_and_assets_served(env):
    _buy(env)
    r = env.client.get("/book")
    assert r.status_code == 200 and "Public forward book" in r.text
    assert "Public forward book" not in env.client.get("/").text
    js = env.client.get("/static/js/entry.js")
    assert js.status_code == 200 and "LifelineEntry" in js.text and "lifeline_entry" in js.text
    assert env.client.get("/static/js/landing.js").status_code == 200
    assert env.client.get("/static/css/landing.css").status_code == 200
