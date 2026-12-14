"""Print a manifest of every sealed book commit (seq, kind, root, count, time range) as canonical JSON.

Stopgap external timestamp while commits are not yet anchored onchain: publish the output somewhere with an
independent clock (a pushed git commit, a public gist, a post). Anyone can later check that the onchain
BookCommit roots equal these, so the batches cannot have been rewritten after the covered windows ended.

    uv run python -m lifeline.api.roots [--db data/lifeline.db]

Opens the database read-only (safe while the backend runs).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import time

from ..codec.canonical import canonical_json


def manifest(db_path: str, now: int | None = None) -> dict:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    cols = {r[1] for r in conn.execute("PRAGMA table_info(book_commits)")}
    extra = ", outcome_deadline" if "outcome_deadline" in cols else ""
    rows = [dict(r) for r in conn.execute(
        f"SELECT seq, kind, root_hex, count, from_ts, to_ts, created_at, status, tx_sig{extra} "
        f"FROM book_commits ORDER BY seq")]
    conn.close()
    body = {"schema": "lifeline.book_roots/1", "generated_at": int(time.time()) if now is None else now,
            "commits": rows}
    body["manifest_sha256"] = hashlib.sha256(canonical_json({k: v for k, v in body.items()})).hexdigest()
    return body


def main(argv: list[str] | None = None) -> int:
    from .. import cluster
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(cluster.db_path()))
    a = ap.parse_args(argv)
    sys.stdout.write(json.dumps(manifest(a.db), indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
