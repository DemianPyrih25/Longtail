"""Minimal CoinGecko Pro API client for the feasibility probe.

- Reads the key from env COINGECKO_API_KEY (falls back to a gitignored .env file).
- Never prints the key; error messages are scrubbed of it.
- Client-side throttling to the plan's per-minute limit, retries on 429/5xx.
- Counts every live call per endpoint (for the cost section of the report).
- Caches successful responses on disk so re-runs cost zero calls.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections import Counter, deque
from pathlib import Path
from typing import Any

import requests

BASE_URL = "https://pro-api.coingecko.com/api/v3"
ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "data" / "cache"


class FatalApiError(RuntimeError):
    """Raised after too many consecutive failed requests (quota exhausted, outage, ...)."""


class ApiError(RuntimeError):
    def __init__(self, status: int, path: str, body: str):
        super().__init__(f"HTTP {status} on {path}: {body[:300]}")
        self.status = status
        self.path = path
        self.body = body


def load_api_key() -> str:
    key = os.environ.get("COINGECKO_API_KEY", "").strip()
    if not key:
        env_file = ROOT / ".env"
        if env_file.exists():
            raw = env_file.read_bytes()
            text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
            for line in text.splitlines():
                line = line.lstrip("\ufeff")
                m = re.match(r"\s*COINGECKO_API_KEY\s*=\s*(.*)\s*$", line)
                if m:
                    key = m.group(1).strip().strip('"').strip("'")
    if not key:
        raise SystemExit(
            "COINGECKO_API_KEY is not set. Export it, or put it in .env (see .env.example)."
        )
    return key


def endpoint_family(path: str) -> str:
    """Collapse concrete paths into endpoint templates for call accounting."""
    p = re.sub(r"/pools/[^/]+/ohlcv/", "/pools/{pool}/ohlcv/", path)
    p = re.sub(r"/pools/(?!megafilter)[^/]+/trades", "/pools/{pool}/trades", p)
    p = re.sub(r"/tokens/[^/]+/", "/tokens/{token}/", p)
    p = re.sub(r"/pools/(?!megafilter|\{pool\})[^/]+$", "/pools/{pool}", p)
    return p


class CoinGeckoClient:
    MAX_CONSECUTIVE_FAILURES = 10
    MAX_RETRY_AFTER_S = 120.0

    def __init__(self, rate_per_min: int = 30, use_cache: bool = True, timeout: int = 30,
                 write_cache: bool = True):
        self._key = load_api_key()
        self.session = requests.Session()
        self.session.headers.update({"x-cg-pro-api-key": self._key, "accept": "application/json"})
        self.rate_per_min = rate_per_min
        self.use_cache = use_cache          # read from cache
        self.write_cache = write_cache      # write successful responses to cache
        self.consecutive_failures = 0
        self.timeout = timeout
        self.live_calls: Counter[str] = Counter()
        self.cache_hits: Counter[str] = Counter()
        self.errors: Counter[str] = Counter()
        self.retries = 0
        self.wait_seconds = 0.0
        self._sent: deque[float] = deque()
        self._lock = threading.Lock()
        CACHE_DIR.mkdir(parents=True, exist_ok=True)

    # ---- safety -------------------------------------------------------------
    def _scrub(self, text: str) -> str:
        return text.replace(self._key, "***") if self._key else text

    # ---- throttling ---------------------------------------------------------
    def set_rate_limit(self, per_min: int, safety: float = 0.85) -> None:
        self.rate_per_min = max(1, int(per_min * safety))

    def _throttle(self) -> None:
        with self._lock:
            now = time.monotonic()
            while self._sent and now - self._sent[0] > 60:
                self._sent.popleft()
            if len(self._sent) >= self.rate_per_min:
                sleep_for = 60 - (now - self._sent[0]) + 0.05
                if sleep_for > 0:
                    self.wait_seconds += sleep_for
                    time.sleep(sleep_for)
            self._sent.append(time.monotonic())

    # ---- cache --------------------------------------------------------------
    @staticmethod
    def _cache_path(path: str, params: dict[str, Any] | None) -> Path:
        blob = json.dumps({"p": path, "q": params or {}}, sort_keys=True, default=str)
        return CACHE_DIR / (hashlib.sha1(blob.encode()).hexdigest() + ".json")

    # ---- request ------------------------------------------------------------
    def get(self, path: str, params: dict[str, Any] | None = None, *, cache: bool | None = None,
            max_retries: int = 5) -> Any:
        params = {k: v for k, v in (params or {}).items() if v is not None}
        fam = endpoint_family(path)
        use_cache = self.use_cache if cache is None else cache
        cpath = self._cache_path(path, params)
        if use_cache and cpath.exists():
            try:
                data = json.loads(cpath.read_text(encoding="utf-8"))
            except ValueError:
                data = None
            if isinstance(data, dict):
                self.cache_hits[fam] += 1
                self.consecutive_failures = 0
                return data
            cpath.unlink(missing_ok=True)          # corrupt / non-object cache entry: refetch

        if self.consecutive_failures >= self.MAX_CONSECUTIVE_FAILURES:
            raise FatalApiError(f"{self.consecutive_failures} consecutive failed requests; last endpoint {fam}")
        url = BASE_URL + path
        attempt = 0
        while True:
            self._throttle()
            self.live_calls[fam] += 1
            try:
                r = self.session.get(url, params=params, timeout=self.timeout)
            except requests.RequestException as e:  # network error
                attempt += 1
                self.errors[f"{fam} network"] += 1
                if attempt > max_retries:
                    self.consecutive_failures += 1
                    raise ApiError(-1, path, self._scrub(str(e))) from None
                self.retries += 1
                time.sleep(min(30, 2 ** attempt))
                continue
            if r.status_code == 200:
                try:
                    data = r.json()
                except ValueError:
                    data = None
                if not isinstance(data, dict):
                    # e.g. a CDN challenge page or a literal `null`: never cache it
                    self.errors[f"{fam} 200-non-json"] += 1
                    self.consecutive_failures += 1
                    raise ApiError(200, path, "non-JSON-object body: " + self._scrub(r.text[:200]))
                self.consecutive_failures = 0
                if self.write_cache and cache is not False:
                    cpath.write_text(json.dumps(data), encoding="utf-8")
                return data
            self.errors[f"{fam} {r.status_code}"] += 1
            if r.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
                attempt += 1
                self.retries += 1
                retry_after = r.headers.get("retry-after")
                delay = float(retry_after) if retry_after and retry_after.isdigit() else min(60, 2 ** attempt * 2)
                delay = min(delay, self.MAX_RETRY_AFTER_S)
                self.wait_seconds += delay
                time.sleep(delay)
                continue
            # Only rate-limit / server failures trip the breaker. 4xx (incl. 401/403 "plan restricted",
            # 404 unknown pool, 422 page cap) are answers this probe records, not outages.
            if r.status_code == 429 or r.status_code >= 500:
                self.consecutive_failures += 1
            raise ApiError(r.status_code, path, self._scrub(r.text))

    def stats(self) -> dict[str, Any]:
        return {
            "live_calls_total": sum(self.live_calls.values()),
            "live_calls_by_endpoint": dict(self.live_calls),
            "cache_hits_total": sum(self.cache_hits.values()),
            "cache_hits_by_endpoint": dict(self.cache_hits),
            "errors": dict(self.errors),
            "retries": self.retries,
            "throttle_wait_seconds": round(self.wait_seconds, 1),
            "rate_per_min_used": self.rate_per_min,
        }
