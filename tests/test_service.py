import json
import time
from concurrent.futures import ThreadPoolExecutor

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry, generate_latest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, OperationalError

import classifier as c
import service.jobs  # noqa: F401  (registers the tables before the pg fixture creates them)
from governance import make_engine
from service.api import MAX_BODY_BYTES, create_app
from service.auth import TokenVerifier
from service.jobs import Jobs
from service.metrics import DatabaseCollector
from service.settings import SettingsError
from service.setup_db import setup
from service.worker import Worker, backoff
from tests.conftest import TEST_DATABASE_URL, needs_postgres
from tests.test_classifier import VALID, FakeBedrock, aws_error

pytestmark = needs_postgres

KEY, OTHER_KEY = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
ISSUER, AUDIENCE = "https://login.example.com", "review-api"
REVIEW = {"id": "R1", "title": "Bad", "text": "It caught fire and left smoke damage in the kitchen", "rating": 1, "date": "2026-01-01"}
CALM = {**VALID, "primary_category": "Positive Experience", "issue_type": "No Issue", "component": "System/Unit",
        "root_cause": "Unknown", "severity": "None", "sentiment": "Positive", "has_property_damage": False}


def token(*roles, key=KEY, alg="RS256", kid="k1", **claims):
    now = int(time.time())
    body = {"iss": ISSUER, "aud": AUDIENCE, "sub": "user-1", "iat": now, "exp": now + 300, "roles": list(roles), **claims}
    return jwt.encode({k: v for k, v in body.items() if v is not None}, key, algorithm=alg, headers={"kid": kid})


@pytest.fixture
def api(pg, monkeypatch):
    for name, value in {"OIDC_ISSUER": ISSUER, "OIDC_AUDIENCE": AUDIENCE, "OIDC_JWKS_URL": f"{ISSUER}/keys"}.items():
        monkeypatch.setenv(name, value)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key())) | {"kid": "k1", "use": "sig", "alg": "RS256"}
    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", lambda self: {"keys": [jwk]})
    client = TestClient(create_app(pg, TokenVerifier()))

    def call(method, path, *roles, sub="user-1", headers=None, **kw):
        auth = {"Authorization": f"Bearer {token(*roles, sub=sub)}"}
        return client.request(method, path, headers={**auth, **(headers or {})}, **kw)

    call.client, call.engine = client, pg
    return call


def submit(api, *reviews, **kw):
    r = api("POST", "/v1/jobs", "submitter", json={"profile": "quillmere_air_fryer", "reviews": list(reviews or [REVIEW])}, **kw)
    assert r.status_code in (200, 202), r.text
    return r.json()["job_id"]


def worker(engine, *replies, **kw):
    fake = FakeBedrock(*(replies or [VALID]))
    w = Worker(Jobs(engine, "worker"), make_classifier=lambda profile: c.ReviewClassifier(profile=profile, client=fake), **kw)
    w.fake = fake
    return w


def run_all(w):
    while w.run_one():
        pass


def sql(engine, statement, **params):
    with engine.begin() as conn:
        result = conn.execute(text(statement), params)
        return result.all() if result.returns_rows else None


# --- sign-on -----------------------------------------------------------------

def bad_tokens():
    now = int(time.time())
    unsigned = jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "sub": "x", "iat": now, "exp": now + 300, "roles": ["auditor"]},
                          None, algorithm="none", headers={"kid": "k1"})
    return {
        "expired": token("auditor", exp=now - 100), "wrong audience": token("auditor", aud="other"),
        "wrong issuer": token("auditor", iss="https://evil.example.com"), "wrong key": token("auditor", key=OTHER_KEY),
        "unknown key id": token("auditor", kid="k2"), "unsigned": unsigned, "no expiry": token("auditor", exp=None),
        "no subject": token("auditor", sub=None), "shared secret": token("auditor", key="x" * 40, alg="HS256"), "garbage": "abc",
    }


