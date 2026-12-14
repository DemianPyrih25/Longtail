"""Generate keys/admin.json, keys/pricing.json, keys/settler.json (Solana JSON keypairs) if missing.

Prints only PUBLIC keys. Existing files are never overwritten.
Usage: uv run python scripts/keys.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lifeline.codec.keys import Signer, key_path, write_keypair  # noqa: E402

ROLES = ("admin", "pricing", "settler")


def ensure_keys() -> dict[str, str]:
    out = {}
    for role in ROLES:
        p = key_path(role)
        if p.exists():
            s = Signer.from_file(p)
            state = "exists"
        else:
            s = Signer.generate()
            write_keypair(p, s)
            state = "created"
        out[role] = s.pubkey_b58
        print(f"{role:8s} {state:8s} {s.pubkey_b58}")
    return out


if __name__ == "__main__":
    ensure_keys()
