import json

import pytest

from reviews import clean_text, load_reviews, parse_date, parse_rating


def write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("value, expected", [
    ("5.0 out of 5 stars", 5.0), ("4", 4.0), (3, 3.0),
    (None, None), ("", None), ("n/a", None), (float("nan"), None), ("0", None), ("11", None),
])
def test_parse_rating(value, expected):
    assert parse_rating(value) == expected


def test_parse_date():
    assert parse_date("Reviewed in the United States on September 10, 2025") == "2025-09-10"
    assert parse_date("2025-12-02") == "2025-12-02"
    assert parse_date(None) == ""


def test_clean_text_keeps_meaningful_characters():
    assert clean_text("Cost  $5000/floor.\nIt doesn’t work 😡") == "Cost $5000/floor. It doesn’t work 😡"


@pytest.mark.parametrize("header", ["reviewId", "reviewid", "review_id", "Review ID", "id"])
def test_review_id_column_variants(tmp_path, header):
    reviews, _ = load_reviews(write(tmp_path, "r.csv", f"{header},text\nA1,Fine\n"))
    assert reviews[0]["id"] == "A1"


def test_missing_optional_columns(tmp_path):
    reviews, _ = load_reviews(write(tmp_path, "r.csv", "text\nFine\n"))
    assert reviews == [{"id": "row_1", "title": "", "text": "Fine", "rating": None, "date": ""}]


def test_empty_rows_are_counted(tmp_path):
    reviews, info = load_reviews(write(tmp_path, "r.csv", "id,text\n1,Fine\n2,\n"))
    assert (len(reviews), info["skipped_rows"]) == (1, 1)


def test_the_word_none_is_not_treated_as_missing(tmp_path):
    reviews, _ = load_reviews(write(tmp_path, "r.csv", "id,title,text\n1,None,None\n"))
    assert (reviews[0]["title"], reviews[0]["text"]) == ("None", "None")


@pytest.mark.parametrize("name, content", [
    ("r.csv", "id,comment\n1,hello\n"), ("r.json", "[1, 2]"), ("r.json", "{bad"), ("r.txt", "hello"),
])
def test_bad_files_raise_value_error(tmp_path, name, content):
    with pytest.raises(ValueError):
        load_reviews(write(tmp_path, name, content))


def test_csv_and_json_load_the_same(tmp_path):
    from_csv, _ = load_reviews(write(tmp_path, "r.csv", "reviewId,rating,title,text,date\n7,2,Hm,It’s “ok”,2026-01-01\n"))
    from_json, _ = load_reviews(write(tmp_path, "r.json", json.dumps({"reviews": from_csv}, ensure_ascii=False)))
    assert from_csv == from_json
