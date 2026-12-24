"""Audit log and human review queue.

Works on SQLite (command line) and PostgreSQL (service).

The audit log is append-only and hash-chained, so edits and gaps are detectable.
It is not tamper-proof: someone with owner access to the database could rebuild the
whole chain, or drop the newest entries. Keep a copy of the latest hash elsewhere.

Human decisions exist only as audit entries, so they get the same protection.
"""

import getpass
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import (
    Column, Connection, Engine, Index, Integer, MetaData, String, Table, Text, UniqueConstraint,
    create_engine, delete, event, func, insert, select, text, update,
)

DEFAULT_DB = os.environ.get("GOVERNANCE_DB", "governance.db")
GENESIS = "0" * 64
AUDIT_LOCK = 7_301_945  # any fixed number; writers take this Postgres lock in turn

metadata = MetaData()

audit = Table(
    "audit", metadata,
    Column("seq", Integer, primary_key=True, autoincrement=False),
    Column("at", String, nullable=False),
    Column("actor", String, nullable=False),
    Column("event", String, nullable=False),
    Column("run_id", String),
    Column("details", Text, nullable=False),
    Column("prev_hash", String(64), nullable=False),
    Column("hash", String(64), nullable=False),
    Index("audit_by_event", "event", "run_id"),
)

queue = Table(
    "queue", metadata,
    Column("item_id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String, nullable=False),
    Column("position", Integer, nullable=False),
    Column("review_id", String, nullable=False, index=True),
    Column("created_at", String, nullable=False),
    Column("reasons", Text, nullable=False),
    Column("result", Text, nullable=False),
    Column("labels", Text, nullable=False),
    Column("decided_seq", Integer, index=True),  # the audit entry holding the latest decision
    UniqueConstraint("run_id", "position"),
    sqlite_autoincrement=True,
)

SQLITE_GUARDS = [
    f"CREATE TRIGGER IF NOT EXISTS audit_no_{op.lower()} BEFORE {op} ON audit "
    "BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END" for op in ("UPDATE", "DELETE")
]
POSTGRES_GUARDS = [
    "CREATE OR REPLACE FUNCTION audit_append_only() RETURNS trigger LANGUAGE plpgsql AS "
    "$$ BEGIN RAISE EXCEPTION 'the audit log is append-only'; END $$",
    "CREATE OR REPLACE TRIGGER audit_guard BEFORE UPDATE OR DELETE OR TRUNCATE ON audit "
    "FOR EACH STATEMENT EXECUTE FUNCTION audit_append_only()",
]


class GovernanceError(ValueError):
    """The request is not valid."""


class NotFound(GovernanceError):
    pass


class AlreadyDecided(GovernanceError):
    pass


def sha256(data: bytes | str) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="milliseconds")


def make_engine(target: str) -> Engine:
    """Accept a SQLAlchemy URL, or a path to a SQLite file."""
    engine = create_engine(target if "://" in target else f"sqlite:///{target}", pool_pre_ping=True)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def on_connect(connection, _):
            connection.isolation_level = None  # let the BEGIN below control transactions
            connection.execute("PRAGMA busy_timeout = 30000")
            connection.execute("PRAGMA secure_delete = ON")

        @event.listens_for(engine, "begin")
        def on_begin(connection):
            connection.exec_driver_sql("BEGIN IMMEDIATE")
    return engine


def create_schema(engine: Engine):
    metadata.create_all(engine)
    guards = SQLITE_GUARDS if engine.dialect.name == "sqlite" else POSTGRES_GUARDS
    with engine.begin() as conn:
        for statement in guards:
            conn.execute(text(statement))


