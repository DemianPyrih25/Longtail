#!/usr/bin/env bash
# Public URL check for the Lifeline book (P0 item 6), and the optional book seed for a hosted copy.
#
#   bash scripts/public_check.sh https://<public-url>        check a running deployment (read-only GETs)
#   bash scripts/public_check.sh http://127.0.0.1:8787       same check against the local backend
#   bash scripts/public_check.sh --make-seed [OUT] [--b64]    book-only seed for a host (see docs/DEPLOY.md)
#
# Check: /v1/health (fitted model, cluster, loops), the pages /, /book, /protect, /policy, /proof (HTTP 200 and the
# "Data by CoinGecko API" attribution), /proof.md, /v1/book, /v1/book/stats, /v1/book/commits, and that the admin
# endpoint is not open without the token (one POST without a token; it must answer 404, nothing is settled).
# Exit 0 only if every check passed. Prints no secret.
#
# Seed: a .tar.gz with a book-only copy of data/lifeline.db (quotes, policies, verdicts, book records and commits,
# reserve samples, the 3 aggregate cohort counters shown on /proof) plus data/devnet.json and the model artifacts.
# It never contains the CoinGecko response cache or the raw cohort tables (pools, OHLCV, events, exposure).
# It does contain the private terms (salts) of policies that are not settled yet: treat it as a secret file,
# keep it under data/ (gitignored), never commit or publish it. The live DB is only read, never written.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c "import sys; sys.exit(sys.version_info < (3, 8))" >/dev/null 2>&1; then
    PY="$c"; break
  fi
done
[ -n "$PY" ] || PY="uv run --no-project python"

usage() { sed -n '2,18p' "$0"; }

# ------------------------------------------------------------------------------------------------ seed
make_seed() {
  local out="${1:-$ROOT/data/seed/lifeline-seed.tar.gz}" b64="$2"
  cd "$ROOT" || exit 1
  [ -f data/lifeline.db ] || { echo "no data/lifeline.db: nothing to seed (a host can also start with an empty book)" >&2; exit 2; }
  mkdir -p "$(dirname "$out")"
  $PY - "$out" "$b64" <<'PY'
import base64, hashlib, io, sqlite3, sys, tarfile, tempfile, time
from pathlib import Path

out, b64 = Path(sys.argv[1]), sys.argv[2] == "1"
BOOK = ["quotes", "policies", "verdicts", "book_records", "book_commits", "faucet_grants", "service_meta",
        "reserve_samples"]
META_KEYS = ("events_summary", "data_end_ts", "live_calls_total")   # aggregate counters used by /proof
src = sqlite3.connect(f"file:{Path('data/lifeline.db').resolve().as_posix()}?mode=ro", uri=True, timeout=30)
tmp = Path(tempfile.mkdtemp()) / "lifeline.db"
dst = sqlite3.connect(tmp)
counts = {}
for t in BOOK:
    row = src.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", [t]).fetchone()
    if not row:
        continue
    dst.execute(row[0])
    for (isql,) in src.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", [t]):
        dst.execute(isql)
    cols = [r[1] for r in src.execute(f'PRAGMA table_info("{t}")')]   # skips generated columns
    names = ",".join(f'"{c}"' for c in cols)
    rows = src.execute(f'SELECT {names} FROM "{t}"').fetchall()
    if rows:
        dst.executemany(f'INSERT INTO "{t}" ({names}) VALUES ({",".join("?" * len(cols))})', rows)
    counts[t] = len(rows)
if src.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
    dst.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    q = f"SELECT key, value FROM meta WHERE key IN ({','.join('?' * len(META_KEYS))})"
    dst.executemany("INSERT INTO meta VALUES (?, ?)", src.execute(q, META_KEYS).fetchall())
dst.commit()
dst.execute("VACUUM")
dst.close()
src.close()

buf = io.BytesIO()
with tarfile.open(fileobj=buf, mode="w:gz") as tf:
    def add(path: Path, name: str) -> None:
        info = tarfile.TarInfo(name)
        data = path.read_bytes()
        info.size, info.mtime, info.mode = len(data), int(time.time()), 0o600
        tf.addfile(info, io.BytesIO(data))
    add(tmp, "lifeline.db")
    for name in ("devnet.json", "calibration.json", "model_train.json", "model.json"):
        if Path("data", name).exists():
            add(Path("data", name), name)
raw = buf.getvalue()
out.write_bytes(raw)
print(f"seed: {out} ({len(raw):,} bytes, sha256 {hashlib.sha256(raw).hexdigest()[:16]}...)")
print("rows: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
if b64:
    p = out.with_name(out.name + ".b64")
    p.write_text(base64.b64encode(raw).decode() + "\n", encoding="ascii")
    print(f"seed (base64 text, for a secret file or env var): {p} ({p.stat().st_size:,} bytes)")
print("Secret: contains unrevealed policy terms. Do not commit or publish it.")
PY
}

if [ "${1:-}" = "--make-seed" ]; then
  shift
  OUT=""; B64=0
  for a in "$@"; do case "$a" in --b64) B64=1 ;; *) OUT="$a" ;; esac; done
  make_seed "$OUT" "$B64"
  exit $?
