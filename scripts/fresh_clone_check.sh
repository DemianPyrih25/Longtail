#!/usr/bin/env bash
# Acceptance test: "fresh clone + .env from .env.example -> the app starts by following the README".
#
#   bash scripts/fresh_clone_check.sh [--port 8797] [--loops] [--skip-tests] [--keep]
#
# Works without any git commit: it copies only the files git would track
# (git ls-files --cached --others --exclude-standard, i.e. everything not gitignored) into a new temp dir,
# so .env, keys/, data/ and target/ are left behind exactly as in a real clone. Then, inside the copy, it runs
# the README commands literally: the blocks between <!-- fresh-clone:setup -->, <!-- fresh-clone:test --> and
# <!-- fresh-clone:start --> markers in README.md. The only edits it makes are the ones the README asks the
# reader to make by hand: it fills COINGECKO_API_KEY in the new .env (from the environment, or from this repo's
# .env; never printed), and it moves the server to --port so a backend already on 8787 is not disturbed.
#
# Defaults: LIFELINE_LOOPS=0 for the started server (the loops would spend CoinGecko calls and try to settle on
# devnet; --loops keeps them on). The quote check spends a few CoinGecko calls when a key is available.
# Output: one line per check, then PASS or FAIL. Exit 0 only if every check passed.
set -uo pipefail

PORT=8797
LOOPS=0
RUN_TESTS=1
KEEP=0
while [ $# -gt 0 ]; do
  case "$1" in
    --port) PORT="$2"; shift 2 ;;
    --loops) LOOPS=1; shift ;;
    --skip-tests) RUN_TESTS=0; shift ;;
    --keep) KEEP=1; shift ;;
    -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 64 ;;
  esac
done

SRC="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/lifeline-fresh-XXXXXX")"
DEST="$WORK/lifeline"
LOG="$WORK/logs"
mkdir -p "$DEST" "$LOG"
FAILS=0
SERVER_PID=""

ok()   { printf '  [OK]   %s\n' "$1"; }
bad()  { printf '  [FAIL] %s\n' "$1"; FAILS=$((FAILS + 1)); }
note() { printf '  [..]   %s\n' "$1"; }

stop_server() {
  [ -n "$SERVER_PID" ] || return 0
  if [ -r "/proc/$SERVER_PID/winpid" ] && command -v taskkill >/dev/null 2>&1; then
    taskkill //F //T //PID "$(cat "/proc/$SERVER_PID/winpid")" >/dev/null 2>&1 || true
  fi
  kill "$SERVER_PID" >/dev/null 2>&1 || true
  if command -v powershell.exe >/dev/null 2>&1; then  # uvicorn's python child on Windows
    powershell.exe -NoProfile -Command "Get-NetTCPConnection -LocalPort $PORT -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id \$_.OwningProcess -Force -ErrorAction SilentlyContinue }" >/dev/null 2>&1 || true
  fi
  SERVER_PID=""
}

finish() {
  stop_server
  echo
  if [ "$FAILS" -eq 0 ]; then echo "PASS: fresh clone starts by following the README ($DEST)"; else
    echo "FAIL: $FAILS check(s) failed. Logs: $LOG"; fi
  if [ "$KEEP" -eq 0 ] && [ "$FAILS" -eq 0 ]; then sleep 1; rm -rf "$WORK" 2>/dev/null || true; fi
  [ "$FAILS" -eq 0 ]
}
trap 'finish; exit $?' EXIT

# A clean environment: the copy must work from its own .env only.
for v in $(env | sed -n 's/^\(LIFELINE_[A-Z0-9_]*\|SOLANA_[A-Z0-9_]*\)=.*/\1/p'); do unset "$v"; done
CG_KEY_IN="${COINGECKO_API_KEY:-}"
unset COINGECKO_API_KEY VIRTUAL_ENV
export CG_KEY_IN

