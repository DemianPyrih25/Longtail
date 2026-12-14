"""Ed25519 keys from Solana JSON keypair files (64-byte array: 32 secret seed ‖ 32 public key).

Never log secret material. `Signer.__repr__` shows only the public key.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import base58
from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey

ROOT = Path(__file__).resolve().parents[2]
_ENV_LOADED = False


def load_env() -> None:
    """Load .env once (python-dotenv); values never printed."""
    global _ENV_LOADED
    if _ENV_LOADED:
        return
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env", override=False)
    except Exception:  # noqa: BLE001 - missing/odd .env must not crash
        pass
    _ENV_LOADED = True


class Signer:
    def __init__(self, sk: SigningKey):
        self._sk = sk
        self.public = bytes(sk.verify_key)

    @classmethod
    def from_keypair_bytes(cls, kp: bytes) -> "Signer":
        if len(kp) != 64:
            raise ValueError("Solana keypair must be 64 bytes")
        s = cls(SigningKey(kp[:32]))
        if s.public != kp[32:]:
            raise ValueError("keypair public half does not match its secret")
        return s

    @classmethod
    def from_file(cls, path: str | Path) -> "Signer":
        arr = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_keypair_bytes(bytes(arr))

    @classmethod
    def from_seed(cls, seed: bytes) -> "Signer":
        return cls(SigningKey(seed))

    @classmethod
    def generate(cls) -> "Signer":
        return cls(SigningKey.generate())

    def keypair_bytes(self) -> bytes:
        return bytes(self._sk) + self.public

    def sign(self, msg: bytes) -> bytes:
        return self._sk.sign(msg).signature

    @property
    def pubkey_b58(self) -> str:
        return base58.b58encode(self.public).decode()

    def solders(self):
        from solders.keypair import Keypair
        return Keypair.from_bytes(self.keypair_bytes())

    def __repr__(self) -> str:
        return f"Signer({self.pubkey_b58})"


def verify(pubkey: bytes, msg: bytes, sig: bytes) -> bool:
    try:
        VerifyKey(pubkey).verify(msg, sig)
        return True
    except (BadSignatureError, ValueError):
        return False


def write_keypair(path: str | Path, signer: Signer) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(list(signer.keypair_bytes())), encoding="utf-8")


ROLE_ENV = {"admin": "LIFELINE_ADMIN_KEY", "pricing": "LIFELINE_PRICING_KEY", "settler": "LIFELINE_SETTLER_KEY"}


def key_path(role: str) -> Path:
    load_env()
    p = os.environ.get(ROLE_ENV[role], "").strip()
    path = Path(p) if p else ROOT / "keys" / f"{role}.json"
    return path if path.is_absolute() else ROOT / path


def load_role(role: str) -> Signer:
    """Load keys/<role>.json (or the path in LIFELINE_<ROLE>_KEY)."""
    return Signer.from_file(key_path(role))
