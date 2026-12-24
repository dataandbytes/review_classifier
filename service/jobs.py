"""Job queue in PostgreSQL.

One task per review. A worker claims a task under a lease, so a crashed worker's
task is picked up again, and no work already finished is repeated.

Lock order, to avoid deadlocks: jobs, tasks, queue, audit.
"""

import json
import uuid

from sqlalchemy import (
    Boolean, Column, DateTime, Engine, ForeignKey, Index, Integer, String, Table, Text, UniqueConstraint,
    delete, func, insert, select, text, update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from governance import GovernanceError, NotFound, Store, apply_decision, canonical, metadata, queue, sha256

jobs = Table(
    "jobs", metadata,
    Column("job_id", String, primary_key=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("created_by", String, nullable=False),
    Column("idempotency_key", String),
    Column("input_sha256", String(64), nullable=False),
    Column("profile", String, nullable=False),
    Column("total", Integer, nullable=False),
    Column("info", Text, nullable=False),
    Column("finished_at", DateTime(timezone=True)),
    Column("erased", Boolean, nullable=False, server_default="false"),
    UniqueConstraint("created_by", "idempotency_key"),
)

tasks = Table(
    "tasks", metadata,
    Column("job_id", String, ForeignKey("jobs.job_id"), primary_key=True),
    Column("position", Integer, primary_key=True),
    Column("review_id", String, nullable=False, index=True),
    Column("review", Text),
    Column("status", String, nullable=False, server_default="queued"),  # queued, running, done
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("run_after", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("lease", String),
    Column("last_error", Text),
    Column("result", Text),
    Column("llm_status", String),
    Column("versions_sha256", String(64)),
    Column("tokens_in", Integer, nullable=False, server_default="0"),
    Column("tokens_out", Integer, nullable=False, server_default="0"),
    Column("erased", Boolean, nullable=False, server_default="false"),
    Index("tasks_to_run", "run_after", postgresql_where=text("status <> 'done'")),
)

versions = Table(
    "versions", metadata,
    Column("job_id", String, ForeignKey("jobs.job_id"), primary_key=True),
    Column("versions_sha256", String(64), primary_key=True),
    Column("versions", Text, nullable=False),
)

ERASE = {"review": None, "result": None, "last_error": None, "lease": None, "status": "done", "erased": True}


class Conflict(GovernanceError):
    pass


def seconds(n: int):
    return func.make_interval(0, 0, 0, 0, 0, 0, n)


class Jobs:
    def __init__(self, engine: Engine, actor: str):
        self.engine = engine
        self.store = Store(engine, actor=actor)

    # --- submitting and reading ----------------------------------------------

    def submit(self, reviews: list[dict], info: dict, profile: str, user: str, key: str | None = None) -> tuple[str, bool]:
        """Return (job_id, created). The same key and content returns the first job again."""
        digest = sha256(canonical([profile, reviews]))
        job_id = uuid.uuid4().hex
        try:
            with self.engine.begin() as conn:
                conn.execute(insert(jobs).values(job_id=job_id, created_by=user, idempotency_key=key, input_sha256=digest,
                                                 profile=profile, total=len(reviews), info=canonical(info)))
                conn.execute(insert(tasks), [{"job_id": job_id, "position": i, "review_id": r["id"], "review": canonical(r)}
                                             for i, r in enumerate(reviews)])
                self.store.append(conn, "job_submitted", {"input_sha256": digest, "profile": profile,
                                                          "total_reviews": len(reviews), **info}, job_id, user)
            return job_id, True
        except IntegrityError:
            with self.engine.begin() as conn:
                first = conn.execute(select(jobs).where(jobs.c.created_by == user, jobs.c.idempotency_key == key)).first()
            if key is None or first is None:
                raise
            if first.input_sha256 != digest:
                raise Conflict("This Idempotency-Key was already used for different reviews")
            return first.job_id, False

    def job(self, job_id: str) -> dict:
        with self.engine.begin() as conn:
            row = conn.execute(select(jobs).where(jobs.c.job_id == job_id)).mappings().first()
            if not row:
                raise NotFound(f"There is no job {job_id}")
            counts = dict(conn.execute(select(tasks.c.status, func.count()).where(tasks.c.job_id == job_id)
                                       .group_by(tasks.c.status)).all())
            llm = dict(conn.execute(select(tasks.c.llm_status, func.count()).where(
                tasks.c.job_id == job_id, tasks.c.llm_status.is_not(None)).group_by(tasks.c.llm_status)).all())
            pending = conn.execute(select(func.count()).select_from(queue).where(
                queue.c.run_id == job_id, queue.c.decided_seq.is_(None))).scalar_one()
            used = conn.execute(select(versions.c.versions_sha256, versions.c.versions).where(versions.c.job_id == job_id)).all()
            errors = conn.execute(select(tasks.c.last_error).where(
                tasks.c.job_id == job_id, tasks.c.status != "done", tasks.c.last_error.is_not(None)).distinct().limit(3)).scalars().all()
        done = counts.get("done", 0)
        return {
            "job_id": job_id, "created_at": row["created_at"].isoformat(), "created_by": row["created_by"],
            "profile": row["profile"], "status": "finished" if row["finished_at"] else "running" if done else "queued",
            "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None,
            "total": row["total"], "done": done, "llm_status_counts": llm, "waiting_for_review": pending,
            "retry_errors": errors, **json.loads(row["info"]), "versions": {h: json.loads(v) for h, v in used},
        }

    def results(self, job_id: str, offset: int = 0, limit: int = 100) -> list[dict]:
        """Results in input order, with human decisions merged in. Unfinished reviews are marked as such."""
        with self.engine.begin() as conn:
            rows = conn.execute(select(tasks).where(tasks.c.job_id == job_id, tasks.c.position >= offset)
                                .order_by(tasks.c.position).limit(limit)).mappings().all()
        decisions = self.store.decisions(job_id)
        out = []
        for r in rows:
            base = {"position": r["position"], "review_id": r["review_id"], "versions_sha256": r["versions_sha256"]}
            if r["erased"]:
                out.append({**base, "status": "erased"})
            elif r["status"] != "done":
                out.append({**base, "status": "not_finished"})
            else:
                out.append({**base, **apply_decision(json.loads(r["result"]), decisions.get(r["position"]))})
        return out

    # --- working -------------------------------------------------------------

    def claim(self, lease_seconds: int) -> dict | None:
        """Take the next due task, or one whose lease ran out."""
        due = (select(tasks.c.job_id, tasks.c.position).where(tasks.c.status != "done", tasks.c.run_after <= func.now())
               .order_by(tasks.c.run_after, tasks.c.job_id, tasks.c.position).limit(1)
               .with_for_update(skip_locked=True).cte("due"))
        lease = uuid.uuid4().hex
        with self.engine.begin() as conn:
            row = conn.execute(
                update(tasks).where(tasks.c.job_id == due.c.job_id, tasks.c.position == due.c.position)
                .values(status="running", attempts=tasks.c.attempts + 1, lease=lease, run_after=func.now() + seconds(lease_seconds))
                .returning(tasks.c.job_id, tasks.c.position, tasks.c.review, tasks.c.attempts)).mappings().first()
            if not row:
                return None
            profile = conn.execute(select(jobs.c.profile).where(jobs.c.job_id == row["job_id"])).scalar_one()
        return {**row, "review": json.loads(row["review"]), "lease": lease, "profile": profile}

    @staticmethod
    def _held(task: dict):
        return (tasks.c.job_id == task["job_id"], tasks.c.position == task["position"], tasks.c.lease == task["lease"])

    def retry_later(self, task: dict, error: str, delay_seconds: int):
        with self.engine.begin() as conn:
            conn.execute(update(tasks).where(*self._held(task)).values(
                status="queued", lease=None, last_error=error[:500], run_after=func.now() + seconds(delay_seconds)))

    def record_versions(self, job_id: str, used: dict) -> str:
        """Store the versions behind a result. A job can span a deployment, so it can have several."""
        body = canonical(used)
        digest = sha256(body)
        with self.engine.begin() as conn:
            new = conn.execute(pg_insert(versions).values(job_id=job_id, versions_sha256=digest, versions=body)
                               .on_conflict_do_nothing().returning(versions.c.job_id)).first()
            if new:
                self.store.append(conn, "versions_used", used, job_id)
        return digest

    def complete(self, task: dict, result: dict, labels: dict, versions_sha256: str, tokens: dict) -> bool:
        """Save a result and queue it for review if needed. False if the lease was lost."""
        with self.engine.begin() as conn:
            # Taking the job first makes the last two finishers see each other.
            conn.execute(select(jobs.c.job_id).where(jobs.c.job_id == task["job_id"]).with_for_update())
            saved = conn.execute(update(tasks).where(*self._held(task)).values(
                status="done", lease=None, last_error=None, result=canonical(result), llm_status=result["status"],
                versions_sha256=versions_sha256, tokens_in=tokens.get("input", 0), tokens_out=tokens.get("output", 0))).rowcount
            if not saved:
                return False
            if result["review_status"] == "pending":
                self.store.enqueue(conn, task["job_id"], task["position"], result, labels)
            self._finish_if_done(conn, task["job_id"])
        return True

    def _finish_if_done(self, conn, job_id: str):
        """The caller must hold the lock on the job row."""
        left = conn.execute(select(func.count()).select_from(tasks).where(
            tasks.c.job_id == job_id, tasks.c.status != "done")).scalar_one()
        if left:
            return
        changed = conn.execute(update(jobs).where(jobs.c.job_id == job_id, jobs.c.finished_at.is_(None))
                               .values(finished_at=func.now())).rowcount
        if changed:
            counts = dict(conn.execute(select(func.coalesce(tasks.c.llm_status, "erased"), func.count())
                                       .where(tasks.c.job_id == job_id).group_by(tasks.c.llm_status)).all())
            queued = conn.execute(select(func.count()).select_from(queue).where(queue.c.run_id == job_id)).scalar_one()
            self.store.append(conn, "run_finished", {"status_counts": counts, "queued": queued}, job_id)

    # --- erasing -------------------------------------------------------------

    def erase_review(self, review_id: str, actor: str | None = None) -> int:
        """Remove one review's text and results everywhere. Decisions stay in the audit log, without text."""
        with self.engine.begin() as conn:
            affected = select(tasks.c.job_id).where(tasks.c.review_id == review_id, ~tasks.c.erased)
            job_ids = conn.execute(select(jobs.c.job_id).where(jobs.c.job_id.in_(affected))
                                   .order_by(jobs.c.job_id).with_for_update()).scalars().all()
            count = conn.execute(update(tasks).where(tasks.c.review_id == review_id, ~tasks.c.erased).values(**ERASE)).rowcount
            conn.execute(delete(queue).where(queue.c.review_id == review_id))
            for job_id in job_ids:
                self._finish_if_done(conn, job_id)
            self.store.append(conn, "review_erased", {"review_id": review_id, "copies": count}, actor=actor)
        return count

    def apply_retention(self, days: int) -> int:
        """Erase finished jobs older than this, unless a review is still waiting for a person."""
        waiting = select(queue.c.run_id).where(queue.c.decided_seq.is_(None))
        with self.engine.begin() as conn:
            old = conn.execute(select(jobs.c.job_id).where(
                ~jobs.c.erased, jobs.c.finished_at < func.now() - seconds(days * 86400), jobs.c.job_id.not_in(waiting))
                .order_by(jobs.c.job_id).with_for_update(skip_locked=True)).scalars().all()
            if old:
                conn.execute(update(tasks).where(tasks.c.job_id.in_(old)).values(**ERASE))
                conn.execute(delete(queue).where(queue.c.run_id.in_(old)))
                conn.execute(update(jobs).where(jobs.c.job_id.in_(old)).values(erased=True))
                self.store.append(conn, "retention_applied", {"days": days, "jobs": old})
        return len(old)