echo "== 1. copy the files a clone would contain -> $DEST"
( cd "$SRC" && git ls-files -z --cached --others --exclude-standard ) > "$LOG/files.z" || { bad "git ls-files failed"; exit 1; }
N=0; LEAK=0
while IFS= read -r -d '' f; do
  [ -f "$SRC/$f" ] || continue
  case "$f" in
    .env|keys/*|data/*|target/*|*.keypair.json|.venv/*) LEAK=1; echo "  would ship: $f" ;;
    .env.*) [ "$f" = ".env.example" ] || { LEAK=1; echo "  would ship: $f"; } ;;
  esac
  mkdir -p "$DEST/$(dirname "$f")" && cp -p "$SRC/$f" "$DEST/$f" && N=$((N + 1))
done < "$LOG/files.z"
[ "$LEAK" -eq 0 ] && ok "$N files copied; no .env, keys/, data/ or keypair in the tracked set" \
                  || bad "a secret or data path would be committed (see above)"
for need in README.md .env.example pyproject.toml uv.lock models/model.json; do
  [ -f "$DEST/$need" ] && ok "tracked: $need" || bad "missing from the tracked set: $need"
done
[ ! -e "$DEST/.env" ] && [ ! -e "$DEST/keys" ] && [ ! -e "$DEST/data" ] && ok "no .env, keys/ or data/ in the copy" \
  || bad "the copy already has .env, keys/ or data/"

# README blocks between <!-- fresh-clone:NAME --> and the end of the next fenced code block.
readme_block() {
  awk -v tag="<!-- fresh-clone:$1 -->" '
    index($0, tag) { want = 1; next }
    want && /^```/ { if (inblk) { exit } inblk = 1; next }
    inblk { print }' "$DEST/README.md"
}

cd "$DEST" || exit 1
echo "== 2. README setup block"
readme_block setup > "$LOG/setup.sh"
if [ ! -s "$LOG/setup.sh" ]; then bad "README has no <!-- fresh-clone:setup --> block"; exit 1; fi
sed 's/^/     $ /' "$LOG/setup.sh" | grep -v '^     \$ *#' | grep -v '^     \$ *$'
if bash -e "$LOG/setup.sh" > "$LOG/setup.log" 2>&1; then ok "setup commands ran (log $LOG/setup.log)"
else bad "setup commands failed:"; tail -20 "$LOG/setup.log" | sed 's/^/        /'; exit 1; fi
[ -f .env ] && ok ".env created from .env.example" || bad ".env was not created"
for r in admin pricing settler; do [ -f "keys/$r.json" ] && ok "keys/$r.json generated" || bad "keys/$r.json missing"; done

echo "== 3. fill COINGECKO_API_KEY in .env (the manual edit the README asks for; value never printed)"
uv run --no-project python - "$SRC/.env" "$DEST/.env" > "$LOG/key.log" 2>&1 <<'EOF'
import os, re, sys
src, dst = sys.argv[1], sys.argv[2]
key = os.environ.get("CG_KEY_IN", "").strip()
if not key and os.path.exists(src):
    raw = open(src, "rb").read()
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
    for line in text.splitlines():
        m = re.match(r"\s*COINGECKO_API_KEY\s*=\s*(.*?)\s*$", line.lstrip("﻿"))
        if m:
            key = m.group(1).strip().strip('"').strip("'")
if not key:
    print("no key"); sys.exit(3)
lines = open(dst, encoding="utf-8").read().splitlines()
hit = False
for i, line in enumerate(lines):
    if re.match(r"\s*COINGECKO_API_KEY\s*=", line):
        lines[i] = "COINGECKO_API_KEY=" + key; hit = True
if not hit:
    lines.append("COINGECKO_API_KEY=" + key)
open(dst, "w", encoding="utf-8", newline="\n").write("\n".join(lines) + "\n")
print("key written")
EOF
case $? in
  0) ok "COINGECKO_API_KEY set in the copy's .env"; HAVE_KEY=1 ;;
  3) note "no COINGECKO_API_KEY in the environment or $SRC/.env: quotes will be refused (startup is still checked)"; HAVE_KEY=0 ;;
  *) bad "could not write the key into .env"; HAVE_KEY=0 ;;
esac

if [ "$RUN_TESTS" -eq 1 ]; then
  echo "== 4. README test block"
  readme_block test > "$LOG/test.sh"
  if [ ! -s "$LOG/test.sh" ]; then bad "README has no <!-- fresh-clone:test --> block"; else
    sed 's/^/     $ /' "$LOG/test.sh" | grep -v '^     \$ *#' | grep -v '^     \$ *$'
    if bash -e "$LOG/test.sh" > "$LOG/test.log" 2>&1; then ok "tests: $(grep -E '[0-9]+ (passed|failed)' "$LOG/test.log" | tail -1)"
    else bad "tests failed: $(grep -E '[0-9]+ (passed|failed)' "$LOG/test.log" | tail -1)"
      grep -E '^(FAILED|ERROR) ' "$LOG/test.log" | head -20 | sed 's/^/        /'; fi
  fi
else note "tests skipped (--skip-tests)"; fi

echo "== 5. README start block (port $PORT, LIFELINE_LOOPS=$LOOPS)"
readme_block start > "$LOG/start.sh"
if [ ! -s "$LOG/start.sh" ]; then bad "README has no <!-- fresh-clone:start --> block"; exit 1; fi
START_CMD="$(grep -v '^\s*#' "$LOG/start.sh" | grep -v '^\s*$' | head -1)"
START_CMD="${START_CMD//--port 8787/--port $PORT}"
echo "     \$ $START_CMD"
if curl -s -m 2 "http://127.0.0.1:$PORT/v1/health" >/dev/null 2>&1; then bad "port $PORT is already in use"; exit 1; fi
LIFELINE_LOOPS=$LOOPS bash -c "$START_CMD" > "$LOG/server.log" 2>&1 &
SERVER_PID=$!
BASE="http://127.0.0.1:$PORT"
up=0
for _ in $(seq 1 90); do
  if curl -s -m 3 "$BASE/v1/health" 2>/dev/null | grep -q '"ok":true'; then up=1; break; fi
  kill -0 "$SERVER_PID" 2>/dev/null || break
  sleep 2
done
if [ "$up" -eq 0 ]; then bad "server did not answer /v1/health:"; tail -25 "$LOG/server.log" | sed 's/^/        /'; exit 1; fi
ok "server is up on $BASE"

echo "== 6. endpoints"
HEALTH="$(curl -s -m 10 "$BASE/v1/health")"
echo "$HEALTH" > "$LOG/health.json"
uv run --no-project python - "$LOG/health.json" <<'EOF' && ok "/v1/health ok, fitted model (pricing_stub false)" || bad "/v1/health content (see $LOG/health.json)"
import json, sys
h = json.load(open(sys.argv[1]))
print("        cluster=%s program=%s pricing=%s settler=%s" % (h.get("cluster"), h.get("program_id"),
      h.get("pricing_pubkey"), h.get("settler_pubkey")))
sys.exit(0 if h.get("ok") is True and h.get("pricing_stub") is False else 1)
EOF

page() {  # page PATH [must-contain]
  local code
  code="$(curl -s -m 30 -o "$LOG/page$(echo "$1" | tr '/' '_').html" -w '%{http_code}' "$BASE$1")"
  if [ "$code" != "200" ]; then bad "GET $1 -> HTTP $code"; return; fi
  if [ -n "${2:-}" ] && ! grep -q "$2" "$LOG/page$(echo "$1" | tr '/' '_').html"; then
    bad "GET $1 -> 200 but no \"$2\" on the page"; return; fi
  ok "GET $1 -> 200${2:+ (has \"$2\")}"
}
page /book "CoinGecko API"
page /protect "CoinGecko API"
page /proof "CoinGecko API"
page /v1/book/stats
page /v1/vaults

# A quote must reach the fitted model (any answer but 5002 "model unavailable"). The mint is mainnet USDC,
# which the model refuses (not a long-tail token); the buyer is the copy's own pricing pubkey.
BUYER="$(uv run --no-project python -c "import json,sys;print(json.load(open(sys.argv[1]))['pricing_pubkey'])" "$LOG/health.json" 2>/dev/null)"
code="$(curl -s -m 120 -o "$LOG/quote.json" -w '%{http_code}' -H 'content-type: application/json' \
  -d "{\"mint\":\"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v\",\"buyer\":\"$BUYER\",\"cover_usdc\":50000000}" \
  "$BASE/v1/quotes")"
uv run --no-project python - "$LOG/quote.json" "$code" "$HAVE_KEY" <<'EOF' && ok "POST /v1/quotes reaches the fitted model" || bad "POST /v1/quotes (see $LOG/quote.json)"
import json, sys
path, code, have_key = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
try:
    q = json.load(open(path, encoding="utf-8"))
except Exception as e:  # noqa: BLE001
    print("        HTTP %s, not JSON: %s" % (code, e)); sys.exit(1)
ref = q.get("refusal") or {}
print("        HTTP %s ok=%s refusal=%s %s" % (code, q.get("ok"), ref.get("code"), ref.get("name") or ""))
if code != "200" or ref.get("code") == 5002:
    sys.exit(1)
sys.exit(0 if (q.get("ok") or ref.get("code")) else 1)
EOF
stop_server

echo "== 7. verify CLI"
if uv run lifeline verify --help > "$LOG/verify.log" 2>&1; then ok "uv run lifeline verify --help"
else bad "uv run lifeline verify --help failed"; tail -5 "$LOG/verify.log" | sed 's/^/        /'; fi
