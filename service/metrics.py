"""Prometheus metrics. Queue figures are read from the database, so every API copy reports the same."""

from prometheus_client import Counter, Histogram
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector
from sqlalchemy import Engine, text

REQUESTS = Counter("http_requests_total", "API requests", ["method", "route", "status"])
LATENCY = Histogram("http_request_seconds", "API response time", ["method", "route"])

SINGLE = {
    "review_task_oldest_seconds": ("Age of the oldest unfinished review",
        "SELECT coalesce(extract(epoch FROM now() - min(j.created_at)), 0) FROM jobs j WHERE j.finished_at IS NULL"),
    "review_tasks_retrying": ("Unfinished reviews whose last attempt failed",
        "SELECT count(*) FROM tasks WHERE status <> 'done' AND last_error IS NOT NULL"),
    "human_review_pending": ("Results waiting for a person", "SELECT count(*) FROM queue WHERE decided_seq IS NULL"),
    "human_review_oldest_seconds": ("Age of the oldest result waiting for a person",
        "SELECT coalesce(extract(epoch FROM now() - min(created_at::timestamptz)), 0) FROM queue WHERE decided_seq IS NULL"),
    "bedrock_tokens_input": ("Input tokens used by finished reviews", "SELECT coalesce(sum(tokens_in), 0) FROM tasks"),
    "bedrock_tokens_output": ("Output tokens used by finished reviews", "SELECT coalesce(sum(tokens_out), 0) FROM tasks"),
}
LABELLED = {
    "review_tasks": ("Reviews by state", ["status"], "SELECT status, count(*) FROM tasks GROUP BY 1"),
    "review_results": ("Finished reviews by outcome", ["llm_status"],
        "SELECT llm_status, count(*) FROM tasks WHERE llm_status IS NOT NULL GROUP BY 1"),
    "human_decisions": ("Decisions still in the queue. sampled=true shows how often results that skip review are wrong",
        ["decision", "sampled"],
        "SELECT a.details::json ->> 'decision', (q.reasons LIKE '%random sample%')::text, count(*) "
        "FROM queue q JOIN audit a ON a.seq = q.decided_seq GROUP BY 1, 2"),
}


class DatabaseCollector(Collector):
    def __init__(self, engine: Engine):
        self.engine = engine

    def describe(self):
        return []  # registering must not need the database

    def collect(self):
        with self.engine.begin() as conn:
            for name, (help_text, query) in SINGLE.items():
                yield GaugeMetricFamily(name, help_text, value=float(conn.execute(text(query)).scalar_one()))
            for name, (help_text, labels, query) in LABELLED.items():
                family = GaugeMetricFamily(name, help_text, labels=labels)
                for *values, count in conn.execute(text(query)):
                    family.add_metric(values, count)
                yield family