class Store:
    """Every write happens inside a transaction that the caller can extend.

    On Postgres the audit lock is always taken last, in append(). Keeping that order
    everywhere is what prevents deadlocks.
    """

    def __init__(self, target: str | Engine = DEFAULT_DB, actor: str | None = None):
        self.actor = actor or getpass.getuser()
        self.engine = target if isinstance(target, Engine) else make_engine(target)
        if self.engine.dialect.name == "sqlite":
            create_schema(self.engine)

    def close(self):
        self.engine.dispose()

    # --- audit log -----------------------------------------------------------

    @staticmethod
    def _hash(row: dict) -> str:
        return sha256(canonical([row[k] for k in ("seq", "at", "actor", "event", "run_id", "details", "prev_hash")]))

    def append(self, conn: Connection, event_name: str, details: dict, run_id: str | None = None,
               actor: str | None = None) -> int:
        if conn.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": AUDIT_LOCK})
        last = conn.execute(select(audit.c.seq, audit.c.hash).order_by(audit.c.seq.desc()).limit(1)).first()
        row = {"seq": last.seq + 1 if last else 1, "at": now(), "actor": actor or self.actor, "event": event_name,
               "run_id": run_id, "details": canonical(details), "prev_hash": last.hash if last else GENESIS}
        conn.execute(insert(audit).values(**row, hash=self._hash(row)))
        return row["seq"]

    def record(self, event_name: str, details: dict, run_id: str | None = None, actor: str | None = None):
        with self.engine.begin() as conn:
            self.append(conn, event_name, details, run_id, actor)

    def events(self, event_name: str, run_id: str | None = None) -> list[dict]:
        query = select(audit).where(audit.c.event == event_name).order_by(audit.c.seq)
        if run_id is not None:
            query = query.where(audit.c.run_id == run_id)
        with self.engine.begin() as conn:
            return [{**r, "details": json.loads(r["details"])} for r in conn.execute(query).mappings()]

    def verify(self) -> tuple[int, str]:
        """Return (entries, latest hash), or raise if the chain is broken."""
        prev, count = GENESIS, 0
        with self.engine.begin() as conn:
            for count, r in enumerate(conn.execute(select(audit).order_by(audit.c.seq)).mappings(), 1):
                if r["seq"] != count or r["prev_hash"] != prev or r["hash"] != self._hash(r):
                    raise GovernanceError(f"The audit log was altered at or before entry {r['seq']}")
                prev = r["hash"]
        return count, prev

    def has_hash(self, value: str) -> bool:
        with self.engine.begin() as conn:
            return conn.execute(select(audit.c.seq).where(audit.c.hash == value)).first() is not None

    # --- review queue --------------------------------------------------------

    @staticmethod
    def enqueue(conn: Connection, run_id: str, position: int, result: dict, labels: dict):
        content = {k: v for k, v in result.items() if k != "raw_response"}
        conn.execute(insert(queue).values(
            run_id=run_id, position=position, review_id=result["review_id"], created_at=now(),
            reasons=canonical(result["review_reasons"]), result=canonical(content), labels=canonical(labels)))

    def finish_run(self, run_id: str, results: list[dict], labels: dict, details: dict) -> int:
        """Queue every pending result and log the end of the run, in one transaction."""
        pending = [(i, r) for i, r in enumerate(results) if r["review_status"] == "pending"]
        with self.engine.begin() as conn:
            for position, r in pending:
                self.enqueue(conn, run_id, position, r, labels)
            self.append(conn, "run_finished", {"queued": len(pending), **details}, run_id)
        return len(pending)

    def decisions(self, run_id: str) -> dict[int, dict]:
        """Latest decision for each position in a run."""
        return {d["details"]["position"]: {**d["details"], "reviewer": d["actor"], "at": d["at"]}
                for d in self.events("review_decided", run_id)}

    @staticmethod
    def _items(conn: Connection, query) -> list[dict]:
        joined = query.add_columns(audit.c.actor.label("d_actor"), audit.c.at.label("d_at"),
                                   audit.c.details.label("d_details"))
        items = []
        for r in conn.execute(joined).mappings():
            item = {k: r[k] for k in ("item_id", "run_id", "position", "review_id", "created_at")}
            item |= {k: json.loads(r[k]) for k in ("reasons", "result", "labels")}
            item["decision"] = ({**json.loads(r["d_details"]), "reviewer": r["d_actor"], "at": r["d_at"]}
                                if r["d_details"] else None)
            items.append(item)
        return items

    @staticmethod
    def _query():
        return select(queue).select_from(queue.outerjoin(audit, queue.c.decided_seq == audit.c.seq)).order_by(queue.c.item_id)

    def items(self, pending_only: bool = False, after: int = 0, limit: int | None = None) -> list[dict]:
        query = self._query().where(queue.c.item_id > after).limit(limit)
        if pending_only:
            query = query.where(queue.c.decided_seq.is_(None))
        with self.engine.begin() as conn:
            return self._items(conn, query)

    def pending_count(self) -> int:
        with self.engine.begin() as conn:
            return conn.execute(select(func.count()).select_from(queue).where(queue.c.decided_seq.is_(None))).scalar_one()

    def item(self, item_id: int, conn: Connection | None = None) -> dict:
        if conn is None:
            with self.engine.begin() as conn:
                return self.item(item_id, conn)
        found = self._items(conn, self._query().where(queue.c.item_id == item_id))
        if not found:
            raise NotFound(f"There is no queue item {item_id}")
        return found[0]

    def decide(self, item_id: int, changes: dict, reason: str = "", revise: bool = False,
               actor: str | None = None) -> dict:
        """Confirm the labels (no changes) or override some of them."""
        with self.engine.begin() as conn:
            # Lock the row, so two reviewers cannot both be first.
            conn.execute(select(queue.c.item_id).where(queue.c.item_id == item_id).with_for_update())
            item = self.item(item_id, conn)
            if item["decision"] and not revise:
                raise AlreadyDecided(f"Item {item_id} was already decided by {item['decision']['reviewer']}. "
                                     "Ask to revise it to replace that decision")
            if changes and not reason.strip():
                raise GovernanceError("An override needs a reason")
            for name, value in changes.items():
                if name not in item["labels"]:
                    raise GovernanceError(f"Unknown field '{name}'. Use one of: {', '.join(item['labels'])}")
                # The type check stops 1 and 0 passing as true and false.
                if not any(value == v and type(value) is type(v) for v in item["labels"][name]):
                    raise GovernanceError(f"'{value}' is not valid for {name}. Use one of: "
                                          + ", ".join(map(str, item["labels"][name])))
            empty = [f for f in item["labels"] if changes.get(f, item["result"][f]) is None]
            if empty:
                raise GovernanceError(f"The model gave no answer, so set every field. Missing: {', '.join(empty)}")
            details = {
                "item_id": item_id, "position": item["position"], "review_id": item["review_id"],
                "decision": "overridden" if changes else "confirmed",
                "changes": {f: {"from": item["result"][f], "to": v} for f, v in changes.items()}, "reason": reason,
            }
            seq = self.append(conn, "review_decided", details, item["run_id"], actor)
            conn.execute(update(queue).where(queue.c.item_id == item_id).values(decided_seq=seq))
        return details

    def purge(self, older_than_days: int | None = None, review_id: str | None = None) -> int:
        """Delete review text from the queue. Decisions stay in the audit log, without the text."""
        if (older_than_days is None) == (review_id is None):
            raise GovernanceError("Give either an age or a review ID")
        if review_id is not None:
            which = queue.c.review_id == review_id
        else:
            which = queue.c.decided_seq.is_not(None) & (queue.c.created_at < days_ago(older_than_days))
        with self.engine.begin() as conn:
            count = conn.execute(delete(queue).where(which)).rowcount
            self.append(conn, "queue_purged", {"items": count, "older_than_days": older_than_days, "review_id": review_id})
        return count


def apply_decision(result: dict, decision: dict | None) -> dict:
    """Return the result with a person's decision merged in."""
    if not decision:
        return result
    return {**result, **{f: c["to"] for f, c in decision["changes"].items()}, "review_status": decision["decision"],
            "reviewer": decision["reviewer"], "reviewed_at": decision["at"], "review_reason": decision["reason"]}
