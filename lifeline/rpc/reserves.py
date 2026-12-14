"""Pool reserve readers via Solana mainnet RPC (one module shared by pricing signals and the resolver).

`read_reserves(rpc, pool_addresses)` returns, per pool, the raw token balances of the pool's two vaults
(read with getMultipleAccounts), identified by the pool account's owner program:

  pumpswap          pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA  Pool: base_mint@43 quote_mint@75 base_vault@139 quote_vault@171 coin_creator@211
  pump.fun curve    6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P  BondingCurve: real_token_reserves@24 real_sol_reserves@32 creator@49
  raydium amm v4    675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8  base_vault@336 quote_vault@368 base_mint@400 quote_mint@432
  raydium cpmm      CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C  vault0@72 vault1@104 mint0@168 mint1@200
  raydium clmm      CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK  mint0@73 mint1@105 vault0@137 vault1@169
  orca whirlpool    whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc  mint_a@101 vault_a@133 mint_b@181 vault_b@213
  meteora dlmm      LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo  mint_x@88 mint_y@120 reserve_x@152 reserve_y@184
  meteora damm v2   cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG  mint_a@168 mint_b@200 vault_a@232 vault_b@264

Every decoded vault is verified: it must be an SPL token account (Token or Token-2022) whose mint equals the
mint decoded from the pool account. A pool whose layout does not verify is reported as unobservable rather
than guessed. Concentrated-liquidity vault balances include out-of-range liquidity; they are a reserve
proxy, which is what a drain signal and the liquidity trigger need (a pulled pool empties its vaults).

`ReserveSampler` stores samples in SQLite (`reserve_samples`) so a drain can be measured against the
highest sample of the last 24 h.
"""
from __future__ import annotations

import base64
import os
import sqlite3
import struct
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

import base58
import requests

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MAINNET_RPC = "https://api.mainnet-beta.solana.com"

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
WSOL = "So11111111111111111111111111111111111111112"

PUMPSWAP = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
PUMPFUN = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
RAYDIUM_V4 = "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8"
RAYDIUM_CPMM = "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C"
RAYDIUM_CLMM = "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK"
ORCA_WHIRLPOOL = "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc"
METEORA_DLMM = "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo"
METEORA_DAMM_V2 = "cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG"

# program -> (name, (mint0_off, vault0_off), (mint1_off, vault1_off))
LAYOUTS: dict[str, tuple[str, tuple[int, int], tuple[int, int]]] = {
    PUMPSWAP: ("pumpswap", (43, 139), (75, 171)),
    RAYDIUM_V4: ("raydium-amm-v4", (400, 336), (432, 368)),
    RAYDIUM_CPMM: ("raydium-cpmm", (168, 72), (200, 104)),
    RAYDIUM_CLMM: ("raydium-clmm", (73, 137), (105, 169)),
    ORCA_WHIRLPOOL: ("orca-whirlpool", (101, 133), (181, 213)),
    METEORA_DLMM: ("meteora-dlmm", (88, 152), (120, 184)),
    METEORA_DAMM_V2: ("meteora-damm-v2", (168, 232), (200, 264)),
}


class RpcError(RuntimeError):
    pass


class SolanaRpc:
    """Minimal JSON-RPC client (requests). The URL comes from SOLANA_MAINNET_RPC and is never logged."""

    def __init__(self, url: str | None = None, timeout: float = 20.0, max_retries: int = 4):
        if url is None:
            try:
                from dotenv import load_dotenv
                load_dotenv(ROOT / ".env")
            except Exception:  # dotenv is optional at runtime
                pass
            url = os.environ.get("SOLANA_MAINNET_RPC", "").strip() or DEFAULT_MAINNET_RPC
        self._url = url
        self.timeout = timeout
        self.max_retries = max_retries
        self.session = requests.Session()
        self.calls = 0

    def call(self, method: str, params: list[Any]) -> Any:
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        delay = 1.0
        for attempt in range(self.max_retries + 1):
            self.calls += 1
            try:
                r = self.session.post(self._url, json=body, timeout=self.timeout)
            except requests.RequestException as e:
                if attempt == self.max_retries:
                    raise RpcError(f"{method}: network error {type(e).__name__}") from None
                time.sleep(delay)
                delay *= 2
                continue
            if r.status_code == 429 or r.status_code >= 500:
                if attempt == self.max_retries:
                    raise RpcError(f"{method}: HTTP {r.status_code}")
                time.sleep(delay)
                delay *= 2
                continue
            if r.status_code != 200:
                raise RpcError(f"{method}: HTTP {r.status_code}")
            data = r.json()
            if "error" in data:
                raise RpcError(f"{method}: {str(data['error'])[:200]}")
            return data.get("result")
        raise RpcError(f"{method}: retries exhausted")

    def get_multiple_accounts(self, keys: list[str], encoding: str = "base64") -> list[dict | None]:
        out: list[dict | None] = []
        for i in range(0, len(keys), 100):
            res = self.call("getMultipleAccounts", [keys[i:i + 100], {"encoding": encoding, "commitment": "confirmed"}])
            out.extend((res or {}).get("value") or [None] * len(keys[i:i + 100]))
        return out


