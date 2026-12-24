"""Audit log and human review queue in one SQLite file.

The audit log is append-only and hash-chained, so edits and gaps are detectable.
It is not tamper-proof: someone who can write to the file could rebuild the whole
chain, or drop the newest entries. Keep a copy of the latest hash elsewhere.

Human decisions exist only as audit entries, so they get the same protection.
"""

import getpass
import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

DEFAULT_DB = os.environ.get("GOVERNANCE_DB", "governance.db")
GENESIS = "0" * 64

_SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, event TEXT NOT NULL,
    details TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
    BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
    BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TABLE IF NOT EXISTS queue (
    item_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, position INTEGER NOT NULL,
    review_id TEXT NOT NULL, created_at TEXT NOT NULL, reasons TEXT NOT NULL,
    result TEXT NOT NULL, labels TEXT NOT NULL, UNIQUE (run_id, position)
);
"""


class GovernanceError(ValueError):
    pass


def sha256(data: bytes | str) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Store:
    def __init__(self, path: str = DEFAULT_DB, actor: str | None = None):
        self.actor = actor or getpass.getuser()
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA secure_delete = ON")
        self.db.executescript(_SCHEMA)

    def close(self):
        self.db.close()

    @contextmanager
    def transaction(self):
        """All or nothing. Takes the write lock first, so parallel runs cannot fork the chain."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # --- audit log -----------------------------------------------------------

    @staticmethod
    def _hash(seq, at, actor, event, details, prev_hash) -> str:
        return sha256(canonical([seq, at, actor, event, details, prev_hash]))

    def _append(self, event: str, details: dict):
        last = self.db.execute("SELECT seq, hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        seq, prev = (last["seq"] + 1, last["hash"]) if last else (1, GENESIS)
        row = (seq, now(), self.actor, event, canonical(details), prev)
        self.db.execute("INSERT INTO audit VALUES (?, ?, ?, ?, ?, ?, ?)", (*row, self._hash(*row)))

    def record(self, event: str, details: dict):
        with self.transaction():
            self._append(event, details)

    def events(self, event: str) -> list[dict]:
        rows = self.db.execute("SELECT * FROM audit WHERE event = ? ORDER BY seq", (event,))
        return [{**dict(r), "details": json.loads(r["details"])} for r in rows]

    def verify(self) -> tuple[int, str]:
        """Return (entries, latest hash), or raise if the chain is broken."""
        prev, count = GENESIS, 0
        for count, r in enumerate(self.db.execute("SELECT * FROM audit ORDER BY seq"), 1):
            expected = self._hash(r["seq"], r["at"], r["actor"], r["event"], r["details"], prev)
            if r["seq"] != count or r["prev_hash"] != prev or r["hash"] != expected:
                raise GovernanceError(f"The audit log was altered at or before entry {r['seq']}")
            prev = r["hash"]
        return count, prev

    # --- review queue --------------------------------------------------------

    def finish_run(self, run_id: str, results: list[dict], labels: dict, details: dict) -> int:
        """Queue every pending result and log the end of the run, in one transaction."""
        pending = [(i, r) for i, r in enumerate(results) if r["review_status"] == "pending"]
        with self.transaction():
            for position, r in pending:
                content = {k: v for k, v in r.items() if k != "raw_response"}
                self.db.execute(
                    "INSERT INTO queue (run_id, position, review_id, created_at, reasons, result, labels) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (run_id, position, r["review_id"], now(), canonical(r["review_reasons"]),
                     canonical(content), canonical(labels)))
            self._append("run_finished", {"run_id": run_id, "queued": len(pending), **details})
        return len(pending)

    def decisions(self) -> dict[tuple[str, int], dict]:
        """Latest decision for each (run_id, position)."""
        return {(d["details"]["run_id"], d["details"]["position"]):
                {**d["details"], "reviewer": d["actor"], "at": d["at"]} for d in self.events("review_decided")}

    def items(self) -> list[dict]:
        decided = self.decisions()
        out = []
        for r in self.db.execute("SELECT * FROM queue ORDER BY item_id"):
            item = {**dict(r), **{k: json.loads(r[k]) for k in ("reasons", "result", "labels")}}
            item["decision"] = decided.get((item["run_id"], item["position"]))
            out.append(item)
        return out

    def item(self, item_id: int) -> dict:
        found = next((i for i in self.items() if i["item_id"] == item_id), None)
        if not found:
            raise GovernanceError(f"There is no queue item {item_id}")
        return found

    def decide(self, item_id: int, changes: dict, reason: str = "", revise: bool = False) -> dict:
        """Confirm the labels (no changes) or override some of them."""
        with self.transaction():
            item = self.item(item_id)
            if item["decision"] and not revise:
                raise GovernanceError(f"Item {item_id} was already decided by {item['decision']['reviewer']}. "
                                      "Use --revise to replace that decision")
            if changes and not reason.strip():
                raise GovernanceError("An override needs a reason")
            for name, value in changes.items():
                if name not in item["labels"]:
                    raise GovernanceError(f"Unknown field '{name}'. Use one of: {', '.join(item['labels'])}")
                if value not in item["labels"][name]:
                    raise GovernanceError(f"'{value}' is not valid for {name}. Use one of: "
                                          + ", ".join(map(str, item["labels"][name])))
            empty = [f for f in item["labels"] if changes.get(f, item["result"][f]) is None]
            if empty:
                raise GovernanceError(f"The model gave no answer, so set every field. Missing: {', '.join(empty)}")
            details = {
                "item_id": item_id, "run_id": item["run_id"], "position": item["position"],
                "review_id": item["review_id"], "decision": "overridden" if changes else "confirmed",
                "changes": {f: {"from": item["result"][f], "to": v} for f, v in changes.items()}, "reason": reason,
            }
            self._append("review_decided", details)
        return details

    def purge(self, older_than_days: int | None = None, review_id: str | None = None) -> int:
        """Delete review text from the queue. Decisions stay in the audit log, without the text."""
        cutoff = None
        if older_than_days is not None:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=older_than_days)).isoformat(timespec="milliseconds")
        with self.transaction():
            ids = [i["item_id"] for i in self.items()
                   if (review_id is not None and i["review_id"] == review_id)
                   or (cutoff is not None and i["decision"] and i["created_at"] < cutoff)]
            self.db.executemany("DELETE FROM queue WHERE item_id = ?", [(i,) for i in ids])
            self._append("queue_purged", {"items": len(ids), "older_than_days": older_than_days, "review_id": review_id})
        return len(ids)
