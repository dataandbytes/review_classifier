"""Shared taxonomy, model settings and prompt.

Product-specific issue types and components live in profiles/*.toml.
"""

import os

PRIMARY_CATEGORIES = {
    "Product Defect": "Physical defects, manufacturing issues, material failures",
    "Performance Issue": "Functional problems affecting product operation",
    "Design Flaw": "Inherent design problems causing usability issues",
    "Installation Problem": "Issues during setup or installation",
    "Maintenance Issue": "Problems with upkeep, cleaning, replacement or servicing",
    "Customer Service": "Support, warranty and communication issues",
    "Value Assessment": "Price, worth and cost-related feedback",
    "Positive Experience": "Satisfaction and praise",
}

ROOT_CAUSES = [
    "Manufacturing Defect",
    "Material Failure",
    "Design Problem",
    "Normal Wear",
    "Installation Error",
    "Compatibility Issue",
    "Unknown",
]

SEVERITY_LEVELS = {
    "Critical": "Injury, fire, flooding, property damage or major loss",
    "Major": "Product failure, unusable",
    "Minor": "Annoyance, inconvenience",
    "None": "No issues",
}

SENTIMENTS = ["Positive", "Neutral", "Negative"]

NO_ISSUE = "No Issue"
WHOLE_UNIT = "System/Unit"

RATING_SENTIMENT_MAP = {
    1.0: "Negative",
    2.0: "Negative",
    3.0: "Neutral",
    4.0: "Positive",
    5.0: "Positive",
}

# The "us." profile keeps processing in US regions. "global." may route anywhere.
BEDROCK_MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", "us.amazon.nova-2-lite-v1:0")
REQUEST_TIMEOUT = 60  # seconds
THROTTLE_ATTEMPTS = 5  # total tries for throttling and network errors, with backoff
MAX_OUTPUT_TOKENS = 800
DEFAULT_PROFILE = "quillmere_air_fryer"

# Results a person must check. See MODEL_CARD.md for the evidence behind this.
REVIEW_POLICY = {
    "severities": ["Critical"],
    "property_damage": True,
    "max_rating": 1,
    "sample_percent": 10,  # random share of everything else
}

SYSTEM_PROMPT = """You are an expert product review analyst. Your task is to perform detailed issue analysis on customer reviews, identifying specific problems, affected components, and root causes.

Be precise and specific. Choose exactly one value for each field, using only the listed values."""

CLASSIFICATION_PROMPT = """Analyze this {product} review and classify the main issue.

## Review
- Title: {title}
- Text: {text}
- Star rating: {rating}
- Date: {date}

## Fields
- primary_category (choose ONE):
{categories}
- issue_type (choose ONE): {issue_types}
- component (choose the ONE most affected): {components}
- root_cause (choose ONE): {root_causes}
- severity (choose ONE):
{severities}
- sentiment (choose ONE): {sentiments}
- has_property_damage: true only if something other than the product was damaged
- confidence: 0.0 to 1.0
- reasoning: brief explanation

Record your answer by calling the record_classification tool once, with every field filled in.
"""
