"""P1 integration: the P1 routers are registered by create_app, the nav links them on every page, and the bond
actions stay off while the deployed program has no bond instructions (devnet before the program upgrade)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from solders.pubkey import Pubkey

from lifeline import bonds as B
from lifeline.api.app import create_app
from lifeline.api.db import DB
from lifeline.api.service import Service
from lifeline.chain.fake import fake_from_signers
from lifeline.codec.keys import Signer
from tests.test_api_service import MINT, T0, FakeReserves, FakeResolver, fake_price

PID = Pubkey.from_string("FqqS8sjGb2Durn8z1z115DK4AzD9RuScwjZM4axdU2T2")


class SimRpc:
    def __init__(self, err=None, boom=False):
        self.err, self.boom, self.calls = err, boom, []

    def call(self, method, params, **_):
        self.calls.append(method)
        if self.boom:
            raise RuntimeError("rpc down")
        assert method == "simulateTransaction" and params[1]["sigVerify"] is False
        return {"value": {"err": self.err, "logs": []}}


def _chain(rpc):
    return SimpleNamespace(cluster="devnet", rpc=rpc, relayer=Signer.generate(), pid=PID)


def test_probe_reads_anchor_dispatch_error():
    assert B.program_supports_bonds(_chain(SimRpc({"InstructionError": [0, {"Custom": 101}]}))) is False
    assert B.program_supports_bonds(_chain(SimRpc({"InstructionError": [0, {"Custom": 3012}]}))) is True
    assert B.program_supports_bonds(_chain(SimRpc(boom=True))) is None
    assert B.program_supports_bonds(_chain(SimRpc("AccountNotFound"))) is None
    assert B.program_supports_bonds(SimpleNamespace(cluster="fake")) is True
    assert B.program_supports_bonds(SimpleNamespace(cluster="devnet", rpc=SimRpc(), relayer=None, pid=PID)) is None


@pytest.fixture
def client():
    pricing, settler = Signer.generate(), Signer.generate()
    chain = fake_from_signers(pricing, settler)
    chain.now = lambda: T0
    svc = Service(DB(":memory:"), chain, fake_price, pricing, settler, resolver=FakeResolver(),
                  reserves=FakeReserves(), rpc_factory=lambda: None)
    return TestClient(create_app(svc, loops=False))


@pytest.mark.parametrize("path,active", [("/vaults", "/vaults"), ("/bonds", "/bonds"), ("/gallery", "/gallery"),
                                         ("/book", "/book"), ("/protect", "/protect"), ("/proof", "/proof")])
def test_p1_pages_registered_and_in_nav(client, path, active):
    r = client.get(path)
    assert r.status_code == 200, path
    nav = r.text.split('<nav class="appnav"', 1)[1].split("</nav>", 1)[0]
    for href in ("/book", "/protect", "/policy", "/vaults", "/bonds", "/proof", "/gallery"):
        assert f'href="{href}"' in nav
    # the current page is marked for assistive tech and styled "on"; exactly one item is current
    assert f'href="{active}" aria-current="page"' in nav and nav.count('aria-current="page"') == 1
    # grouped navigation: Proof and Underwriters are disclosure buttons; the group holding the page is lit
    assert 'aria-controls="nav-menu-proof"' in nav and 'aria-controls="nav-menu-uw"' in nav
    group = {"/book": "proof", "/proof": "proof", "/gallery": "proof", "/vaults": "uw", "/bonds": "uw"}.get(active)
    if group:
        assert f'nav-trigger on" id="nav-btn-{group}"' in nav
    assert "Data by CoinGecko API" in r.text


def test_footer_links_p1_pages(client):
    t = client.get("/book").text
    foot = t.split('<footer class="footer"', 1)[1]          # the footer uses the app nav's names
    for href, label in (("/vaults", "Vaults"), ("/bonds", "Creator bonds"), ("/gallery", "Manipulation gallery")):
        assert f'<a href="{href}">{label}</a>' in foot


def test_bond_actions_off_until_program_has_bonds(client, monkeypatch):
    monkeypatch.setattr(B, "program_supports_bonds", lambda chain: False)
    t = client.get("/bonds").text
    assert 'id="post-btn"' not in t and 'id="withdraw-btn"' not in t
    assert "does not have the bond" in t and "upgrade pending" in t
    r = client.post("/web/api/bonds/tx", json={"action": "post", "owner": str(Pubkey.new_unique()), "mint": MINT,
                                              "amount_usdc": 25_000_000})
    assert r.status_code == 409 and "upgrade pending" in r.json()["error"]
    assert client.get(f"/web/api/bonds/{MINT}").json()["supported"] is False


def test_bond_actions_on_when_program_has_bonds(client):
    t = client.get("/bonds").text                     # fake chain: the program has bonds
    assert 'id="post-btn"' in t and 'id="bond-unsupported"' not in t
    assert client.get(f"/web/api/bonds/{MINT}").json()["supported"] is True


def test_vault_pnl_counts_bond_payments():
    from lifeline.api import vaults_page as VP
    z = "0" * 64
    pols = [{"pubkey": "P1", "flags": 0, "premium": 10_000_000, "premium_net": 9_000_000, "cover": 100_000_000,
             "status": 4, "evidence_commit": "ab" * 32},
            {"pubkey": "P2", "flags": 0, "premium": 10_000_000, "premium_net": 9_000_000, "cover": 100_000_000,
             "status": 2, "evidence_commit": z}]
    plain = VP.policy_pnl(pols, 1000)
    assert plain["live"]["net"] == 18_000_000 - 100_000_000 and plain["total"]["bond_recovered"] == 0
    bonded = VP.policy_pnl(pols, 1000, {"P1": 40_000_000, "P2": 5})   # only PAYOUT/CLAIMED policies count
    assert bonded["live"]["bond_recovered"] == 40_000_000
    assert bonded["total"]["net"] == 18_000_000 - 100_000_000 + 40_000_000
    chain = SimpleNamespace(bond_covers_many=lambda keys: {"P1": {"amount": 40_000_000, "status": 1},
                                                           "P9": {"amount": 7, "status": 0}})
    assert VP._bond_paid(chain, [{"pubkey": "P1"}]) == {"P1": 40_000_000}
    assert VP._bond_paid(SimpleNamespace(), [{"pubkey": "P1"}]) == {}
