"""Worker: claims reviews, classifies them and saves the results. Run as many as you need."""

import logging
import os
import signal
import socket
import threading
import time
from pathlib import Path

from sqlalchemy.exc import OperationalError, SQLAlchemyError

from classifier import LLMError, ReviewClassifier, failed_result, route
from governance import make_engine
from profiles import available_profiles, load_profile
from service.jobs import Jobs
from service.logs import log, setup_logging
from service.settings import database_url, number

logger = logging.getLogger("worker")
HEARTBEAT = Path(os.environ.get("HEARTBEAT_FILE", "/tmp/worker-alive"))
LEASE_SECONDS = 900  # longer than the slowest possible review
MAX_BACKOFF_SECONDS = 1800
SAVE_RETRY_SECONDS = (1, 3, 10, 30)


def backoff(attempt: int) -> int:
    """30s, 1m, 2m, and so on, up to 30m."""
    return min(30 * 2 ** (attempt - 1), MAX_BACKOFF_SECONDS)


class Worker:
    def __init__(self, jobs: Jobs, max_attempts: int = 12, make_classifier=ReviewClassifier):
        self.jobs, self.max_attempts, self.make_classifier = jobs, max_attempts, make_classifier
        self.classifiers = {}

    def classifier(self, profile: str) -> ReviewClassifier:
        if profile not in self.classifiers:
            self.classifiers[profile] = self.make_classifier(profile=load_profile(profile))
        return self.classifiers[profile]

    def run_one(self) -> bool:
        """Process one task. False if there was nothing to do."""
        task = self.jobs.claim(LEASE_SECONDS)
        if not task:
            return False
        where = {"job_id": task["job_id"], "position": task["position"], "attempt": task["attempts"]}
        try:
            classifier = self.classifier(task["profile"])
        except Exception as e:  # for example, a profile removed since the job was sent
            self.jobs.retry_later(task, f"Cannot load profile {task['profile']}: {e}", MAX_BACKOFF_SECONDS)
            logger.exception("cannot load profile", extra={"fields": where})
            return True
        classifier.tokens.clear()
        last_try = task["attempts"] >= self.max_attempts
        try:
            if task["attempts"] > self.max_attempts:
                raise RuntimeError("Gave up: earlier attempts ended without a result")
            result = classifier.classify(task["review"], raise_retryable=not last_try)
        except LLMError as e:
            # Trouble with Bedrock or our access to it. Do not flood reviewers with rules-only results.
            delay = backoff(task["attempts"])
            self.jobs.retry_later(task, str(e), delay)
            log(logger, "will retry", logging.WARNING, **where, error=str(e), delay_seconds=delay)
            return True
        except Exception as e:  # one bad review must not stop the worker
            logger.exception("classification crashed", extra={"fields": where})
            result = failed_result(task["review"], e)
        route(result, task["job_id"])
        saved = self.save(task, result, classifier)
        log(logger, "classified" if saved else "lease lost, result discarded", **where, status=result.status,
            review_status=result.review_status, seconds=result.processing_time_seconds, request_id=result.request_id)
        return True


    def save(self, task: dict, result, classifier: ReviewClassifier) -> bool:
        """Keep trying through a short database outage, rather than lose a model answer already paid for."""
        for delay in (*SAVE_RETRY_SECONDS, None):
            try:
                digest = self.jobs.record_versions(task["job_id"], classifier.versions())
                return self.jobs.complete(task, result.to_dict(), classifier.labels(), digest, dict(classifier.tokens))
            except OperationalError:
                if delay is None:
                    raise  # the lease will run out and the review will be done again
                time.sleep(delay)


def main():
    setup_logging()
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())  # finish the current review, then exit
    retention_days = number("RETENTION_DAYS", 0)
    jobs = Jobs(make_engine(database_url()), actor=f"worker:{socket.gethostname()}")
    worker = Worker(jobs, number("MAX_ATTEMPTS", 12))
    for name in available_profiles():
        worker.classifier(name).client  # stop now if the AWS settings are incomplete, not when work arrives
    log(logger, "started", retention_days=retention_days or None)
    next_retention = 0.0
    while not stop.is_set():
        HEARTBEAT.touch()
        try:
            if retention_days and time.monotonic() >= next_retention:
                next_retention = time.monotonic() + 3600
                if count := jobs.apply_retention(retention_days):
                    log(logger, "retention applied", jobs=count)
            if not worker.run_one():
                stop.wait(2)
        except SQLAlchemyError as e:
            log(logger, "database error", logging.ERROR, error=type(e).__name__)
            stop.wait(10)
    log(logger, "stopped")


if __name__ == "__main__":
    main()
