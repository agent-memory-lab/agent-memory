"""Count SQLite admission history SELECTs on a fresh, private synthetic database.

Run from the repository root. Use PYTHONPATH to choose the version of the core.
This probe imports a test fixture from the current checkout for both versions.
"""

import hashlib
import json
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))

from test_v8_sqlite_dependency_queries import db, forget, seed


def fingerprint(conn):
    digest = hashlib.sha256()
    for table in ("admission_records", "admission_versions", "admission_tombstones"):
        fields = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")
                  if row[1] != "recorded_at"]
        for row in conn.execute(f"SELECT {','.join(fields)} FROM {table} ORDER BY 1,2"):
            digest.update((json.dumps(tuple(row)) + "\n").encode())
    return digest.hexdigest()


def probe(size, shared):
    with TemporaryDirectory() as root, contextmanager(db.__wrapped__)(Path(root)) as pair:
        repo, conn = pair
        prior = {"source_event_ids": ["removed"], "claim_id": "prior"}
        latest = {"claim_id": "current", "transitions": [{"start_support": None}]}
        for i in range(size):
            last = i == size - 1
            current = latest if shared or last else {**latest, "claim_id": f"c-{i}"}
            seed(conn, f"id-{i:06}", [prior if last else {}, current])
        claims, reads = forget(repo, conn)
        assert claims == {"prior", "current"}
        remaining = conn.execute("SELECT COUNT(*) FROM admission_versions").fetchone()[0]
        assert remaining == (0 if shared else 2 * (size - 1))
        print(size, "shared" if shared else "independent", len(reads), fingerprint(conn),
              flush=True)


if __name__ == "__main__":
    for size in (1000, 10000, 100000):
        for shared in (True, False):
            probe(size, shared)
