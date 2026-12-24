import json

import pytest
from botocore.exceptions import ClientError, NoRegionError, ReadTimeoutError

import classifier as c
from profiles import load_profile

REVIEW = {"id": "1", "title": "Bad", "text": "It caught fire and left smoke damage in the kitchen", "rating": 1.0, "date": ""}
VALID = {
    "primary_category": "Product Defect", "issue_type": "Overheating/Fire", "component": "Heating Element",
    "root_cause": "Material Failure", "severity": "Critical", "sentiment": "Negative",
    "has_property_damage": True, "confidence": 0.8, "reasoning": "It caught fire.",
}


def aws_error(code):
    return ClientError({"Error": {"Code": code, "Message": "no"}}, "Converse")


class FakeBedrock:
    """Stands in for the Bedrock client: replies in order, repeating the last one.

    A dict is sent back as the tool input, a string as plain text, and an exception is raised.
    """

    class meta:
        region_name = "us-east-1"
        endpoint_url = "https://bedrock-runtime.us-east-1.amazonaws.com"

    def __init__(self, *replies, ping=None):
        self.replies, self.ping, self.requests = list(replies), ping, []

    def converse(self, **request):
        if "toolConfig" not in request:
            if self.ping:
                raise self.ping
            return {"output": {"message": {"content": []}}, "stopReason": "max_tokens"}
        self.requests.append(request)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        block = {"text": reply} if isinstance(reply, str) else {"toolUse": {"toolUseId": "t", "name": c.TOOL_NAME, "input": reply}}
        return {"output": {"message": {"role": "assistant", "content": [block]}}, "stopReason": "tool_use",
                "usage": {"inputTokens": 10, "outputTokens": 5}, "ResponseMetadata": {"RequestId": "req-1"}}


@pytest.fixture
def bedrock(monkeypatch):
    def install(*replies, **kw):
        fake = FakeBedrock(*replies, **kw)
        monkeypatch.setattr(c.boto3, "client", lambda *a, **k: fake)
        return fake
    return install


def classify(review=REVIEW, **kw):
    return c.ReviewClassifier(**kw).classify(review)


def test_valid_output(bedrock):
    fake = bedrock(VALID)
    result = classify()
    assert (result.status, result.issue_type, result.llm_confidence) == ("ok", "Overheating/Fire", 0.8)
    assert result.error is None and result.rules_agree is True and result.overrides == []
    assert result.request_id == "req-1"
    config = fake.requests[0]["toolConfig"]
    assert config["toolChoice"] == {"tool": {"name": c.TOOL_NAME}}
    schema = config["tools"][0]["toolSpec"]["inputSchema"]["json"]
    assert set(schema["required"]) == set(VALID) and "Overheating/Fire" in schema["properties"]["issue_type"]["enum"]


