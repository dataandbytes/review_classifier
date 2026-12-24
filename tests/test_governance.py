import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text as sql_text
from sqlalchemy.exc import DBAPIError

import classifier as c
import review_queue
from governance import AlreadyDecided, GovernanceError, Store
from privacy import redact
from tests.test_classifier import REVIEW, VALID, bedrock  # noqa: F401  (fixture)

CALM = {**VALID, "primary_category": "Positive Experience", "issue_type": "No Issue", "component": "System/Unit",
        "root_cause": "Unknown", "severity": "None", "sentiment": "Positive", "has_property_damage": False}


# --- redaction ---------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("mail jo.b+x@mail.example.co.uk now", "mail [EMAIL] now"),
    ("call 512-555-0143 or (512) 555-0143", "call [PHONE] or [PHONE]"),
    ("call +1 512 555 0143 or +44 20 7946 0958", "call [PHONE] or [PHONE]"),
    ("order 114-1234567-7654321", "order [ORDER_ID]"),
    ("card 4111 1111 1111 1111.", "card [CARD]."),
    ("ssn 123-45-6789", "ssn [SSN]"),
    ("I live at 42 Maple Grove Road, come see", "I live at [ADDRESS], come see"),
    ("find me @sam_cooks", "find me [HANDLE]"),
    ("account 9876543210", "account [NUMBER]"),
])
def test_redacts(text, expected):
    assert redact(text)[0] == expected


@pytest.mark.parametrize("text", [
    "Cost $6,000 and $1200000000", "Since 2025-12-02, 15 minutes at 400 degrees", "Model AQ-5300+ 6 litres",
    "Replaced 3 times in 24 months", "Used 120-240 volts", "10 out of 10 would buy",
])
def test_leaves_ordinary_text_alone(text):
    assert redact(text) == (text, {})


# --- audit log ---------------------------------------------------------------

def test_chain_verifies_and_refuses_edits(store):
    for i in range(3):
        store.record("x", {"i": i})
    assert store.verify()[0] == 3
    for sql in ("UPDATE audit SET actor = 'eve'", "DELETE FROM audit"):
        with pytest.raises(DBAPIError, match="append-only"), store.engine.begin() as conn:
            conn.execute(sql_text(sql))


@pytest.mark.parametrize("sql", [
    "UPDATE audit SET details = '9' WHERE seq = 2", "UPDATE audit SET actor = 'eve' WHERE seq = 2",
    "UPDATE audit SET run_id = 'r' WHERE seq = 2", "DELETE FROM audit WHERE seq = 2", "DELETE FROM audit WHERE seq = 1",
])
def test_tampering_is_detected(store, sql):
    for i in range(3):
        store.record("x", {"i": i})
    drop = (["DROP TRIGGER audit_guard ON audit"] if store.engine.dialect.name == "postgresql"
            else ["DROP TRIGGER audit_no_update", "DROP TRIGGER audit_no_delete"])
    with store.engine.begin() as conn:
        for statement in [*drop, sql]:
            conn.execute(sql_text(statement))
    with pytest.raises(GovernanceError, match="altered"):
        store.verify()


def test_parallel_writers_do_not_break_the_chain(store):
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda n: [store.record("x", {"n": n, "i": i}) for i in range(10)], range(6)))
    assert store.verify()[0] == 60


def test_two_reviewers_cannot_both_be_first(store):
    row = {**result(status="ok").to_dict(), **{k: v for k, v in VALID.items() if k != "confidence"},
           "review_status": "pending", "review_reasons": ["random sample"]}
    store.finish_run("r", [row], {"severity": ["Critical", "Minor"]}, {})

    def decide(name):
        try:
            return store.decide(1, {}, actor=name)["decision"]
        except AlreadyDecided:
            return "refused"

    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(decide, "abcd")) == ["confirmed", "refused", "refused", "refused"]


# --- routing -----------------------------------------------------------------

def result(**kw):
    base = dict(review_id="1", title="", text="", rating=5.0, date="", status="ok", severity="None", has_property_damage=False)
    return c.ClassificationResult(**{**base, **kw})


@pytest.mark.parametrize("change, reason", [
    ({"status": "fallback"}, "classification failed"), ({"status": "failed", "severity": None}, "classification failed"),
    ({"severity": "Critical"}, "Critical severity"), ({"has_property_damage": True}, "property damage"),
    ({"rating": 1.0}, "1-star rating"),
])
def test_risky_results_always_go_to_a_person(change, reason):
    assert reason in c.review_reasons(result(**change), "run")


def test_about_ten_percent_of_the_rest_is_sampled():
    sampled = sum(bool(c.review_reasons(result(review_id=str(i)), "run")) for i in range(5000))
    assert 400 < sampled < 600


# --- whole flow --------------------------------------------------------------

@pytest.fixture
def flow(tmp_path, monkeypatch, bedrock):  # noqa: F811
    db, source, out = tmp_path / "g.db", tmp_path / "in.json", tmp_path / "out.json"
    monkeypatch.setattr("governance.getpass.getuser", lambda: "ann")

    def classify(reviews, *replies):
        fake = bedrock(*replies)
        source.write_text(json.dumps(reviews), encoding="utf-8")
        monkeypatch.setattr("sys.argv", ["c", "-i", str(source), "-o", str(out), "--db", str(db), "--no-progress"])
        return c.main(), fake

    def queue(*args):
        monkeypatch.setattr("sys.argv", ["q", "--db", str(db), *map(str, args)])
        return review_queue.main()

    classify.queue, classify.db, classify.out, classify.dir = queue, db, out, tmp_path
    return classify


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_versions_are_stamped(flow):
    flow([REVIEW], VALID)
    meta = read(flow.out)["metadata"]
    for key in ("run_id", "input_sha256", "prompt_sha256", "profile_sha256", "code_sha256", "review_policy", "started_at"):
        assert meta[key], key
    assert "git_commit" in meta and meta["provider"] == "Amazon Bedrock"


