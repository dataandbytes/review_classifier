#!/usr/bin/env python3
"""
Product review classifier: an Amazon Nova model on Amazon Bedrock, cross-checked by rules.

Every result carries a status:
  ok        the LLM returned valid output
  fallback  the LLM failed, so the values come from the rules only
  failed    no classification; the classification fields are empty
"""

import argparse
import json
import os
import subprocess
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from time import perf_counter
from typing import Callable, Literal, Optional

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, create_model
from sqlalchemy.exc import SQLAlchemyError
from tqdm import tqdm

from analyzer_enhanced import EnhancedAnalysisResult, EnhancedAnalyzer
from config import (
    BEDROCK_MODEL_ID, CLASSIFICATION_PROMPT, DEFAULT_PROFILE, MAX_OUTPUT_TOKENS, NO_ISSUE,
    PRIMARY_CATEGORIES, RATING_SENTIMENT_MAP, REQUEST_TIMEOUT, REVIEW_POLICY, ROOT_CAUSES, SENTIMENTS,
    SEVERITY_LEVELS, SYSTEM_PROMPT, THROTTLE_ATTEMPTS, WHOLE_UNIT,
)
from governance import DEFAULT_DB, Store, canonical, now, sha256
from profiles import Profile, available_profiles, load_profile
from reviews import load_reviews, use_utf8_output

OK, FALLBACK, FAILED = "ok", "fallback", "failed"
TOOL_NAME = "record_classification"
MAX_ATTEMPTS = 2  # one retry when the output breaks the schema
SEVERITY_RANK = {"None": 1, "Minor": 2, "Major": 3, "Critical": 4}


class LLMError(Exception):
    """The LLM gave no usable answer."""

    def __init__(self, message: str, raw_response: str | None = None, retryable: bool = False):
        super().__init__(message)
        self.raw_response = raw_response
        self.retryable = retryable  # trouble with the service or our access to it, not with this review


class InvalidOutput(LLMError):
    """The LLM answered, but the answer broke the schema."""


def build_schema(profile: Profile) -> type[BaseModel]:
    """Strict output model. Unknown labels, extra fields and wrong types are rejected."""
    def one_of(values):
        return (Literal[tuple(values)], ...)

    return create_model(
        "Classification",
        __config__=ConfigDict(extra="forbid"),
        primary_category=one_of(PRIMARY_CATEGORIES),
        issue_type=one_of(profile.issue_types),
        component=one_of(profile.components),
        root_cause=one_of(ROOT_CAUSES),
        severity=one_of(SEVERITY_LEVELS),
        sentiment=one_of(SENTIMENTS),
        has_property_damage=(StrictBool, ...),
        confidence=(float, Field(ge=0, le=1, strict=True)),
        reasoning=(str, ...),
    )


@dataclass
class ClassificationResult:
    review_id: str
    title: str
    text: str
    rating: Optional[float]
    date: str
    status: str
    error: Optional[str] = None

    primary_category: Optional[str] = None
    issue_type: Optional[str] = None
    component: Optional[str] = None
    root_cause: Optional[str] = None
    severity: Optional[str] = None
    sentiment: Optional[str] = None
    has_property_damage: Optional[bool] = None

    llm_confidence: Optional[float] = None  # the model's own estimate; not calibrated
    rules_agree: Optional[bool] = None      # rules found the same issue type as the LLM
    overrides: list[dict] = field(default_factory=list)
    reasoning: str = ""
    processing_time_seconds: float = 0.0
    raw_response: Optional[str] = None
    request_id: Optional[str] = None        # AWS request ID, for matching with AWS logs

    review_reasons: list[str] = field(default_factory=list)
    review_status: str = "not_required"     # or "pending" until a person decides

    def to_dict(self):
        return asdict(self)


def review_reasons(result: ClassificationResult, run_id: str) -> list[str]:
    """Why a person must check this result. Empty if nobody has to."""
    reasons = []
    if result.status != OK:
        reasons.append("classification failed")
    if result.severity in REVIEW_POLICY["severities"]:
        reasons.append("Critical severity")
    if REVIEW_POLICY["property_damage"] and result.has_property_damage:
        reasons.append("property damage")
    if result.rating is not None and result.rating <= REVIEW_POLICY["max_rating"]:
        reasons.append("1-star rating")
    if not reasons and int(sha256(f"{run_id}:{result.review_id}")[:8], 16) % 100 < REVIEW_POLICY["sample_percent"]:
        reasons.append("random sample")
    return reasons


