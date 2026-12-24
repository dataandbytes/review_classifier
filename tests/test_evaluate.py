import json

import numpy as np
import pandas as pd
import pytest
from openpyxl import load_workbook

import evaluate as e
from profiles import load_profile

PROFILE = load_profile("quillmere_air_fryer")
REVIEWS = [
    {"id": "1", "title": "Bad", "text": "It caught fire and ruined the cabinet", "rating": 1.0, "date": ""},
    {"id": "2", "title": "=1+1", "text": "Lovely", "rating": 5.0, "date": ""},
    {"id": "3", "title": "Hm", "text": "Loud fan", "rating": 3.0, "date": ""},
]
GOLD = {
    "1": ("Overheating/Fire", "System/Unit", "Critical", "Yes"),
    "2": ("No Issue", "System/Unit", "None", "No"),
    "3": ("Noise/Vibration", "Fan/Motor", "Minor", "No"),
}


def fill(path, labels, suffix=""):
    book = load_workbook(path)
    sheet = book["Labels"]
    header = [c.value for c in sheet[1]]
    for row in sheet.iter_rows(min_row=2):
        for name, value in zip(e.FIELDS, labels[row[0].value]):
            row[header.index(name + suffix)].value = value
    book.save(path)


@pytest.fixture
def sheets(tmp_path):
    return [str(p) for p in e.make_sheets(REVIEWS, PROFILE, ["ann", "bob"], tmp_path)]


def prediction(review, status="ok", **changes):
    answer = {"primary_category": "Positive Experience", "issue_type": "No Issue", "component": "System/Unit",
              "root_cause": "Unknown", "severity": "None", "sentiment": "Positive", "has_property_damage": False,
              "confidence": 0.9, "reasoning": "x", **changes}
    return {"review_id": review["id"], "status": status, "raw_response": json.dumps(answer),
            **{k: review[k] for k in ("title", "text", "rating", "date")}}


def write_predictions(path, results, model="m", profile=PROFILE.name):
    path.write_text(json.dumps({"metadata": {"model": model, "profile": profile}, "results": results}), encoding="utf-8")
    return str(path)


def test_sheets_are_blind_and_safe(sheets):
    sheet = load_workbook(sheets[0])["Labels"]
    header = [c.value for c in sheet[1]]
    assert header == ["review_id", "rating", "title", "text", *e.FIELDS, "notes"]
    assert not any("expected" in h for h in header) and len(sheet.data_validations.dataValidation) == 4
    title = next(r[2] for r in sheet.iter_rows(min_row=2) if r[0].value == "2")
    assert title.value == "=1+1" and title.data_type == "s"


def test_existing_labels_are_never_overwritten(sheets, tmp_path):
    with pytest.raises(ValueError, match="overwrite"):
        e.make_sheets(REVIEWS, PROFILE, ["ann", "bob"], tmp_path)


def test_labelers_must_differ(tmp_path):
    with pytest.raises(ValueError, match="different"):
        e.make_sheets(REVIEWS, PROFILE, ["Ann", "ann "], tmp_path)


@pytest.mark.parametrize("bad", [None, "Fire!!"])
def test_blank_or_unknown_labels_stop_the_evaluation(sheets, bad):
    fill(sheets[0], {**GOLD, "3": (bad, *GOLD["3"][1:])})
    with pytest.raises(ValueError, match="1 labels are blank or not in the list"):
        e.read_labels(sheets[0], PROFILE)


def test_same_file_twice_is_rejected(sheets):
    with pytest.raises(ValueError, match="same file"):
        e.load_pair([sheets[0], sheets[0]], PROFILE)


