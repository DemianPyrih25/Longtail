"""Minimal Solana JSON-RPC client (mainnet data reads and devnet account reads).

- URLs come from env / .env: SOLANA_MAINNET_RPC (default public mainnet), SOLANA_DEVNET_RPC (default public devnet).
  RPC URLs often embed an API key, so the URL is never printed or put in error messages.
- Client-side throttle, retries with backoff on 429 / 5xx / network errors.
- Immutable results (finalized transactions, signature pages anchored on a `before` signature) are cached on
  disk under data/cache/rpc, so re-runs and `verify` re-use them.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections import Counter, deque
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = ROOT / "data" / "cache" / "rpc"
DEFAULTS = {"mainnet": "https://api.mainnet-beta.solana.com", "devnet": "https://api.devnet.solana.com"}
ENV = {"mainnet": "SOLANA_MAINNET_RPC", "devnet": "SOLANA_DEVNET_RPC"}


class RpcError(RuntimeError):
    def __init__(self, method: str, message: str, code: int | None = None):
        super().__init__(f"RPC {method} failed: {message}")
        self.method = method
        self.code = code


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env", override=False)
    except Exception:  # noqa: BLE001 - dotenv is optional at runtime
        pass


def rpc_url(cluster: str = "mainnet") -> str:
    _load_env()
    if cluster == "devnet":                  # "devnet" = the cluster the program runs on (devnet or localnet)
        from ..cluster import rpc_url as program_cluster_rpc
        return program_cluster_rpc()
    return (os.environ.get(ENV[cluster]) or "").strip() or DEFAULTS[cluster]


class RpcClient:
    def __init__(self, url: str | None = None, *, cluster: str = "mainnet", rate_per_s: float = 8.0,
                 timeout: int = 30, use_cache: bool = True, max_retries: int = 5):
        self._url = url or rpc_url(cluster)
        self.cluster = cluster
        self.rate_per_s = rate_per_s
        self.timeout = timeout
        self.use_cache = use_cache
        self.max_retries = max_retries
        self.session = requests.Session()
        self.calls: Counter[str] = Counter()
        self.cache_hits: Counter[str] = Counter()
        self._sent: deque[float] = deque()
        self._lock = threading.Lock()
        self._id = 0

    def __repr__(self) -> str:  # never show the URL (it may carry an API key)
        return f"RpcClient(cluster={self.cluster!r})"

    # ------------------------------------------------------------------ plumbing
    def _throttle(self) -> None:
        with self._lock:
            now = time.monotonic()
            while self._sent and now - self._sent[0] > 1.0:
                self._sent.popleft()
            if len(self._sent) >= self.rate_per_s:
                time.sleep(max(0.0, 1.0 - (now - self._sent[0])) + 0.01)
            self._sent.append(time.monotonic())

    def _cache_path(self, method: str, params: list) -> Path:
        blob = json.dumps({"c": self.cluster, "m": method, "p": params}, sort_keys=True)
        return CACHE_DIR / (hashlib.sha1(blob.encode()).hexdigest() + ".json")

    def call(self, method: str, params: list | None = None, *, cache: bool = False) -> Any:
        params = params or []
        cp = self._cache_path(method, params) if cache and self.use_cache else None
        if cp is not None and cp.exists():
            try:
                self.cache_hits[method] += 1
                return json.loads(cp.read_text(encoding="utf-8"))["result"]
            except (ValueError, KeyError):
                cp.unlink(missing_ok=True)
        attempt = 0
        while True:
            self._throttle()
            self.calls[method] += 1
            self._id += 1
            try:
                r = self.session.post(self._url, json={"jsonrpc": "2.0", "id": self._id, "method": method,
                                                       "params": params}, timeout=self.timeout)
            except requests.RequestException as e:
                attempt += 1
                if attempt > self.max_retries:
                    raise RpcError(method, f"network error ({type(e).__name__})") from None
                time.sleep(min(20, 2 ** attempt))
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                attempt += 1
                if attempt > self.max_retries:
                    raise RpcError(method, f"HTTP {r.status_code}", r.status_code)
                ra = r.headers.get("retry-after")
                time.sleep(float(ra) if ra and ra.isdigit() else min(30, 2 ** attempt))
                continue
            if r.status_code != 200:
                raise RpcError(method, f"HTTP {r.status_code}", r.status_code)
            try:
                body = r.json()
            except ValueError:
                raise RpcError(method, "non-JSON response") from None
            if "error" in body:
                err = body["error"] or {}
                code = err.get("code") if isinstance(err, dict) else None
                msg = err.get("message", "error") if isinstance(err, dict) else str(err)
                if code in (-32005, 429) and attempt < self.max_retries:   # node behind / rate limited
                    attempt += 1
                    time.sleep(min(30, 2 ** attempt))
                    continue
                raise RpcError(method, str(msg)[:200], code)
            result = body.get("result")
            if cp is not None and result is not None:
                cp.parent.mkdir(parents=True, exist_ok=True)
                cp.write_text(json.dumps({"result": result}), encoding="utf-8")
            return result

    # ------------------------------------------------------------------ methods
    def get_signatures_for_address(self, address: str, *, before: str | None = None, until: str | None = None,
                                   limit: int = 50) -> list[dict]:
        cfg: dict[str, Any] = {"limit": int(limit), "commitment": "finalized"}
        if before:
            cfg["before"] = before
        if until:
            cfg["until"] = until
        # A page anchored on `before` is immutable; an unanchored page ("latest") is not cached.
        return self.call("getSignaturesForAddress", [address, cfg], cache=bool(before)) or []

    def get_transaction(self, signature: str) -> dict | None:
        return self.call("getTransaction", [signature, {"encoding": "jsonParsed", "commitment": "finalized",
                                                        "maxSupportedTransactionVersion": 1}], cache=True)

    def get_account_info(self, address: str, *, encoding: str = "base64") -> dict | None:
        res = self.call("getAccountInfo", [address, {"encoding": encoding, "commitment": "confirmed"}])
        return (res or {}).get("value")

    def get_multiple_accounts(self, addresses: list[str], *, encoding: str = "base64") -> list[dict | None]:
        res = self.call("getMultipleAccounts", [addresses, {"encoding": encoding, "commitment": "confirmed"}])
        return list((res or {}).get("value") or [])

    def get_token_account_balance(self, address: str) -> dict | None:
        res = self.call("getTokenAccountBalance", [address, {"commitment": "confirmed"}])
        return (res or {}).get("value")

    def get_slot(self) -> int:
        return int(self.call("getSlot", [{"commitment": "confirmed"}]))

    def get_genesis_hash(self) -> str:
        return str(self.call("getGenesisHash", []))

    def stats(self) -> dict:
        return {"calls": dict(self.calls), "cache_hits": dict(self.cache_hits)}