def route(result: ClassificationResult, run_id: str):
    """Mark whether a person must check this result."""
    result.review_reasons = review_reasons(result, run_id)
    result.review_status = "pending" if result.review_reasons else "not_required"


def failed_result(review: dict, error: Exception) -> ClassificationResult:
    return ClassificationResult(
        review_id=review.get("id", "unknown"), title=review.get("title", ""), text=review.get("text", ""),
        rating=review.get("rating"), date=review.get("date", ""), status=FAILED, error=f"{type(error).__name__}: {error}")


def code_version() -> dict:
    """Identify the code by content, and by Git commit when there is one."""
    root = Path(__file__).parent
    files = {p.relative_to(root).as_posix(): sha256(p.read_bytes())
             for p in sorted([*root.glob("*.py"), *root.glob("service/*.py")])}
    if commit := os.environ.get("GIT_COMMIT"):  # set when the container image is built
        return {"code_sha256": sha256(canonical(files)), "git_commit": commit, "uncommitted_changes": None}
    try:
        def git(*args):
            return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()
        commit, dirty = git("rev-parse", "HEAD"), bool(git("status", "--porcelain", "--untracked-files=no"))
    except (OSError, subprocess.CalledProcessError):
        commit, dirty = None, None
    return {"code_sha256": sha256(canonical(files)), "git_commit": commit, "uncommitted_changes": dirty}