def test_request_matches_the_real_bedrock_api():
    """botocore checks the request against the published API shape without calling AWS."""
    import boto3
    from botocore.stub import Stubber
    client = boto3.client("bedrock-runtime", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
    with Stubber(client) as stub:
        stub.add_response("converse", {
            "output": {"message": {"role": "assistant", "content": [
                {"toolUse": {"toolUseId": "t", "name": c.TOOL_NAME, "input": VALID}}]}},
            "stopReason": "tool_use", "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
            "metrics": {"latencyMs": 1}})
        assert classify(client=client).status == "ok"


@pytest.mark.parametrize("change", [
    {"component": "Fan/Motor, Heating Element"}, {"issue_type": "Explosion"}, {"has_property_damage": "false"},
    {"confidence": "high"}, {"confidence": 7}, {"extra": 1}, {"severity": None},
])
def test_schema_violations_are_rejected_not_repaired(bedrock, change):
    fake = bedrock({**VALID, **change})
    result = classify(use_hybrid=False)
    assert result.status == "failed" and "Invalid LLM output" in result.error
    assert result.issue_type is None and result.raw_response is not None
    assert len(fake.requests) == 2


@pytest.mark.parametrize("raw", ["", "Sorry, I can't.", {}, {"issue_type": "Overheating/Fire"}])
def test_missing_or_incomplete_tool_call_fails(bedrock, raw):
    bedrock(raw)
    assert classify(use_hybrid=False).status == "failed"


def test_retry_recovers(bedrock):
    bedrock("nonsense", VALID)
    assert classify().status == "ok"


@pytest.mark.parametrize("error", [aws_error("ThrottlingException"), aws_error("AccessDeniedException"),
                                   ReadTimeoutError(endpoint_url="x")])
def test_llm_outage_is_visible(bedrock, error):
    bedrock(error)
    hybrid, llm_only = classify(), classify(use_hybrid=False)
    assert hybrid.status == "fallback" and hybrid.error and hybrid.issue_type == "Overheating/Fire"
    assert hybrid.llm_confidence is None and hybrid.rules_agree is None
    assert llm_only.status == "failed" and llm_only.error and llm_only.issue_type is None


def test_overrides_are_recorded(bedrock):
    bedrock({**VALID, "severity": "Minor", "has_property_damage": False})
    result = classify()
    assert result.severity == "Critical" and result.has_property_damage is True
    assert {(o["field"], o["llm"]) for o in result.overrides} == {("severity", "Minor"), ("has_property_damage", False)}


def test_weak_rules_do_not_alter_a_no_issue_result(bedrock):
    bedrock({**VALID, "primary_category": "Positive Experience", "issue_type": "No Issue", "component": "System/Unit",
            "root_cause": "Unknown", "severity": "None", "sentiment": "Positive", "has_property_damage": False})
    result = classify({**REVIEW, "text": "A little loud at first, but we love it", "rating": 5.0})
    assert result.overrides == [] and result.severity == "None"


def test_no_hybrid_leaves_llm_answer_alone(bedrock):
    bedrock({**VALID, "severity": "Minor", "has_property_damage": False})
    result = classify(use_hybrid=False)
    assert result.severity == "Minor" and result.overrides == []


def test_prompt_follows_profile_and_survives_braces(bedrock):
    fake = bedrock(VALID)
    classify({**REVIEW, "text": "Weird {text} here"}, profile=load_profile("tests/kettle.toml"))
    prompt = fake.requests[0]["messages"][0]["content"][0]["text"]
    assert "Weird {text} here" in prompt and "electric kettle" in prompt and "Spout" in prompt and "Overheating/Fire" not in prompt


def test_one_crash_does_not_lose_the_batch(bedrock):
    bedrock(VALID)
    results = c.ReviewClassifier().classify_batch([{"id": "broken"}, REVIEW], progress=False)
    assert [r.status for r in results] == ["failed", "ok"]


def run_main(monkeypatch, tmp_path, *extra):
    source, target = tmp_path / "in.json", tmp_path / "out.json"
    source.write_text(json.dumps([REVIEW]), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["classifier.py", "-i", str(source), "-o", str(target), "--no-progress",
                                     "--db", str(tmp_path / "g.db"), *extra])
    code = c.main()
    return code, json.loads(target.read_text(encoding="utf-8")) if target.exists() else None


def test_cli_success_records_the_model_used(bedrock, monkeypatch, tmp_path):
    bedrock(VALID)
    code, output = run_main(monkeypatch, tmp_path, "--model", "us.amazon.nova-pro-v1:0", "--summary")
    meta = output["metadata"]
    assert code == 0 and (meta["model"], meta["region"]) == ("us.amazon.nova-pro-v1:0", "us-east-1")
    assert meta["status_counts"] == {"ok": 1, "fallback": 0, "failed": 0} and meta["tokens"] == {"input": 10, "output": 5}


def test_cli_exit_code_2_when_any_review_is_not_ok(bedrock, monkeypatch, tmp_path, capsys):
    bedrock(aws_error("ThrottlingException"))
    code, output = run_main(monkeypatch, tmp_path, "--summary")
    assert code == 2 and output["results"][0]["status"] == "fallback"
    assert "1 fallback" in capsys.readouterr().out


def test_cli_stops_before_any_review_without_access(bedrock, monkeypatch, tmp_path, capsys):
    fake = bedrock(VALID, ping=aws_error("AccessDeniedException"))
    code, output = run_main(monkeypatch, tmp_path)
    assert code == 1 and output is None and fake.requests == []
    assert "AccessDeniedException" in capsys.readouterr().out


def test_cli_explains_a_missing_region(monkeypatch, tmp_path, capsys):
    def no_region(*a, **k):
        raise NoRegionError()
    monkeypatch.setattr(c.boto3, "client", no_region)
    assert run_main(monkeypatch, tmp_path)[0] == 1
    assert "region" in capsys.readouterr().out


def test_aws_region_is_honoured(monkeypatch):
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    assert c.ReviewClassifier().client.meta.region_name == "eu-west-1"


def test_an_empty_region_is_an_error(monkeypatch, tmp_path):
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    monkeypatch.setenv("AWS_REGION", "")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "none"))
    monkeypatch.setattr(c.boto3, "DEFAULT_SESSION", None)  # it remembers the config file it first read
    with pytest.raises(c.LLMError, match="region"):
        c.ReviewClassifier().client
