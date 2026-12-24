"""Read review files into one consistent shape, with personal data redacted."""

import json
import math
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

import pandas as pd

from privacy import redact

# Compared after lower-casing and removing spaces, "_" and "-".
FIELD_NAMES = {
    "id": ["reviewid", "id"],
    "title": ["title", "reviewtitle", "headline", "summary"],
    "text": ["text", "reviewtext", "body", "content", "review"],
    "rating": ["rating", "starrating", "stars", "score", "overall"],
    "date": ["date", "reviewdate", "timestamp", "time"],
}


def use_utf8_output():
    """Stop Windows consoles and pipes from crashing on non-ASCII output."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _is_missing(value) -> bool:
    return value is None or (isinstance(value, float) and math.isnan(value))


def clean_text(value) -> str:
    """Collapse whitespace. Every other character is kept, including $ and /."""
    return "" if _is_missing(value) else re.sub(r"\s+", " ", str(value)).strip()


def parse_rating(value) -> float | None:
    """Parse '5.0 out of 5 stars', '5' or 5. Anything outside 1-5 is None."""
    try:
        rating = float(str(value).split()[0])
    except (ValueError, IndexError):
        return None
    return rating if 1 <= rating <= 5 else None


def parse_date(value) -> str:
    """Turn 'Reviewed in ... on September 10, 2025' into 2025-09-10."""
    text = clean_text(value)
    match = re.search(r"(\w+ \d+, \d+)", text)
    if match:
        try:
            return datetime.strptime(match.group(1), "%B %d, %Y").strftime("%Y-%m-%d")
        except ValueError:
            pass
    return text


def normalize_review(raw: dict, row: int) -> dict:
    """Keep only the five known fields, so extra columns never reach the model."""
    by_name = {re.sub(r"[\s_-]", "", str(k)).lower(): v for k, v in raw.items()}

    def pick(field):
        return next((by_name[n] for n in FIELD_NAMES[field] if n in by_name), None)

    return {
        "id": clean_text(pick("id")) or f"row_{row}",
        "title": clean_text(pick("title")),
        "text": clean_text(pick("text")),
        "rating": parse_rating(pick("rating")),
        "date": parse_date(pick("date")),
    }


def prepare(rows: list[dict]) -> tuple[list[dict], dict]:
    """Normalize and redact raw rows. Every review must pass through here first."""
    normalized = [normalize_review(raw, i) for i, raw in enumerate(rows, 1)]
    reviews = [r for r in normalized if r["text"]]
    redactions = Counter()
    for r in reviews:
        for name in ("title", "text"):
            r[name], found = redact(r[name])
            redactions += found
    return reviews, {"skipped_rows": len(normalized) - len(reviews), "redactions": dict(redactions)}


def load_reviews(input_path: str) -> tuple[list[dict], dict]:
    """Return the reviews and {'skipped_rows': n, 'redactions': {type: n}}."""
    path = Path(input_path)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        rows = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig").to_dict("records")
    elif suffix == ".json":
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
        rows = data.get("reviews", data.get("results", [data])) if isinstance(data, dict) else data
    else:
        raise ValueError(f"Unsupported file format: '{suffix}'. Use .csv or .json")

    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError(f"{path.name}: expected a list of review objects")

    reviews, info = prepare(rows)
    if not reviews:
        raise ValueError(f"{path.name}: no reviews with text found (looked for a column named "
                         f"{', '.join(FIELD_NAMES['text'])})")

    print(f"✓ Loaded {len(reviews)} reviews from {path.name}")
    if info["redactions"]:
        print("  Redacted: " + ", ".join(f"{n} {name}" for name, n in info["redactions"].items()))
    if info["skipped_rows"]:
        print(f"⚠️  Skipped {info['skipped_rows']} rows with no review text")
    duplicates = len(reviews) - len({r["id"] for r in reviews})
    if duplicates:
        print(f"⚠️  {duplicates} rows repeat an earlier review ID")
    return reviews, info