def test_disagreements_must_be_settled(sheets, tmp_path, monkeypatch):
    fill(sheets[0], GOLD)
    fill(sheets[1], {**GOLD, "3": ("No Issue", *GOLD["3"][1:])})
    with pytest.raises(ValueError, match="disagreements"):
        e.human_reference(sheets, None, PROFILE)

    out = tmp_path / "adj.xlsx"
    monkeypatch.setattr("sys.argv", ["evaluate.py", "agree", "--profile", PROFILE.name, *sheets, "-o", str(out)])
    assert e.main() == 0
    rows = list(load_workbook(out)["Labels"].iter_rows(values_only=True))
    assert len(rows) == 2 and rows[1][0] == "3"
    assert dict(zip(rows[0], rows[1]))["issue_type_final"] is None
    with pytest.raises(ValueError, match="blank"):
        e.human_reference(sheets, str(out), PROFILE)

    fill(out, GOLD, "_final")
    gold, agreement = e.human_reference(sheets, str(out), PROFILE)
    assert gold.loc["3", "issue_type"] == "Noise/Vibration"
    assert agreement[0]["agree"] == pytest.approx(2 / 3)


def test_kappa():
    assert e.cohen_kappa(pd.Series(list("aabb")), pd.Series(list("aabb"))) == 1
    assert e.cohen_kappa(pd.Series(list("aabb")), pd.Series(list("abab"))) == 0
    assert np.isnan(e.cohen_kappa(pd.Series(list("aa")), pd.Series(list("aa"))))


def test_macro_f1():
    gold = pd.Series(["a", "a", "a", "b"])
    assert e.macro_f1(gold, gold) == 1
    assert e.macro_f1(gold, pd.Series(["a"] * 4)) == pytest.approx((6 / 7 + 0) / 2)


def test_three_systems_and_scores():
    predictions = {r["id"]: prediction(r) for r in REVIEWS}
    out = e.system_outputs(predictions, list(GOLD), PROFILE)
    assert out["llm"].loc["1", "severity"] == "None" and out["llm"].loc["1", "has_property_damage"] == False  # noqa: E712
    assert out["hybrid"].loc["1", "severity"] == "Critical" and out["hybrid"].loc["1", "has_property_damage"] == True  # noqa: E712

    gold = pd.DataFrame.from_dict(GOLD, orient="index", columns=e.FIELDS)
    gold["has_property_damage"] = gold["has_property_damage"] == "Yes"
    scores = e.score(gold, out)
    change = scores["fields"]["has_property_damage"]["hybrid_vs_llm"]
    assert (change["fixed"], change["broken"]) == (1, 0)
    critical = scores["safety"]["Critical severity"]
    assert critical["llm"]["missed_ids"] == ["1"] and critical["hybrid"]["caught"] == 1


def test_llm_failure_counts_against_the_llm_only():
    out = e.system_outputs({"1": prediction(REVIEWS[0], status="fallback")}, ["1"], PROFILE)
    assert out["llm"].loc["1"].isna().all()
    assert out["hybrid"].loc["1"].equals(out["rules"].loc["1"])


def test_prediction_files_must_be_consistent(tmp_path):
    a = write_predictions(tmp_path / "a.json", [prediction(REVIEWS[0])])
    other_model = write_predictions(tmp_path / "b.json", [prediction(REVIEWS[1])], model="other")
    other_profile = write_predictions(tmp_path / "c.json", [], profile="water_filter")
    for paths, message in [([a, a], "twice"), ([a, other_model], "mix models"), ([other_profile], "used profile")]:
        with pytest.raises(ValueError, match=message):
            e.load_predictions(paths, PROFILE)
    predictions, _ = e.load_predictions([a], PROFILE)
    with pytest.raises(ValueError, match="no prediction"):
        e.system_outputs(predictions, ["1", "2"], PROFILE)


def test_verdict_needs_an_interval_clear_of_zero():
    assert e.verdict({"ci95": (0.01, 0.1)}) == "hybrid better"
    assert e.verdict({"ci95": (-0.1, -0.01)}) == "hybrid worse"
    assert e.verdict({"ci95": (0.0, 0.1)}) == "no clear difference"