fi
case "${1:-}" in ""|-h|--help) usage; exit 0 ;; esac

# ------------------------------------------------------------------------------------------------ check
BASE="${1%/}"
FAILS=0
WORK="$(mktemp -d "${TMPDIR:-/tmp}/lifeline-public-XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
ok()   { printf '  [OK]   %s\n' "$1"; }
bad()  { printf '  [FAIL] %s\n' "$1"; FAILS=$((FAILS + 1)); }
warn() { printf '  [WARN] %s\n' "$1"; }

# GET with retries (a free host may be waking up from sleep: the first request can take a minute).
fetch() {  # fetch <path> <outfile> -> prints HTTP code
  local code="000" i
  for i in 1 2 3 4; do
    code=$(curl -sS -L -m 90 -o "$2" -w '%{http_code}' "$BASE$1" 2>/dev/null) || code="000"
    case "$code" in 000|502|503|504) sleep 5 ;; *) break ;; esac
  done
  printf '%s' "$code"
}

echo "== Lifeline public check: $BASE"
case "$BASE" in
  https://*) ok "HTTPS" ;;
  http://127.0.0.1*|http://localhost*) warn "local URL: fine for a dry run, not a public URL" ;;
  *) warn "not HTTPS: wallets and judges expect https://" ;;
esac

code=$(fetch /v1/health "$WORK/health.json")
if [ "$code" = "200" ]; then
  if summary=$($PY - "$WORK/health.json" <<'PY'
import json, sys
h = json.load(open(sys.argv[1], encoding="utf-8"))
loops = h.get("loops") or {}
bad = [k for k, v in loops.items() if not v.get("ok")]
print(f"cluster={h.get('cluster')} program={str(h.get('program_id'))[:8]}... pricing_stub={h.get('pricing_stub')} "
      f"loops={','.join(sorted(loops)) or 'none yet'}{' FAILING=' + ','.join(bad) if bad else ''}")
sys.exit(0 if h.get("ok") and h.get("pricing_stub") is False else 1)
PY
  ); then ok "/v1/health 200: $summary"; else bad "/v1/health 200 but not ok or stub pricer: $summary"; fi
else
  bad "/v1/health HTTP $code"
fi

for p in / /book /protect /policy /proof; do
  code=$(fetch "$p" "$WORK/page.html")
  if [ "$code" != "200" ]; then bad "$p HTTP $code"; continue; fi
  if grep -q "CoinGecko API" "$WORK/page.html"; then ok "$p 200, CoinGecko attribution"; else bad "$p 200 but no \"Data by CoinGecko API\""; fi
  if [ "$p" = "/proof" ] && grep -qi "not available\|not generated" "$WORK/page.html"; then
    warn "/proof says its data is not available (data/calibration.json missing on the host?)"
  fi
done

code=$(fetch /proof.md "$WORK/proof.md")
[ "$code" = "200" ] && ok "/proof.md 200" || bad "/proof.md HTTP $code"

for p in "/v1/book?limit=5" /v1/book/stats "/v1/book/commits?limit=5"; do
  code=$(fetch "$p" "$WORK/api.json")
  if [ "$code" = "200" ] && $PY -c "import json,sys; json.load(open(sys.argv[1],encoding='utf-8'))" "$WORK/api.json" 2>/dev/null; then
    ok "$p 200 JSON"
  else
    bad "$p HTTP $code"
  fi
done
code=$(fetch /v1/book/stats "$WORK/stats.json")
if [ "$code" = "200" ] && $PY - "$WORK/stats.json" <<'PY'
import json, sys
s = json.load(open(sys.argv[1], encoding="utf-8"))
b = s.get("book") or {}
print(f"  [..]   book: {s.get('quotes', 0)} quotes ({s.get('house_quotes', 0)} HOUSE, {s.get('refusals', 0)} refused), "
      f"{s.get('policies', 0)} live policies, {b.get('commits', 0)} commits ({b.get('onchain', 0)} onchain)")
PY
then :; else warn "book summary could not be read"; fi

code=$(curl -sS -m 30 -o /dev/null -w '%{http_code}' -X POST "$BASE/v1/admin/settle-now" 2>/dev/null) || code="000"
[ "$code" = "404" ] && ok "admin endpoint closed without token (404)" || bad "POST /v1/admin/settle-now without token -> HTTP $code (expected 404)"

echo
if [ "$FAILS" -eq 0 ]; then echo "PASS: $BASE serves the public book"; else echo "FAIL: $FAILS check(s) failed for $BASE"; fi
[ "$FAILS" -eq 0 ]