class ReviewClassifier:
    def __init__(self, model: str = BEDROCK_MODEL_ID, region: str | None = None,
                 use_hybrid: bool = True, profile: Profile | None = None, client=None):
        self.model = model
        # boto3 itself ignores AWS_REGION, which is the name AWS's own platforms set.
        self._client, self._region = client, region or os.environ.get("AWS_REGION") or None
        self.use_hybrid = use_hybrid
        self.profile = profile or load_profile(DEFAULT_PROFILE)
        self.rules = EnhancedAnalyzer(self.profile)
        self.schema = build_schema(self.profile)
        self.run_id = uuid.uuid4().hex
        self.tokens = Counter()
        self.last_request_id = None

    @property
    def client(self):
        """Bedrock client. Credentials come from the standard AWS chain, never from this code."""
        if self._client is None:
            try:
                self._client = boto3.client("bedrock-runtime", region_name=self._region, config=Config(
                    read_timeout=REQUEST_TIMEOUT, retries={"mode": "standard", "total_max_attempts": THROTTLE_ATTEMPTS}))
            except BotoCoreError as e:
                raise LLMError(f"Cannot set up the AWS client: {e}") from e
        return self._client

    def check_ready(self):
        """Raise LLMError unless this identity can call this model. Sends one tiny request."""
        self._converse(messages=[{"role": "user", "content": [{"text": "ping"}]}], inferenceConfig={"maxTokens": 1})

    def versions(self) -> dict:
        """Everything that can change a result, so any result can be traced to its cause."""
        blank = {"title": "", "text": "", "rating": None, "date": ""}
        prompt = [SYSTEM_PROMPT, self._build_prompt(blank), self._tool_config(), self._options()]
        return {
            "provider": "Amazon Bedrock", "model": self.model, "region": self.client.meta.region_name,
            "endpoint": self.client.meta.endpoint_url,
            "profile": self.profile.name, "profile_sha256": sha256(canonical(asdict(self.profile))),
            "prompt_sha256": sha256(canonical(prompt)), "mode": "hybrid" if self.use_hybrid else "llm_only",
            "review_policy": REVIEW_POLICY, **code_version(),
        }

    @staticmethod
    def _options() -> dict:
        return {"temperature": 0, "maxTokens": MAX_OUTPUT_TOKENS}

    def _tool_config(self) -> dict:
        """Force one tool call whose input is the classification.

        Only schema keywords that the Nova documentation shows are sent. The strict
        model still checks everything afterwards, including unknown fields.
        """
        schema = self.schema.model_json_schema()
        keep = ("type", "enum", "minimum", "maximum")
        properties = {name: {k: v for k, v in spec.items() if k in keep} for name, spec in schema["properties"].items()}
        return {
            "tools": [{"toolSpec": {
                "name": TOOL_NAME, "description": "Record the classification of one product review",
                "inputSchema": {"json": {"type": "object", "properties": properties, "required": schema["required"]}},
            }}],
            "toolChoice": {"tool": {"name": TOOL_NAME}},
        }

    def labels(self) -> dict[str, list]:
        """Valid values for each field a reviewer can change."""
        return {
            "primary_category": list(PRIMARY_CATEGORIES), "issue_type": self.profile.issue_types,
            "component": self.profile.components, "root_cause": ROOT_CAUSES, "severity": list(SEVERITY_LEVELS),
            "sentiment": SENTIMENTS, "has_property_damage": [True, False],
        }

    def _build_prompt(self, review: dict) -> str:
        def bullets(items):
            return "\n".join(f"   - {name}: {text}" for name, text in items.items())

        return CLASSIFICATION_PROMPT.format(
            product=self.profile.product,
            title=review["title"] or "N/A",
            text=review["text"],
            rating="N/A" if review["rating"] is None else review["rating"],
            date=review["date"] or "N/A",
            categories=bullets(PRIMARY_CATEGORIES),
            issue_types=", ".join(self.profile.issue_types),
            components=", ".join(self.profile.components),
            root_causes=", ".join(ROOT_CAUSES),
            severities=bullets(SEVERITY_LEVELS),
            sentiments=", ".join(SENTIMENTS),
        )

    def _converse(self, **request) -> dict:
        try:
            response = self.client.converse(modelId=self.model, **request)
        except ClientError as e:
            error = e.response.get("Error", {})
            raise LLMError(f"Bedrock refused the request: {error.get('Code')}: {error.get('Message')}",
                           retryable=error.get("Code") != "ValidationException") from e
        except BotoCoreError as e:
            raise LLMError(f"Bedrock request failed: {type(e).__name__}: {e}", retryable=True) from e
        usage = response.get("usage", {})
        self.tokens.update(input=usage.get("inputTokens", 0), output=usage.get("outputTokens", 0))
        self.last_request_id = response.get("ResponseMetadata", {}).get("RequestId")
        return response

    def _call_llm(self, prompt: str) -> str:
        """Return the tool input as JSON text."""
        response = self._converse(
            system=[{"text": SYSTEM_PROMPT}],
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig=self._options(),
            toolConfig=self._tool_config(),
        )
        content = response.get("output", {}).get("message", {}).get("content", [])
        calls = [block["toolUse"] for block in content if block.get("toolUse", {}).get("name") == TOOL_NAME]
        if len(calls) != 1:
            text = " ".join(block["text"] for block in content if "text" in block)
            raise InvalidOutput(f"Invalid LLM output: expected one tool call, got {len(calls)} "
                                f"(stop reason: {response.get('stopReason')})", text)
        return json.dumps(calls[0]["input"], ensure_ascii=False)

    def _parse(self, raw: str) -> dict:
        """Validate the whole response. Nothing is repaired or guessed."""
        try:
            return self.schema.model_validate_json(raw).model_dump()
        except ValidationError as e:
            problems = "; ".join(f"{'.'.join(map(str, p['loc'])) or 'response'}: {p['msg']}" for p in e.errors())
            raise InvalidOutput(f"Invalid LLM output: {problems}", raw) from e

    def _ask_llm(self, review: dict) -> tuple[dict, str]:
        prompt = self._build_prompt(review)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                raw = self._call_llm(prompt)
                return self._parse(raw), raw
            except InvalidOutput:
                if attempt == MAX_ATTEMPTS:
                    raise

    def classify(self, review: dict, raise_retryable: bool = False) -> ClassificationResult:
        """Classify one review in the shape returned by reviews.load_reviews.

        With raise_retryable, service trouble raises LLMError so the caller can try again later.
        """
        start = perf_counter()
        self.last_request_id = None
        rules = self.rules.analyze(review)
        base = {
            "review_id": review["id"], "title": review["title"], "text": review["text"],
            "rating": review["rating"], "date": review["date"],
        }
        try:
            llm, raw = self._ask_llm(review)
        except LLMError as e:
            if raise_retryable and e.retryable:
                raise
            values = {}
            if self.use_hybrid:
                values = {**self._rule_values(rules), "reasoning": "Rules only: the LLM gave no usable answer"}
            result = ClassificationResult(**base, status=FALLBACK if self.use_hybrid else FAILED,
                                          error=str(e), raw_response=e.raw_response, **values)
        else:
            confidence = llm.pop("confidence")
            rules_agree = llm["issue_type"] == rules.main_issue_type
            overrides = self._apply_rules(llm, rules) if self.use_hybrid else []
            result = ClassificationResult(**base, status=OK, llm_confidence=confidence, rules_agree=rules_agree,
                                          overrides=overrides, raw_response=raw, **llm)
        result.request_id = self.last_request_id
        result.processing_time_seconds = round(perf_counter() - start, 3)
        return result

    @staticmethod
    def _rule_values(rules: EnhancedAnalysisResult) -> dict:
        return {
            "primary_category": rules.primary_category,
            "issue_type": rules.main_issue_type,
            "component": rules.main_component,
            "root_cause": rules.main_root_cause,
            "severity": rules.severity,
            "sentiment": rules.sentiment,
            "has_property_damage": rules.has_property_damage,
        }

    @staticmethod
    def _apply_rules(values: dict, rules: EnhancedAnalysisResult) -> list[dict]:
        """Update values in place where the rules win, and record every change."""
        overrides = []

        def override(name, new, reason):
            if values[name] != new:
                overrides.append({"field": name, "llm": values[name], "final": new, "reason": reason})
                values[name] = new

        if values["issue_type"] == NO_ISSUE and rules.issues and rules.issues[0].confidence > 0.5:
            override("issue_type", rules.main_issue_type, "strong rule evidence of an issue")
            if values["primary_category"] == "Positive Experience":
                override("primary_category", rules.primary_category, "kept consistent with issue_type")
        if rules.has_property_damage:
            override("has_property_damage", True, "rules found property damage")

        # Weak rule evidence must not add a cause or severity to a "No Issue" result.
        has_issue = values["issue_type"] != NO_ISSUE
        if (has_issue or rules.severity == "Critical") and SEVERITY_RANK[rules.severity] > SEVERITY_RANK[values["severity"]]:
            override("severity", rules.severity, "more severe assessment wins")
        if has_issue and values["component"] == WHOLE_UNIT:
            override("component", rules.main_component, "rules found a specific component")
        if has_issue and values["root_cause"] == "Unknown":
            override("root_cause", rules.main_root_cause, "rules found a root cause")
        return overrides

    def classify_batch(self, reviews: list, progress: bool = True,
                       on_result: Callable[[ClassificationResult], None] | None = None) -> list[ClassificationResult]:
        results = []
        for review in tqdm(reviews, desc="Classifying", disable=not progress):
            try:
                result = self.classify(review)
            except Exception as e:  # one bad review must not lose the batch
                result = failed_result(review, e)
            route(result, self.run_id)
            results.append(result)
            if on_result:
                on_result(result)
        return results