@pytest.mark.parametrize("name", list(bad_tokens()))
def test_bad_tokens_are_refused(api, name):
    r = api.client.get("/v1/audit/verify", headers={"Authorization": f"Bearer {bad_tokens()[name]}"})
    assert r.status_code == 401


def test_every_v1_route_needs_a_token(api):
    routes = [(m, r.path) for r in api.client.app.routes if r.path.startswith("/v1") for m in r.methods]
    assert len(routes) == 9
    for method, path in routes:
        url = path.replace("{job_id}", "x").replace("{item_id}", "1")
        assert api.client.request(method, url, json={}).status_code == 401, path


@pytest.mark.parametrize("method, path, allowed", [
    ("POST", "/v1/jobs", {"submitter"}), ("GET", "/v1/jobs/x", {"submitter", "reviewer", "auditor"}),
    ("GET", "/v1/jobs/x/results", {"submitter", "reviewer", "auditor"}), ("GET", "/v1/queue", {"reviewer"}),
    ("GET", "/v1/queue/1", {"reviewer"}), ("POST", "/v1/queue/1/decision", {"reviewer"}),
    ("GET", "/v1/audit/verify", {"auditor"}), ("POST", "/v1/erasures", {"admin"}),
])
def test_roles(api, method, path, allowed):
    body = {} if method == "POST" else None
    for role in ("submitter", "reviewer", "auditor", "admin", "made-up"):
        assert (api(method, path, role, json=body).status_code == 403) == (role not in allowed), role


def test_keys_must_come_over_https(monkeypatch):
    monkeypatch.setenv("OIDC_ISSUER", "http://login.example.com")
    with pytest.raises(SettingsError, match="https"):
        TokenVerifier()


# --- the whole flow ----------------------------------------------------------

def test_submit_classify_review_and_read(api):
    job_id = submit(api, REVIEW, {**REVIEW, "id": "R2"})
    assert api("GET", f"/v1/jobs/{job_id}", "submitter").json()["status"] == "queued"
    run_all(worker(api.engine))

    job = api("GET", f"/v1/jobs/{job_id}", "submitter").json()
    assert (job["status"], job["done"], job["llm_status_counts"], job["waiting_for_review"]) == ("finished", 2, {"ok": 2}, 2)
    assert next(iter(job["versions"].values()))["provider"] == "Amazon Bedrock"

    items = api("GET", "/v1/queue", "reviewer").json()["items"]
    r = api("POST", f"/v1/queue/{items[0]['item_id']}/decision", "reviewer", sub="rev-1",
            json={"changes": {"severity": "Major", "has_property_damage": False}, "reason": "Drip tray, ask jo@example.com"})
    assert r.status_code == 200 and r.json()["reason"] == "Drip tray, ask [EMAIL]"
    again = api("POST", f"/v1/queue/{items[0]['item_id']}/decision", "reviewer", json={})
    assert again.status_code == 409

    first, second = api("GET", f"/v1/jobs/{job_id}/results", "submitter").json()["results"]
    assert (first["severity"], first["has_property_damage"], first["reviewer"]) == ("Major", False, "rev-1")
    assert second["review_status"] == "pending" and first["versions_sha256"] in job["versions"]
    assert len(api("GET", "/v1/queue", "reviewer").json()["items"]) == 1
    assert api("GET", "/v1/audit/verify", "auditor").json()["intact"] is True


@pytest.mark.parametrize("changes", [{"severity": "Huge"}, {"colour": "red"}, {"has_property_damage": "yes"}, {"severity": True}])
def test_bad_decisions_are_refused(api, changes):
    submit(api)
    run_all(worker(api.engine))
    assert api("POST", "/v1/queue/1/decision", "reviewer", json={"changes": changes, "reason": "x"}).status_code == 422


