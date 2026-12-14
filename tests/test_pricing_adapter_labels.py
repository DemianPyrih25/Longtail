"""Refusals on the public book carry the version of the model that refused them (not a hard-coded default)."""
from __future__ import annotations

from types import SimpleNamespace

from lifeline.api import pricing_adapter
from lifeline.model import pricing


def test_refusal_is_labelled_with_the_loaded_model_version(monkeypatch):
    monkeypatch.setattr(pricing, "get_model", lambda: SimpleNamespace(model_version="9.8.7"))
    monkeypatch.setattr(pricing, "quote", lambda mint, buyer, cover, now=None: pricing.Refusal(
        code=1001, name="Q_TOO_YOUNG", text="The token is younger than 7 days.", facts={"age_days": 3.0}))
    p = pricing_adapter.make_pricer(lambda: None)("M" * 32, "B" * 32, 50_000_000, now=1_000)
    assert not p.ok and p.refusal_code == 1001
    assert p.model_version == "9.8.7"


def test_model_unavailable_refusal_keeps_no_version(monkeypatch):
    def boom():
        raise FileNotFoundError("model.json")
    monkeypatch.setattr(pricing, "get_model", boom)
    p = pricing_adapter.make_pricer(lambda: None)("M" * 32, "B" * 32, 50_000_000, now=1_000)
    assert not p.ok and p.refusal_code == 5002 and p.model_version == "0.0.0"
