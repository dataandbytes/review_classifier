import pytest

from analyzer_enhanced import EnhancedAnalyzer
from config import DEFAULT_PROFILE
from profiles import available_profiles, load_profile
from reviews import load_reviews


def analyze(text, rating=None, profile=DEFAULT_PROFILE):
    review = {"id": "1", "title": "", "text": text, "rating": rating, "date": ""}
    return EnhancedAnalyzer(load_profile(profile)).analyze(review)


@pytest.mark.parametrize("text", [
    "No sparks at all after two weeks", "Not a single flame, never sparked. Perfect.", "It hasn’t sparked",
    "It didnt spark", "No flames or sparks", "Completely spark-free", "It never once sparked",
])
def test_negated_hazard_is_not_a_hazard(text):
    assert analyze(text, 5).main_issue_type != "Overheating/Fire"


@pytest.mark.parametrize("text", [
    "It sparked", "We couldn't stop the sparks", "Not only did it fail, it sparked", "I never expected it to spark",
    "No sparks for a year. Then it sparked everywhere.", "Nobody could explain the sparks",
])
def test_real_hazard_is_found(text):
    assert analyze(text, 1).main_issue_type == "Overheating/Fire"


@pytest.mark.parametrize("text, expected", [
    ("I recommend this", True), ("Highly recommended", True), ("I can't recommend it enough", True),
    ("I don't recommend this", False), ("I would not recommend it", False), ("Stay away", False),
    ("It is an air fryer", None),
])
def test_would_recommend(text, expected):
    assert analyze(text).would_recommend is expected


@pytest.mark.parametrize("text, expected", [
    ("It flooded my kitchen", True), ("The cabinet floor is warped", True), ("Ruined our hardwood floors", True),
    ("Filed an insurance claim", True), ("Easy repair, love it", False), ("No flooding, no damage", False),
    ("The box arrived damaged", False),
])
def test_property_damage(text, expected):
    assert analyze(text).has_property_damage is expected


def test_whole_words_only():
    assert analyze("It cracked, and the outdoor cover is fantastic").main_component == "System/Unit"


def test_large_cost_counts_only_next_to_damage():
    assert analyze("It sparked, $6,000 in repairs").severity == "Critical"
    assert analyze("It sparked, and the kit cost $1,200").severity != "Critical"


@pytest.mark.parametrize("name", available_profiles())
def test_profiles_load_and_compile(name):
    EnhancedAnalyzer(load_profile(name))


def test_profiles_change_the_labels():
    fire, leak = "Flames came out of the basket", "It leaked from the spout"
    assert analyze(fire, 1).main_issue_type == "Overheating/Fire"
    assert analyze(fire, 1, "tests/kettle.toml").main_issue_type == "No Issue"
    assert analyze(leak, 1).main_issue_type == "No Issue"
    assert (analyze(leak, 1, "tests/kettle.toml").main_issue_type, analyze(leak, 1, "tests/kettle.toml").main_component) == ("Leak", "Spout")


def test_unknown_profile():
    with pytest.raises(ValueError, match="Unknown profile"):
        load_profile("nope")


def test_synthetic_labels_are_valid():
    import pandas as pd
    profile = load_profile("quillmere_air_fryer")
    path = "samples/quillmere_air_fryer_reviews.csv"
    df = pd.read_csv(path, keep_default_na=False)
    assert set(df.expected_issue_type) <= set(profile.issue_types)
    assert set(df.expected_component) <= set(profile.components)
    reviews, info = load_reviews(path)
    assert (len(reviews), info) == (100, {"skipped_rows": 0, "redactions": {}})
    assert not any(k.startswith("expected") for r in reviews for k in r)