def test_people_only_see_their_own_jobs(api):
    job_id = submit(api, sub="alice")
    for path in (f"/v1/jobs/{job_id}", f"/v1/jobs/{job_id}/results"):
        assert api("GET", path, "submitter", sub="bob").status_code == 404
        assert api("GET", path, "auditor", sub="bob").status_code == 200


def test_resending_the_same_job_is_safe(api):
    key = {"Idempotency-Key": "k"}
    first = submit(api, headers=key)
    assert submit(api, headers=key) == first
    changed = api("POST", "/v1/jobs", "submitter", headers=key, json={"profile": "quillmere_air_fryer", "reviews": [{**REVIEW, "text": "x"}]})
    assert changed.status_code == 409
    assert submit(api, headers=key, sub="someone-else") != first
    with ThreadPoolExecutor(6) as pool:
        assert len(set(pool.map(lambda _: submit(api, headers={"Idempotency-Key": "race"}), range(6)))) == 1


def test_personal_data_is_never_stored_or_sent(api):
    w = worker(api.engine)
    submit(api, {**REVIEW, "title": "From jo@example.com", "text": "It sparked, call 512-555-0143"})
    run_all(w)
    stored = "".join(str(sql(api.engine, f"SELECT * FROM {t}")) for t in ("jobs", "tasks", "queue", "audit", "versions"))
    for secret in ("jo@example.com", "555-0143"):
        assert secret not in stored and secret not in json.dumps(w.fake.requests)


@pytest.mark.parametrize("body", [
    {"profile": "nope", "reviews": [REVIEW]}, {"profile": "quillmere_air_fryer", "reviews": []},
    {"profile": "quillmere_air_fryer", "reviews": [REVIEW, REVIEW]}, {"profile": "quillmere_air_fryer", "reviews": [{**REVIEW, "rating": 9}]},
    {"profile": "quillmere_air_fryer", "reviews": [{**REVIEW, "extra": "secret-value"}]},
])
def test_bad_jobs_are_refused_without_repeating_the_input(api, body):
    r = api("POST", "/v1/jobs", "submitter", json=body)
    assert r.status_code == 422 and "secret-value" not in r.text and REVIEW["text"] not in r.text


def test_oversized_requests_are_refused(api):
    big = b"x" * (MAX_BODY_BYTES + 1)
    assert api("POST", "/v1/jobs", "submitter", content=big).status_code == 413
    assert api("POST", "/v1/jobs", "submitter", content=iter([big[:4_000_000], big[4_000_000:]])).status_code == 413


# --- when things go wrong ----------------------------------------------------

def test_outage_retries_instead_of_flooding_reviewers(api):
    job_id = submit(api)
    w = worker(api.engine, aws_error("ThrottlingException"), VALID)
    assert w.run_one() is True and w.run_one() is False  # waiting, not due yet
    job = api("GET", f"/v1/jobs/{job_id}", "submitter").json()
    assert job["done"] == 0 and job["waiting_for_review"] == 0 and "ThrottlingException" in job["retry_errors"][0]
    sql(api.engine, "UPDATE tasks SET run_after = now()")
    run_all(w)
    assert api("GET", f"/v1/jobs/{job_id}", "submitter").json()["llm_status_counts"] == {"ok": 1}


def test_last_attempt_falls_back_to_rules_and_a_person(api):
    job_id = submit(api, {**REVIEW, "rating": 5})
    run_all(worker(api.engine, aws_error("ThrottlingException"), max_attempts=1))
    result = api("GET", f"/v1/jobs/{job_id}/results", "submitter").json()["results"][0]
    assert result["status"] == "fallback" and "classification failed" in result["review_reasons"]


def test_a_crashed_worker_loses_nothing_and_a_late_one_changes_nothing(api):
    job_id = submit(api)
    jobs = Jobs(api.engine, "w")
    stuck = jobs.claim(900)
    assert jobs.claim(900) is None
    sql(api.engine, "UPDATE tasks SET run_after = now()")  # its lease ran out
    run_all(worker(api.engine))
    late = c.failed_result(stuck["review"], RuntimeError("late"))
    c.route(late, job_id)
    assert jobs.complete(stuck, late.to_dict(), {}, "x", {}) is False
    assert api("GET", f"/v1/jobs/{job_id}/results", "submitter").json()["results"][0]["status"] == "ok"
    assert len(jobs.store.items()) == 1