def status_counts(results: list[ClassificationResult]) -> dict:
    counts = Counter(r.status for r in results)
    return {s: counts[s] for s in (OK, FALLBACK, FAILED)}


def save_results(results: list[ClassificationResult], output_path: str, metadata: dict) -> str:
    """Write the results file and return its SHA-256."""
    body = json.dumps({"metadata": metadata, "results": [r.to_dict() for r in results]},
                      indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
    Path(output_path).write_bytes(body)
    print(f"✓ Saved {len(results)} results to {output_path}")
    return sha256(body)


def print_status(results: list[ClassificationResult]):
    counts = status_counts(results)
    print(f"\nStatus: {counts[OK]} ok, {counts[FALLBACK]} fallback (rules only), {counts[FAILED]} failed")
    errors = Counter(r.error for r in results if r.error)
    for error, count in errors.most_common(5):
        print(f"   ⚠️  {count} × {error[:200]}")


def print_summary(results: list[ClassificationResult]):
    """Print distributions for reviews the LLM classified. This does not measure accuracy."""
    ok = [r for r in results if r.status == OK]
    print("\n" + "=" * 70 + f"\nSUMMARY OF {len(ok)} LLM-CLASSIFIED REVIEWS (fallback and failed excluded)\n" + "=" * 70)
    if not ok:
        print("Nothing to summarize.")
        return

    def show(title, values, order=None):
        counts = Counter(values)
        print(f"\n{title}:")
        for name in order or [n for n, _ in counts.most_common(10)]:
            pct = 100 * counts[name] / len(ok)
            print(f"   {name:34s} {counts[name]:4d} ({pct:5.1f}%) {'█' * int(pct / 3)}")

    show("Issue type", (r.issue_type for r in ok))
    show("Affected component", (r.component for r in ok if r.issue_type != NO_ISSUE))
    show("Root cause", (r.root_cause for r in ok if r.root_cause != "Unknown"))
    show("Severity", (r.severity for r in ok), order=list(reversed(SEVERITY_RANK)))
    show("Sentiment", (r.sentiment for r in ok), order=SENTIMENTS)

    rated = [r for r in ok if r.rating is not None]
    aligned = sum(r.sentiment == RATING_SENTIMENT_MAP.get(r.rating) for r in rated)
    print(f"\nProperty damage flagged:       {sum(r.has_property_damage for r in ok)}")
    print(f"Changed by rules:              {sum(bool(r.overrides) for r in ok)}")
    print(f"Rules agree on issue type:     {sum(bool(r.rules_agree) for r in ok)}")
    print(f"Average time:                  {sum(r.processing_time_seconds for r in ok) / len(ok):.2f}s")
    print(f"Sentiment matches star rating: {aligned}/{len(rated)}")
    print("   (not accuracy: the model sees the star rating)")


def main() -> int:
    use_utf8_output()
    parser = argparse.ArgumentParser(
        description="Classify product reviews with Amazon Nova on Bedrock, cross-checked by rules",
        epilog="Exit codes: 0 all ok, 1 could not run, 2 finished but some reviews are fallback or failed.")
    parser.add_argument("-i", "--input", required=True, help="Input file (CSV or JSON)")
    parser.add_argument("-o", "--output", required=True, help="Output JSON file")
    parser.add_argument("--profile", default=DEFAULT_PROFILE,
                        help=f"Product profile: {', '.join(available_profiles())}, or a path to a .toml file")
    parser.add_argument("--summary", "--evaluate", action="store_true", help="Print result distributions")
    parser.add_argument("--limit", type=int, help="Limit number of reviews to process")
    parser.add_argument("--model", default=BEDROCK_MODEL_ID,
                        help=f"Bedrock model or inference profile ID (default: {BEDROCK_MODEL_ID})")
    parser.add_argument("--region", help="AWS region (default: from your AWS configuration)")
    parser.add_argument("--no-progress", action="store_true", help="Disable progress bar")
    parser.add_argument("--no-hybrid", action="store_true", help="LLM only: no rule overrides and no fallback")
    parser.add_argument("--db", default=DEFAULT_DB, help=f"Audit log and review queue (default: {DEFAULT_DB})")
    args = parser.parse_args()

    try:
        classifier = ReviewClassifier(args.model, args.region, use_hybrid=not args.no_hybrid, profile=load_profile(args.profile))
        reviews, info = load_reviews(args.input)
        classifier.check_ready()
    except (LLMError, OSError, ValueError) as e:
        print(f"❌ {e}")
        return 1
    if args.limit is not None:
        reviews = reviews[:args.limit]

    metadata = {"run_id": classifier.run_id, "started_at": now(), "input": Path(args.input).name,
                "input_sha256": sha256(Path(args.input).read_bytes()), **classifier.versions(), **info}
    try:
        store = Store(args.db)
        store.record("run_started", metadata, classifier.run_id)
    except SQLAlchemyError as e:
        print(f"❌ Cannot write the audit log {args.db}, so nothing was run: {e}")
        return 1

    print(f"Classifying {len(reviews)} reviews with {classifier.model}, profile {classifier.profile.name}")
    results = classifier.classify_batch(reviews, progress=not args.no_progress)
    outcome = {"total_reviews": len(results), "status_counts": status_counts(results),
               "tokens": dict(classifier.tokens)}
    output_hash = save_results(results, args.output, {**metadata, "finished_at": now(), **outcome})
    try:
        queued = store.finish_run(classifier.run_id, [r.to_dict() for r in results], classifier.labels(),
                                  {**outcome, "output": Path(args.output).name, "output_sha256": output_hash})
    except SQLAlchemyError as e:
        print(f"❌ Results were saved, but the review queue and audit log were not updated: {e}")
        return 1
    finally:
        store.close()
    if args.summary:
        print_summary(results)
    print_status(results)
    print(f"Human review: {queued} of {len(results)} queued. See: python review_queue.py list")
    return 0 if all(r.status == OK for r in results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
