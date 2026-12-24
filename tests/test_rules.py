import pytest

from analyzer_enhanced import EnhancedAnalyzer
from profiles import available_profiles, load_profile
from reviews import load_reviews


def analyze(text, rating=None, profile="water_filter"):
    review = {"id": "1", "title": "", "text": text, "rating": rating, "date": ""}
    return EnhancedAnalyzer(load_profile(profile)).analyze(review)


@pytest.mark.parametrize("text", [
    "No leaks at all after two weeks", "Not a single drip, never leaked. Perfect.", "It hasn’t leaked",
    "It didnt leak", "No drips or leaks", "Completely leak-free", "It never once leaked",
])
def test_negated_leak_is_not_a_leak(text):
    assert analyze(text, 5).main_issue_type != "Leak"


@pytest.mark.parametrize("text", [
    "It leaked", "We couldn't stop the leak", "Not only did it fail, it leaked", "I never expected it to leak",
    "No leaks for a year. Then it leaked everywhere.", "Nobody could fix the leak",
])
def test_real_leak_is_found(text):
    assert analyze(text, 1).main_issue_type == "Leak"


@pytest.mark.parametrize("text, expected", [
    ("I recommend this", True), ("Highly recommended", True), ("I can't recommend it enough", True),
    ("I don't recommend this", False), ("I would not recommend it", False), ("Stay away", False),
    ("It is a filter", None),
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
    assert analyze("Ordered online and it leaked").main_component == "System/Unit"


def test_large_cost_counts_only_next_to_damage():
    assert analyze("It leaked, $6,000 in repairs").severity == "Critical"
    assert analyze("It leaked, and the kit cost $1,200").severity != "Critical"


@pytest.mark.parametrize("name", available_profiles())
def test_profiles_load_and_compile(name):
    EnhancedAnalyzer(load_profile(name))


def test_profiles_change_the_labels():
    text = "Flames came out of the basket"
    assert analyze(text, 1, "quillmere_air_fryer").main_issue_type == "Overheating/Fire"
    assert analyze(text, 1, "water_filter").main_issue_type == "No Issue"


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