def test_a_short_database_outage_does_not_waste_the_answer(api, monkeypatch):
    submit(api)
    w = worker(api.engine)
    complete, failures = w.jobs.complete, [OperationalError("x", {}, Exception("down"))] * 2
    monkeypatch.setattr("service.worker.SAVE_RETRY_SECONDS", (0, 0))

    def flaky(*args):
        if failures:
            raise failures.pop()
        return complete(*args)

    monkeypatch.setattr(w.jobs, "complete", flaky)
    run_all(w)
    assert len(w.fake.requests) == 1 and len(w.jobs.store.items()) == 1


def test_a_missing_profile_does_not_stop_the_worker(api):
    job_id = submit(api)
    sql(api.engine, "UPDATE jobs SET profile = 'removed'")
    w = worker(api.engine)
    assert w.run_one() is True and w.run_one() is False
    assert "removed" in api("GET", f"/v1/jobs/{job_id}", "submitter").json()["retry_errors"][0]


def test_a_review_that_keeps_killing_workers_is_given_up(api):
    job_id = submit(api)
    sql(api.engine, "UPDATE tasks SET attempts = 12")
    run_all(worker(api.engine))
    result = api("GET", f"/v1/jobs/{job_id}/results", "submitter").json()["results"][0]
    assert result["status"] == "failed" and result["review_status"] == "pending"


def test_parallel_workers_do_each_review_once_and_finish_once(api):
    job_id = submit(api, *[{**REVIEW, "id": f"R{i}"} for i in range(40)])
    workers = [worker(api.engine) for _ in range(6)]
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(run_all, workers))
    assert sum(len(w.fake.requests) for w in workers) == 40
    store = Jobs(api.engine, "x").store
    assert len(store.events("run_finished", job_id)) == 1 and len(store.events("versions_used", job_id)) == 1
    assert store.verify()[0] == 3 and len(store.items()) == 40


def test_backoff_grows_and_stops_growing():
    assert [backoff(n) for n in (1, 2, 3, 12)] == [30, 60, 120, 1800]


# --- erasing -----------------------------------------------------------------

def test_erasure_reaches_every_copy(api):
    zebra = {**REVIEW, "text": "It burned my zebra rug"}
    done, waiting = submit(api, zebra), None
    run_all(worker(api.engine))
    api("POST", "/v1/queue/1/decision", "reviewer", json={})
    waiting = submit(api, zebra)
    in_flight = Jobs(api.engine, "w").claim(900)
    assert api("POST", "/v1/erasures", "admin", json={"review_id": "R1"}).json() == {"copies_erased": 2}
    result = c.failed_result(in_flight["review"], RuntimeError("x"))
    c.route(result, waiting)
    assert Jobs(api.engine, "w").complete(in_flight, result.to_dict(), {}, "x", {}) is False
    assert "zebra" not in "".join(str(sql(api.engine, f"SELECT * FROM {t}")) for t in ("jobs", "tasks", "queue", "audit"))
    for job_id in (done, waiting):
        assert api("GET", f"/v1/jobs/{job_id}", "submitter").json()["status"] == "finished"
        assert api("GET", f"/v1/jobs/{job_id}/results", "submitter").json()["results"][0]["status"] == "erased"
    assert len(Jobs(api.engine, "x").store.decisions(done)) == 1


def test_retention_waits_for_people(api):
    submit(api)
    run_all(worker(api.engine))
    sql(api.engine, "UPDATE jobs SET finished_at = now() - interval '40 days'")
    jobs = Jobs(api.engine, "w")
    assert jobs.apply_retention(30) == 0
    jobs.store.decide(1, {})
    assert jobs.apply_retention(30) == 1 and jobs.apply_retention(30) == 0
    assert sql(api.engine, "SELECT count(*) FROM tasks WHERE review IS NOT NULL OR result IS NOT NULL")[0][0] == 0


