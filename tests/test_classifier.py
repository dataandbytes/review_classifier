import json

import pytest
import requests

import classifier as c
from profiles import load_profile

REVIEW = {"id": "1", "title": "Bad", "text": "It leaked and flooded the kitchen", "rating": 1.0, "date": ""}
VALID = {
    "primary_category": "Product Defect", "issue_type": "Leak", "component": "Valve",
    "root_cause": "Material Failure", "severity": "Critical", "sentiment": "Negative",
    "has_property_damage": True, "confidence": 0.8, "reasoning": "It leaked.",
}


class FakeOllama:
    """Stands in for requests: replies in order, repeating the last one."""

    def __init__(self, *replies, models=("phi4:latest",)):
        self.replies, self.models, self.payloads = list(replies), models, []

    def get(self, url, **_):
        return FakeResponse({"models": [{"name": m} for m in self.models]})

    def post(self, url, json, **_):
        self.payloads.append(json)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return FakeResponse({"response": reply})


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


@pytest.fixture
def ollama(monkeypatch):
    def install(*replies, **kw):
        fake = FakeOllama(*[json.dumps(r) if isinstance(r, dict) else r for r in replies], **kw)
        monkeypatch.setattr(c.requests, "get", fake.get)
        monkeypatch.setattr(c.requests, "post", fake.post)
        return fake
    return install


def classify(review=REVIEW, **kw):
    return c.ReviewClassifier("phi4:latest", **kw).classify(review)


def test_valid_output(ollama):
    fake = ollama(VALID)
    result = classify()
    assert (result.status, result.issue_type, result.llm_confidence) == ("ok", "Leak", 0.8)
    assert result.error is None and result.rules_agree is True and result.overrides == []
    schema = fake.payloads[0]["format"]
    assert set(schema["required"]) == set(VALID) and "Leak" in schema["properties"]["issue_type"]["enum"]


@pytest.mark.parametrize("change", [
    {"component": "O-Ring/Seal, Valve"}, {"issue_type": "Explosion"}, {"has_property_damage": "false"},
    {"confidence": "high"}, {"confidence": 7}, {"extra": 1}, {"severity": None},
])
def test_schema_violations_are_rejected_not_repaired(ollama, change):
    fake = ollama({**VALID, **change})
    result = classify(use_hybrid=False)
    assert result.status == "failed" and "Invalid LLM output" in result.error
    assert result.issue_type is None and result.raw_response is not None
    assert len(fake.payloads) == 2


@pytest.mark.parametrize("raw", ["", "Sorry, I can't.", '{"issue_type": "Le', "```json\n{}\n```"])
def test_unparseable_output_fails(ollama, raw):
    ollama(raw)
    assert classify(use_hybrid=False).status == "failed"


def test_retry_recovers(ollama):
    ollama("nonsense", VALID)
    assert classify().status == "ok"


@pytest.mark.parametrize("error", [requests.ConnectionError("down"), requests.Timeout()])
def test_llm_outage_is_visible(ollama, error):
    ollama(error)
    hybrid, llm_only = classify(), classify(use_hybrid=False)
    assert hybrid.status == "fallback" and hybrid.error and hybrid.issue_type == "Leak"
    assert hybrid.llm_confidence is None and hybrid.rules_agree is None
    assert llm_only.status == "failed" and llm_only.error and llm_only.issue_type is None


def test_overrides_are_recorded(ollama):
    ollama({**VALID, "severity": "Minor", "has_property_damage": False})
    result = classify()
    assert result.severity == "Critical" and result.has_property_damage is True
    assert {(o["field"], o["llm"]) for o in result.overrides} == {("severity", "Minor"), ("has_property_damage", False)}


def test_weak_rules_do_not_alter_a_no_issue_result(ollama):
    ollama({**VALID, "primary_category": "Positive Experience", "issue_type": "No Issue", "component": "System/Unit",
            "root_cause": "Unknown", "severity": "None", "sentiment": "Positive", "has_property_damage": False})
    result = classify({**REVIEW, "text": "A little slow to unbox, but we love it", "rating": 5.0})
    assert result.overrides == [] and result.severity == "None"


def test_no_hybrid_leaves_llm_answer_alone(ollama):
    ollama({**VALID, "severity": "Minor", "has_property_damage": False})
    result = classify(use_hybrid=False)
    assert result.severity == "Minor" and result.overrides == []


def test_prompt_follows_profile_and_survives_braces(ollama):
    fake = ollama("x")
    classify({**REVIEW, "text": "Weird {text} here"}, profile=load_profile("quillmere_air_fryer"))
    prompt = fake.payloads[0]["prompt"]
    assert "Weird {text} here" in prompt and "Overheating/Fire" in prompt and "O-Ring" not in prompt


def test_one_crash_does_not_lose_the_batch(ollama):
    ollama(VALID)
    results = c.ReviewClassifier("phi4:latest").classify_batch([{"id": "broken"}, REVIEW], progress=False)
    assert [r.status for r in results] == ["failed", "ok"]


def run_main(monkeypatch, tmp_path, *extra):
    source, target = tmp_path / "in.json", tmp_path / "out.json"
    source.write_text(json.dumps([REVIEW]), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["classifier.py", "-i", str(source), "-o", str(target), "--no-progress",
                                     "--db", str(tmp_path / "g.db"), *extra])
    code = c.main()
    return code, json.loads(target.read_text(encoding="utf-8")) if target.exists() else None


def test_cli_success_records_the_model_used(ollama, monkeypatch, tmp_path):
    ollama(VALID, models=["mistral:latest"])
    code, output = run_main(monkeypatch, tmp_path, "--model", "mistral", "--summary")
    assert code == 0 and output["metadata"]["model"] == "mistral"
    assert output["metadata"]["status_counts"] == {"ok": 1, "fallback": 0, "failed": 0}


def test_cli_exit_code_2_when_any_review_is_not_ok(ollama, monkeypatch, tmp_path, capsys):
    ollama(requests.ConnectionError("down"))
    code, output = run_main(monkeypatch, tmp_path, "--model", "phi4:latest", "--summary")
    assert code == 2 and output["results"][0]["status"] == "fallback"
    assert "1 fallback" in capsys.readouterr().out


def test_cli_stops_when_exact_model_is_missing(ollama, monkeypatch, tmp_path):
    ollama(VALID, models=["phi4-mini:latest"])
    code, output = run_main(monkeypatch, tmp_path, "--model", "phi4")
    assert code == 1 and output is None