# ---------------------------------------------------------------------------------------------
# decoding (pure)
# ---------------------------------------------------------------------------------------------
def _pk_at(data: bytes, off: int) -> str:
    return base58.b58encode(data[off:off + 32]).decode()


def account_bytes(acc: dict | None) -> bytes | None:
    if not acc:
        return None
    d = acc.get("data")
    if isinstance(d, list) and d and d[-1] == "base64":
        return base64.b64decode(d[0])
    return None


def decode_pool(owner: str, data: bytes) -> dict[str, Any] | None:
    """Vault and mint pubkeys (and creator where the layout has one) of a pool account, or None."""
    if owner == PUMPFUN:
        if len(data) < 49:
            return None
        real_token, real_sol = struct.unpack_from("<QQ", data, 24)
        creator = _pk_at(data, 49) if len(data) >= 81 else None
        return {"kind": "pumpfun-curve", "curve": True, "real_token_reserves": real_token,
                "real_sol_reserves": real_sol, "complete": bool(data[48]), "creator": creator}
    lay = LAYOUTS.get(owner)
    if lay is None:
        return None
    name, (m0, v0), (m1, v1) = lay
    need = max(m0, v0, m1, v1) + 32
    if len(data) < need:
        return None
    out = {"kind": name, "curve": False, "mint0": _pk_at(data, m0), "vault0": _pk_at(data, v0),
           "mint1": _pk_at(data, m1), "vault1": _pk_at(data, v1), "creator": None}
    if owner == PUMPSWAP:
        out["creator"] = _pk_at(data, 11)
        if len(data) >= 243:
            out["coin_creator"] = _pk_at(data, 211)
    return out


def token_account_info(data: bytes | None, owner: str | None) -> tuple[str, int] | None:
    """(mint, amount) of an SPL token account (classic or Token-2022), else None."""
    if data is None or owner not in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM) or len(data) < 72:
        return None
    if owner == TOKEN_PROGRAM and len(data) != 165:
        return None
    return _pk_at(data, 0), struct.unpack_from("<Q", data, 64)[0]


@dataclass
class PoolReserves:
    pool: str
    kind: str | None
    ok: bool
    error: str | None = None
    mint0: str | None = None
    mint1: str | None = None
    amount0: int | None = None
    amount1: int | None = None
    vault0: str | None = None
    vault1: str | None = None
    creator: str | None = None
    coin_creator: str | None = None
    slot: int | None = None
    read_at: int = field(default_factory=lambda: int(time.time()))

    def side_amount(self, mint: str) -> int | None:
        if mint == self.mint0:
            return self.amount0
        if mint == self.mint1:
            return self.amount1
        return None

    def other_side(self, mint: str) -> tuple[str | None, int | None]:
        """(mint, amount) of the side that is NOT `mint` (the quote side for a covered token)."""
        if mint == self.mint0:
            return self.mint1, self.amount1
        if mint == self.mint1:
            return self.mint0, self.amount0
        return None, None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def read_reserves(rpc: SolanaRpc, pools: Iterable[str], token_mint: str | None = None) -> dict[str, PoolReserves]:
    """Read vault balances of each pool (2 getMultipleAccounts round trips for any number of pools)."""
    pools = list(dict.fromkeys(pools))
    out: dict[str, PoolReserves] = {}
    if not pools:
        return out
    accs = rpc.get_multiple_accounts(pools)
    vault_keys: list[str] = []
    decoded: dict[str, dict[str, Any]] = {}
    for addr, acc in zip(pools, accs):
        data = account_bytes(acc)
        if data is None:
            out[addr] = PoolReserves(pool=addr, kind=None, ok=False, error="pool account not found")
            continue
        owner = acc.get("owner")
        d = decode_pool(owner, data)
        if d is None:
            out[addr] = PoolReserves(pool=addr, kind=None, ok=False, error="unsupported pool program")
            continue
        if d["curve"]:
            # pump.fun bonding curve: SOL is held by the curve account itself; token in real_token_reserves
            mint = token_mint
            out[addr] = PoolReserves(pool=addr, kind=d["kind"], ok=not d["complete"],
                                     error="curve complete (migrated)" if d["complete"] else None,
                                     mint0=mint, mint1=WSOL, amount0=d["real_token_reserves"],
                                     amount1=d["real_sol_reserves"], creator=d["creator"])
            continue
        decoded[addr] = d
        vault_keys += [d["vault0"], d["vault1"]]
    if vault_keys:
        vaccs = rpc.get_multiple_accounts(vault_keys)
        by_key = dict(zip(vault_keys, vaccs))
        for addr, d in decoded.items():
            i0 = token_account_info(account_bytes(by_key.get(d["vault0"])), (by_key.get(d["vault0"]) or {}).get("owner"))
            i1 = token_account_info(account_bytes(by_key.get(d["vault1"])), (by_key.get(d["vault1"]) or {}).get("owner"))
            ok = bool(i0 and i1 and i0[0] == d["mint0"] and i1[0] == d["mint1"])
            out[addr] = PoolReserves(
                pool=addr, kind=d["kind"], ok=ok, error=None if ok else "vault verification failed",
                mint0=d["mint0"], mint1=d["mint1"], amount0=i0[1] if ok else None, amount1=i1[1] if ok else None,
                vault0=d["vault0"], vault1=d["vault1"], creator=d.get("creator"), coin_creator=d.get("coin_creator"))
    return out


