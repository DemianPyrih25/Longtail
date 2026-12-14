"""Which Solana cluster the backend talks to: devnet (default) or a local test validator.

Env (or .env):
  LIFELINE_CLUSTER       devnet | localnet          (default devnet)
  SOLANA_DEVNET_RPC      RPC URL of that cluster     (default https://api.devnet.solana.com, or
                                                      http://127.0.0.1:8899 for localnet)
  LIFELINE_GENESIS_B58   genesis hash bound into signed messages (default: devnet; for localnet the
                         value written by scripts/deploy_devnet.py into data/localnet.json)
  LIFELINE_DB            backend SQLite path         (default data/lifeline.db; localnet: data/localnet.db)

The program binds the same genesis hash at build time (programs/lifeline/build.rs), so a quote or verdict
signed for one cluster can never be used on another.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import quote as urlquote

import base58

from .codec.keys import ROOT, load_env

DEVNET_GENESIS_B58 = "EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG"
DEFAULT_RPC = {"devnet": "https://api.devnet.solana.com", "localnet": "http://127.0.0.1:8899"}


def name() -> str:
    load_env()
    c = os.environ.get("LIFELINE_CLUSTER", "").strip().lower() or "devnet"
    if c not in DEFAULT_RPC:
        raise ValueError(f"LIFELINE_CLUSTER must be devnet or localnet, not {c!r}")
    return c


def rpc_url() -> str:
    load_env()
    return os.environ.get("SOLANA_DEVNET_RPC", "").strip() or DEFAULT_RPC[name()]


def state_path() -> Path:
    return ROOT / "data" / f"{name()}.json"


def load_state() -> dict:
    p = state_path()
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            return {}
    return {}


def genesis_b58() -> str:
    load_env()
    env = os.environ.get("LIFELINE_GENESIS_B58", "").strip()
    if env:
        return env
    if name() == "devnet":
        return DEVNET_GENESIS_B58
    g = load_state().get("genesis_hash")
    if not g:
        raise RuntimeError("localnet genesis unknown: run scripts/deploy_devnet.py or set LIFELINE_GENESIS_B58")
    return g


def genesis() -> bytes:
    raw = base58.b58decode(genesis_b58())
    if len(raw) != 32:
        raise ValueError("genesis hash must be 32 bytes")
    return raw


def db_path() -> Path:
    load_env()
    env = os.environ.get("LIFELINE_DB", "").strip()
    if env:
        return Path(env)
    return ROOT / "data" / ("lifeline.db" if name() == "devnet" else f"{name()}.db")


def explorer_suffix() -> str:
    if name() == "devnet":
        return "?cluster=devnet"
    return "?cluster=custom&customUrl=" + urlquote(rpc_url(), safe="")


def explorer_tx(sig: str) -> str:
    return f"https://explorer.solana.com/tx/{sig}{explorer_suffix()}"


def explorer_address(addr: str) -> str:
    return f"https://explorer.solana.com/address/{addr}{explorer_suffix()}"