# --- database rights and metrics ---------------------------------------------

def test_the_service_account_works_but_cannot_rewrite_history(api):
    setup(api.engine, "review_app_test", "pw'\"1")
    setup(api.engine, "review_app_test", "pw'\"1")  # safe to repeat
    url = make_engine(TEST_DATABASE_URL).url.set(username="review_app_test", password="pw'\"1")
    app_engine = make_engine(url.render_as_string(hide_password=False))
    try:
        submit(api)
        run_all(worker(app_engine))
        jobs = Jobs(app_engine, "w")
        jobs.store.decide(1, {})
        jobs.erase_review("R1")
        for statement in ("UPDATE audit SET actor = 'eve'", "DELETE FROM audit", "TRUNCATE audit",
                          "ALTER TABLE audit DISABLE TRIGGER ALL", "DROP TABLE audit"):
            with pytest.raises(DBAPIError, match="permission denied|must be owner"):
                sql(app_engine, statement)
        assert jobs.store.verify()[0] >= 4
    finally:
        app_engine.dispose()


def test_metrics(api):
    submit(api, REVIEW, {**REVIEW, "id": "R2"})
    run_all(worker(api.engine))
    api("POST", "/v1/queue/1/decision", "reviewer", json={})
    registry = CollectorRegistry()
    registry.register(DatabaseCollector(api.engine))
    out = generate_latest(registry).decode()
    for line in ("human_review_pending 1.0", 'review_results{llm_status="ok"} 2.0', "bedrock_tokens_input 20.0",
                 'human_decisions{decision="confirmed",sampled="false"} 1.0', "review_task_oldest_seconds 0.0"):
        assert line in out


# --- the review page ---------------------------------------------------------

def test_review_page_is_off_unless_configured(api):
    assert api.client.get("/review/").status_code == 404


def test_review_page(api, monkeypatch):
    monkeypatch.setenv("OIDC_CLIENT_ID", "page")
    monkeypatch.setenv("OIDC_AUTHORIZE_URL", "https://login.example.com/authorize")
    monkeypatch.setenv("OIDC_TOKEN_URL", "https://token.example.com/token")
    client = TestClient(create_app(api.engine, TokenVerifier()))
    page = client.get("/")
    assert page.url.path == "/review/" and page.status_code == 200
    policy = page.headers["content-security-policy"]
    assert "connect-src 'self' https://token.example.com;" in policy and "unsafe" not in policy
    assert "<script>" not in page.text and "style=" not in page.text  # the policy would block these
    assert client.get("/review/app.js").headers["content-type"].startswith("text/javascript")
    assert client.get("/review/style.css").headers["content-type"].startswith("text/css")
    assert client.get("/review/config").json()["client_id"] == "page"
    monkeypatch.setenv("OIDC_TOKEN_URL", "http://token.example.com/token")
    with pytest.raises(SettingsError, match="https"):
        create_app(api.engine, TokenVerifier())


def test_me_and_the_queue_total(api):
    assert api("GET", "/v1/me", "reviewer", "made-up").json() == {"user": "user-1", "roles": ["reviewer"]}
    submit(api, *[{**REVIEW, "id": f"R{i}"} for i in range(3)])
    run_all(worker(api.engine))
    page = api("GET", "/v1/queue?limit=1", "reviewer").json()
    assert page["pending"] == 3 and len(page["items"]) == 1


def test_health(api):
    assert api.client.get("/healthz").status_code == 200 and api.client.get("/readyz").status_code == 200
    sql(api.engine, "DROP TABLE versions, tasks, jobs")
    r = api.client.get("/readyz")
    assert r.status_code == 503 and "jobs" not in r.text