# ---------------------------------------------------------------------------------------------
# sample store + drain
# ---------------------------------------------------------------------------------------------
SAMPLES_SCHEMA = """
CREATE TABLE IF NOT EXISTS reserve_samples (
  pool TEXT, ts INTEGER, token_mint TEXT, quote_mint TEXT, quote_raw INTEGER, token_raw INTEGER,
  PRIMARY KEY (pool, ts)
);
"""


class ReserveSampler:
    def __init__(self, db_path: Path | str | None = None):
        from ..data.store import DB_PATH
        self.db_path = str(db_path or DB_PATH)
        con = self._con()
        con.executescript(SAMPLES_SCHEMA)
        con.close()

    def _con(self) -> sqlite3.Connection:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(self.db_path, timeout=30)

    def record(self, token_mint: str, reserves: dict[str, PoolReserves], ts: int | None = None) -> None:
        ts = int(ts if ts is not None else time.time())
        rows = []
        for r in reserves.values():
            if not r.ok:
                continue
            qm, qa = r.other_side(token_mint)
            rows.append((r.pool, ts, token_mint, qm, qa, r.side_amount(token_mint)))
        if rows:
            con = self._con()
            con.executemany("INSERT OR REPLACE INTO reserve_samples(pool, ts, token_mint, quote_mint, quote_raw,"
                            " token_raw) VALUES (?,?,?,?,?,?)", rows)
            con.commit()
            con.close()

    def peak(self, pool: str, since_ts: int, before_ts: int) -> int | None:
        con = self._con()
        row = con.execute("SELECT MAX(quote_raw) FROM reserve_samples WHERE pool = ? AND ts >= ? AND ts < ?",
                          (pool, since_ts, before_ts)).fetchone()
        con.close()
        return int(row[0]) if row and row[0] is not None else None

    def samples(self, pool: str, since_ts: int, until_ts: int) -> list[tuple[int, int]]:
        con = self._con()
        rows = con.execute("SELECT ts, quote_raw FROM reserve_samples WHERE pool = ? AND ts >= ? AND ts <= ?"
                           " ORDER BY ts", (pool, since_ts, until_ts)).fetchall()
        con.close()
        return [(int(a), int(b)) for a, b in rows]


def drain(current: dict[str, int], baseline: dict[str, int], weights: dict[str, float] | None = None) -> float | None:
    """Weighted reserve drain d = sum_p w_p * max(0, 1 - R_p / R0_p) / sum_p w_p over pools with a baseline."""
    num = den = 0.0
    for p, r0 in baseline.items():
        if p not in current or not r0 or r0 <= 0:
            continue
        w = (weights or {}).get(p, 1.0)
        num += w * max(0.0, 1.0 - current[p] / r0)
        den += w
    return num / den if den > 0 else None


def quote_side_total(reserves: dict[str, PoolReserves], token_mint: str, quote_mint: str | None = None) -> int:
    """Sum of quote-side raw reserves over verified pools (optionally only pools quoted in `quote_mint`)."""
    tot = 0
    for r in reserves.values():
        if not r.ok:
            continue
        qm, qa = r.other_side(token_mint)
        if qa is None or (quote_mint and qm != quote_mint):
            continue
        tot += qa
    return tot
