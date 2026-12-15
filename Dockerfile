# syntax=docker/dockerfile:1.7
# Lifeline backend: the ONE FastAPI service (book, quotes, policies, settler, web pages) in one container.
# See docs/DEPLOY.md. Build and run locally:
#   docker build -t lifeline-web:local .
#   docker run --rm -p 8787:8787 --env-file .env -v "$PWD/keys:/app/keys:ro" -v "$PWD/data:/app/data" lifeline-web:local
#
# Nothing secret is baked in: the image gets an explicit allowlist of tracked source paths (never `COPY . .`),
# and .dockerignore also drops .env, keys/, data/ and target/. Secrets (CoinGecko key, RPC URLs, Solana keypairs)
# come from the host at run time. The CoinGecko response cache (data/cache) is never in the image.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH" \
    LIFELINE_CLUSTER=devnet \
    LIFELINE_MODEL_PATH=models/model.json

WORKDIR /app

# Dependencies first (cached layer), exactly as pinned in uv.lock, without the dev group.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Runtime source only. The project is installed editable, so the code resolves its repo root to /app
# (templates, static files, models/, docs/PROOF.md, Anchor.toml are read from there).
COPY lifeline/ lifeline/
COPY probe/ probe/
COPY models/ models/
COPY docs/ docs/
COPY Anchor.toml .env.example README.md ./
RUN uv sync --frozen --no-dev && mkdir -p /app/data /app/keys

# Start script: keypairs from env vars (optional), first-boot data (model artifacts, optional book seed), then the
# same uvicorn command as the README, bound to 0.0.0.0:$PORT. It never prints a secret or the seed URL.
COPY --chmod=755 <<'START' /usr/local/bin/lifeline-start
#!/bin/sh
set -eu
cd "${LIFELINE_APP_DIR:-/app}"
mkdir -p data

# 1. Keypairs. Preferred: a secret file per role and LIFELINE_<ROLE>_KEY=<path> (Render: /etc/secrets/<role>.json).
#    Hosts without secret files: put the keypair JSON (the 64-number array) in LIFELINE_<ROLE>_KEY_JSON; it is
#    written to a private temp file and removed from the environment before the server starts.
KEYDIR="${TMPDIR:-/tmp}/lifeline-keys"
for role in admin pricing settler; do
  R=$(printf '%s' "$role" | tr '[:lower:]' '[:upper:]')
  eval "json=\${LIFELINE_${R}_KEY_JSON:-}"
  eval "path=\${LIFELINE_${R}_KEY:-}"
  if [ -n "$json" ] && [ -z "$path" ]; then
    (umask 077; mkdir -p "$KEYDIR"; printf '%s' "$json" > "$KEYDIR/$role.json")
    export "LIFELINE_${R}_KEY=$KEYDIR/$role.json"
    echo "lifeline-start: $role key taken from LIFELINE_${R}_KEY_JSON"
  fi
  unset "LIFELINE_${R}_KEY_JSON"
  json=""
done
for role in pricing settler; do
  R=$(printf '%s' "$role" | tr '[:lower:]' '[:upper:]')
  eval "path=\${LIFELINE_${R}_KEY:-keys/$role.json}"
  if [ ! -f "$path" ]; then
    echo "lifeline-start: missing $role keypair ($path). Set LIFELINE_${R}_KEY to a secret file path or" \
         "LIFELINE_${R}_KEY_JSON to its JSON. See docs/DEPLOY.md." >&2
    exit 1
  fi
done

# 2. First-boot data: optional book seed (made by `bash scripts/public_check.sh --make-seed`), then the tracked
#    model artifacts for /proof when data/ has none. An existing book DB is never overwritten.
python - <<'PY'
import base64, io, os, shutil, tarfile, urllib.request
from pathlib import Path

data = Path("data")
db = Path(os.environ.get("LIFELINE_DB", "").strip() or "data/lifeline.db")
seed_file = os.environ.get("LIFELINE_SEED_FILE", "").strip()
seed_url = os.environ.get("LIFELINE_SEED_URL", "").strip()
if seed_file and not Path(seed_file).is_file():
    print("lifeline-start: LIFELINE_SEED_FILE is set but the file is absent, starting without a seed")
    seed_file = ""
def book_is_empty(path):
    import sqlite3
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return all(con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0 for t in ("quotes", "policies"))
        finally:
            con.close()
    except Exception:  # noqa: BLE001 - unreadable or unknown schema: treat as a real book, never replace it
        return False


allowed = {"lifeline.db", "devnet.json", "calibration.json", "model_train.json", "model.json"}
if seed_file or seed_url:
    if seed_file:
        raw, where = Path(seed_file).read_bytes(), "LIFELINE_SEED_FILE"
    else:
        try:
            with urllib.request.urlopen(seed_url, timeout=60) as r:  # the URL may carry a token: never printed
                raw, where = r.read(), "LIFELINE_SEED_URL"
        except Exception as e:  # noqa: BLE001 - an expired link must not stop a host that already has its book
            if not db.exists():
                raise SystemExit(f"lifeline-start: LIFELINE_SEED_URL download failed ({type(e).__name__})")
            print(f"lifeline-start: LIFELINE_SEED_URL download failed ({type(e).__name__}), keeping data/")
            raw, where = b"", ""
if (seed_file or seed_url) and raw:
    if raw[:2] != b"\x1f\x8b":  # base64 text of the .tar.gz (secret files and env vars are text)
        raw = base64.b64decode(b"".join(raw.split()))
    got = []
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
        for m in tf.getmembers():
            name = Path(m.name).name
            if not m.isfile() or name not in allowed or m.name.lstrip("./") != name:
                continue
            target = db if name == "lifeline.db" else data / name
            if name == "lifeline.db" and target.exists():
                # the book is never overwritten; the small public JSON files are refreshed. One exception for a
                # first cutover: LIFELINE_SEED_REPLACE_EMPTY=1 replaces a book that has no quotes and no policies.
                if not (os.environ.get("LIFELINE_SEED_REPLACE_EMPTY") == "1" and book_is_empty(target)):
                    continue
                for ext in ("-wal", "-shm"):
                    Path(str(target) + ext).unlink(missing_ok=True)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tf.extractfile(m).read())
            got.append(name)
    print(f"lifeline-start: seeded {', '.join(sorted(got)) or 'nothing'} from {where}")
for name in ("calibration.json", "model_train.json", "model.json"):
    if not (data / name).exists() and Path("models", name).exists():
        shutil.copyfile(Path("models", name), data / name)
        print(f"lifeline-start: data/{name} <- models/{name}")
PY

# 3. The README command (`uv run uvicorn lifeline.api.app:app ...`), on all interfaces and the host's $PORT.
#    One worker only: the background loops run inside the process. The host's TLS proxy sits in front, so trust
#    its X-Forwarded-* headers (uvicorn reads FORWARDED_ALLOW_IPS; proxy headers are on by default).
export FORWARDED_ALLOW_IPS="${FORWARDED_ALLOW_IPS:-*}"
exec uvicorn lifeline.api.app:app --host 0.0.0.0 --port "${PORT:-8787}"
START
# A Windows checkout with core.autocrlf=true gives this file CRLF line ends; strip them from the script.
RUN sed -i 's/\r$//' /usr/local/bin/lifeline-start && sh -n /usr/local/bin/lifeline-start

ENV PORT=8787
EXPOSE 8787
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/v1/health' % os.environ.get('PORT','8787'), timeout=8)" || exit 1
CMD ["lifeline-start"]