def test_prompt_and_profile_hashes_change_with_content(monkeypatch, bedrock):  # noqa: F811
    bedrock(VALID)
    before = c.ReviewClassifier().versions()
    other = c.ReviewClassifier(profile=c.load_profile("quillmere_air_fryer")).versions()
    monkeypatch.setattr(c, "SYSTEM_PROMPT", "changed")
    after = c.ReviewClassifier().versions()
    assert before["prompt_sha256"] != after["prompt_sha256"] and before["profile_sha256"] == after["profile_sha256"]
    assert before["profile_sha256"] != other["profile_sha256"]


def test_personal_data_never_reaches_the_model_the_files_or_the_log(flow):
    secret = "jo@example.com"
    _, fake = flow([{**REVIEW, "title": f"From {secret}", "text": f"It leaked, write to {secret}"}], VALID)
    assert flow.queue("decide", 1, "--set", "severity=Major", "--reason", f"asked {secret}") == 0
    assert "[EMAIL]" in fake.requests[0]["messages"][0]["content"][0]["text"] and secret not in json.dumps(fake.requests)
    assert secret not in flow.out.read_text(encoding="utf-8")
    assert secret.encode() not in flow.db.read_bytes()


def test_override_reaches_the_export_and_keeps_history(flow, capsys):
    flow([REVIEW, {**REVIEW, "id": "2"}], VALID)
    final = flow.dir / "final.json"
    assert flow.queue("export", flow.out, "-o", final) == 2
    assert read(final)["results"][0]["review_status"] == "pending"

    assert flow.queue("decide", 1, "--set", "severity=Major", "has_property_damage=no", "--reason", "Drip tray only") == 0
    assert flow.queue("decide", 2, "--confirm") == 0
    assert flow.queue("export", flow.out, "-o", final) == 0
    first, second = read(final)["results"]
    assert (first["severity"], first["has_property_damage"], first["review_status"]) == ("Major", False, "overridden")
    assert (second["severity"], second["review_status"], second["reviewer"]) == ("Critical", "confirmed", "ann")

    assert flow.queue("decide", 1, "--confirm") == 1
    assert flow.queue("decide", 1, "--confirm", "--revise") == 0
    store = Store(str(flow.db))
    assert len(store.events("review_decided")) == 3 and store.item(1)["decision"]["decision"] == "confirmed"
    store.close()
    assert flow.queue("verify") == 0 and flow.queue("stats") == 0


@pytest.mark.parametrize("args", [
    ["--set", "severity=Major"], ["--set", "severity=Huge", "--reason", "x"], ["--set", "colour=red", "--reason", "x"],
    ["--set", "severity", "--reason", "x"],
])
def test_bad_decisions_are_refused(flow, args):
    flow([REVIEW], VALID)
    assert flow.queue("decide", 1, *args) == 1


def test_failed_classification_cannot_simply_be_confirmed(flow):
    flow([{"id": "1", "text": "Hi", "rating": 5}], VALID)
    store = Store(str(flow.db))
    empty = {**result(status="failed", severity=None).to_dict(), "review_status": "pending", "review_reasons": ["classification failed"]}
    store.finish_run("r2", [empty], c.ReviewClassifier().labels(), {})
    item = store.items()[-1]["item_id"]
    with pytest.raises(GovernanceError, match="set every field"):
        store.decide(item, {})
    store.close()


def test_export_refuses_a_changed_results_file(flow, capsys):
    flow([REVIEW], VALID)
    flow.out.write_text(flow.out.read_text(encoding="utf-8").replace("Critical", "Minor"), encoding="utf-8")
    assert flow.queue("export", flow.out, "-o", flow.dir / "x.json") == 1
    assert "changed after the run" in capsys.readouterr().err


def test_kept_hash_reveals_removed_entries(flow, capsys):
    flow([REVIEW], VALID)
    assert flow.queue("verify", "--expect", "0" * 64) == 1


def test_purge_removes_text_but_keeps_the_decision(flow):
    flow([{**REVIEW, "text": "It leaked onto a zebra rug"}], VALID)
    flow.queue("decide", 1, "--confirm")
    assert b"zebra" in flow.db.read_bytes()
    assert flow.queue("purge", "--review-id", "1") == 0
    assert b"zebra" not in flow.db.read_bytes()
    final = flow.dir / "final.json"
    assert flow.queue("export", flow.out, "-o", final) == 0
    assert read(final)["results"][0]["review_status"] == "confirmed"


def test_nothing_runs_without_an_audit_log(flow, monkeypatch, tmp_path, bedrock):  # noqa: F811
    fake = bedrock(VALID)
    source = tmp_path / "in.json"
    source.write_text(json.dumps([REVIEW]), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["c", "-i", str(source), "-o", str(flow.out), "--db", str(tmp_path / "missing" / "g.db")])
    assert c.main() == 1 and fake.requests == [] and not flow.out.exists()
