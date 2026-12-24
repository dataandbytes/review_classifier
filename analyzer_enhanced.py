#!/usr/bin/env python3
"""
Rule-based review analyzer.

Finds issues with the keywords and patterns in a product profile. It runs
without a model, and the classifier uses it to cross-check the LLM.
"""

import re
import json
import argparse
from datetime import datetime
from collections import Counter
from dataclasses import dataclass, asdict, field
from typing import List, Optional

from config import DEFAULT_PROFILE, NO_ISSUE, WHOLE_UNIT
from profiles import Profile, available_profiles, load_profile
from reviews import load_reviews, use_utf8_output

DAMAGE_WORDS = r"(?:damag\w*|ruin\w*|destroy\w*|warp\w*|scorch\w*|melted|burn(?:ed|t) a hole|rot|rotted|rotten|mou?ld|mou?ldy)"
PROPERTY_WORDS = (r"(?:floors?|flooring|subfloor|cabinets?|cupboards?|counter(?:top)?s?|worktops?|walls?|ceilings?|"
                  r"kitchen|house|home|basement|downstairs|carpets?|hardwood|laminate|drywall|backsplash|outlet)")
LARGE_COST = r"\$\s?(?:\d{1,3}(?:,\d{3})+|\d{4,})"

ROOT_CAUSE_RULES = {
    "Manufacturing Defect": {
        "keywords": ["defect", "defective", "factory", "out of box", "DOA"],
        "patterns": [r"(manufacturing |factory )?defect", r"arrived (broken|defective|damaged)"],
    },
    "Material Failure": {
        "keywords": ["plastic cracked", "material failed", "cheap plastic", "thin material"],
        "patterns": [r"(plastic|material) (crack|fail|broke)", r"(cheap|thin|weak) (plastic|material)"],
    },
    "Design Problem": {
        "keywords": ["design flaw", "poorly designed", "bad design", "design issue"],
        "patterns": [r"(design|engineering) (flaw|problem|issue)", r"(poorly|badly) designed"],
    },
    "Normal Wear": {
        "keywords": ["wear and tear", "wore out", "after years", "over time", "eventually"],
        "patterns": [r"after (\d+) (year|month)", r"(normal |expected )?wear"],
    },
    "Installation Error": {
        "keywords": ["installed wrong", "user error", "my fault", "didn't follow"],
        "patterns": [r"(my |user |installation )(error|mistake|fault)"],
    },
    "Compatibility Issue": {
        "keywords": ["not compatible", "incompatible", "wrong model", "doesn't match", "different version"],
        "patterns": [r"wrong (model|version|type)"],
    },
}

SEVERITY_RULES = {
    "Critical": {
        "keywords": ["flooded", "ruined", "destroyed", "thousands", "insurance", "disaster",
                     "flames", "injury", "injured", "electric shock", "urgent care", "fire department"],
        "patterns": [r"flood(ed)? (my |the )?(house|kitchen|floor)", r"(water|fire|smoke) damage", r"caught fire",
                     rf"{LARGE_COST}[^.!?]{{0,40}}(damage|repair)", rf"(damage|repair)[^.!?]{{0,60}}{LARGE_COST}"],
    },
    "Major": {
        "keywords": ["leaked", "damaged", "broken", "doesn't work", "failed", "unusable"],
        "patterns": [r"(doesn't|won't|stopped) work", r"had to replace", r"(cabinet|floor) damage"],
    },
    "Minor": {
        "keywords": ["annoying", "inconvenient", "frustrating", "difficult", "tricky"],
        "patterns": [r"(minor|small) (issue|problem|leak)", r"bit (difficult|annoying)"],
    },
    "None": {
        "keywords": ["perfect", "great", "excellent", "no issues", "works well"],
        "patterns": [r"no (issues|problems)", r"works (great|perfectly)"],
    },
}

PROPERTY_DAMAGE_RULES = {
    "keywords": ["insurance", "property damage"],
    "patterns": [r"flood(ed|ing|s)?\b", r"(water|smoke|fire) damage",
                 rf"{DAMAGE_WORDS}\b[^.!?]{{0,60}}\b{PROPERTY_WORDS}\b",
                 rf"{PROPERTY_WORDS}\b[^.!?]{{0,60}}\b{DAMAGE_WORDS}\b"],
}

POSITIVE_WORDS = ["love", "great", "excellent", "perfect", "amazing", "best", "recommend",
                  "happy", "satisfied", "fantastic", "wonderful", "easy", "works well"]
NEGATIVE_WORDS = ["terrible", "horrible", "awful", "worst", "hate", "disappointed",
                  "frustrating", "avoid", "waste", "regret", "disaster", "nightmare",
                  "leaked", "flooded", "broke", "failed", "useless", "defective"]


# =============================================================================
# MATCHING
# =============================================================================

# Only these words may sit between a negator and the term it cancels. The list is
# short on purpose: "couldn't stop the leak" must still count as a leak.
_NEGATORS = (r"(?:not|no|never|without|zero|nor|neither|nothing|none|cannot|"
             r"(?:do|does|did|is|are|was|were|has|have|had|wo|would|ca|could|should|ai)n'?t)")
_FILLERS = (r"(?:a|an|any|single|more|major|real|strange|bad|signs?|of|had|have|has|having|been|"
            r"ever|once|even|yet|\w+\s+or)")
_NEGATED = re.compile(rf"(?<!\w){_NEGATORS}(?:\s+{_FILLERS})*\s+$", re.IGNORECASE)
_FREE = re.compile(r"[- ]free\b", re.IGNORECASE)


def straighten(text: str) -> str:
    return text.replace("\u2019", "'").replace("\u2018", "'")


def is_negated(text: str, start: int, end: int) -> bool:
    """True for 'no leaks', 'never had a leak', 'not a single drip', 'leak-free'."""
    return bool(_NEGATED.search(text[max(0, start - 60):start]) or _FREE.match(text[end:]))


def word_regex(word: str, inflect: bool = True) -> re.Pattern:
    """Match whole words, so 'line' does not match 'online'."""
    endings = "s|es|d|ed|ing|y" if inflect else "s"
    return re.compile(rf"(?<!\w){re.escape(word)}(?:{endings})?(?!\w)", re.IGNORECASE)


def compile_rule(rule: dict, inflect: bool = True) -> list[tuple[str, float, re.Pattern]]:
    return ([("keyword", 1.0, word_regex(k, inflect)) for k in rule.get("keywords", [])]
            + [("pattern", 2.0, re.compile(rf"(?<!\w)(?:{p})", re.IGNORECASE)) for p in rule.get("patterns", [])])


def score_rule(text: str, compiled: list) -> tuple[float, list[str]]:
    """Add up every matcher with at least one hit that is not negated."""
    score, evidence = 0.0, []
    for kind, weight, regex in compiled:
        hit = next((m for m in regex.finditer(text) if not is_negated(text, *m.span())), None)
        if hit:
            score += weight
            evidence.append(f"{kind}: {hit.group()}")
    return score, evidence


# =============================================================================
# RESULTS
# =============================================================================

@dataclass
class DetailedIssue:
    issue_type: str
    component: str
    root_cause: str
    severity: str
    confidence: float  # keyword score scaled to 0-1; not a probability
    evidence: List[str] = field(default_factory=list)


@dataclass
class EnhancedAnalysisResult:
    review_id: str
    title: str
    text: str
    rating: Optional[float]
    date: str
    primary_category: str
    sentiment: str
    sentiment_score: float
    issues: List[DetailedIssue]
    main_issue_type: str
    main_component: str
    main_root_cause: str
    severity: str
    key_phrases: List[str]
    word_count: int
    has_property_damage: bool
    mentions_warranty: bool
    would_recommend: Optional[bool]

    def to_dict(self):
        return asdict(self)

    @property
    def issue_summary(self) -> str:
        if self.main_issue_type == NO_ISSUE:
            return "No issues reported"
        parts = [] if self.main_component == WHOLE_UNIT else [self.main_component]
        parts.append(self.main_issue_type.lower())
        if self.main_root_cause != "Unknown":
            parts.append(f"({self.main_root_cause.lower()})")
        return " ".join(parts)


# =============================================================================
# ANALYZER
# =============================================================================

class EnhancedAnalyzer:
    """Rule-based analyzer for one product profile."""

    def __init__(self, profile: Profile | None = None):
        self.profile = profile or load_profile(DEFAULT_PROFILE)
        self.issue_rules = {k: compile_rule(r) for k, r in self.profile.issues.items()}
        self.component_rules = {k: compile_rule(r, inflect=False) for k, r in self.profile.parts.items()}
        self.cause_rules = {k: compile_rule(r) for k, r in ROOT_CAUSE_RULES.items()}
        self.severity_rules = {k: compile_rule(r) for k, r in SEVERITY_RULES.items()}
        self.damage_rule = compile_rule(PROPERTY_DAMAGE_RULES, inflect=False)
        self.positive = [word_regex(w) for w in POSITIVE_WORDS]
        self.negative = [word_regex(w) for w in NEGATIVE_WORDS]

    @staticmethod
    def _rank(text: str, rules: dict) -> list[tuple[str, float, list[str]]]:
        scored = [(name, *score_rule(text, compiled)) for name, compiled in rules.items()]
        return sorted((s for s in scored if s[1] > 0), key=lambda s: -s[1])

    def detect_issues(self, text: str) -> List[DetailedIssue]:
        """Return the main issue, then up to two strongly supported others."""
        text = straighten(text)
        matches = self._rank(text, self.issue_rules)
        if not matches:
            return []
        component = (self._rank(text, self.component_rules) or [(WHOLE_UNIT, 0, [])])[0]
        cause = (self._rank(text, self.cause_rules) or [("Unknown", 0, [])])[0]
        severity = (self._rank(text, self.severity_rules) or [("Minor", 0, [])])[0][0]

        main = matches[0]
        issues = [DetailedIssue(
            main[0], component[0], cause[0], severity,
            round(min((main[1] + component[1] + cause[1]) / 10, 1.0), 2),
            (main[2] + component[2] + cause[2])[:5],
        )]
        issues += [DetailedIssue(name, component[0], cause[0], severity, round(min(score / 8, 0.9), 2), evidence[:3])
                   for name, score, evidence in matches[1:3] if score >= 2]
        return issues

    def detect_sentiment(self, text: str, rating: float | None = None) -> tuple[str, float]:
        text = straighten(text)

        def count(words):
            return sum(any(not is_negated(text, *m.span()) for m in w.finditer(text)) for w in words)

        pos, neg = count(self.positive), count(self.negative)
        if rating is not None and rating >= 4:
            pos += 3
        elif rating is not None and rating <= 2:
            neg += 3
        score = (pos - neg) / (pos + neg) if pos + neg else 0.0
        sentiment = "Positive" if score > 0.2 else "Negative" if score < -0.2 else "Neutral"
        return sentiment, round(score, 3)

    def detect_primary_category(self, issues: List[DetailedIssue], sentiment: str) -> str:
        if not issues:
            return "Positive Experience" if sentiment == "Positive" else "Value Assessment"
        return self.profile.issues[issues[0].issue_type]["category"]

    def has_property_damage(self, text: str) -> bool:
        return score_rule(straighten(text), self.damage_rule)[0] > 0

    @staticmethod
    def would_recommend(text: str) -> Optional[bool]:
        text = straighten(text)
        if re.search(r"(can't|cannot|can not) recommend( \w+){0,3} (enough|highly)", text, re.IGNORECASE):
            return True
        mentions = list(re.finditer(r"\brecommend(ed)?\b", text, re.IGNORECASE))
        if (re.search(r"\b(don't buy|do not buy|avoid|stay away)\b", text, re.IGNORECASE)
                or any(is_negated(text, *m.span()) for m in mentions)):
            return False
        if mentions or re.search(r"\b(would buy again|love it)\b", text, re.IGNORECASE):
            return True
        return None

    @staticmethod
    def extract_key_phrases(text: str) -> List[str]:
        patterns = [
            r"\b(leak(ed|s|ing)?|flood(ed)?|crack(ed)?|broke|burst|melted)\b.{0,30}",
            r"\b(after|within) \d+ (year|month|week|day)s?",
            r"\b(easy|hard|difficult|impossible) to (install|replace|use|clean)",
            r"\b(great|poor|excellent|terrible) (product|quality|value)",
            r"\b(would|wouldn't|don't|do) recommend",
        ]
        found = [m.group().strip() for p in patterns for m in list(re.finditer(p, straighten(text), re.IGNORECASE))[:2]]
        return list(dict.fromkeys(found))[:5]

    def analyze(self, review: dict) -> EnhancedAnalysisResult:
        """Analyze one review in the shape returned by reviews.load_reviews."""
        text = f"{review['title']}. {review['text']}"
        issues = self.detect_issues(text)
        sentiment, score = self.detect_sentiment(text, review["rating"])
        main = issues[0] if issues else DetailedIssue(NO_ISSUE, WHOLE_UNIT, "Unknown", "None", 0.0)
        return EnhancedAnalysisResult(
            review_id=review["id"], title=review["title"], text=review["text"],
            rating=review["rating"], date=review["date"],
            primary_category=self.detect_primary_category(issues, sentiment),
            sentiment=sentiment, sentiment_score=score, issues=issues,
            main_issue_type=main.issue_type, main_component=main.component,
            main_root_cause=main.root_cause, severity=main.severity,
            key_phrases=self.extract_key_phrases(text), word_count=len(review["text"].split()),
            has_property_damage=self.has_property_damage(text),
            mentions_warranty=bool(re.search(r"\b(warranty|guarantee|refund|return(ed|ing)?)\b", text, re.IGNORECASE)),
            would_recommend=self.would_recommend(text),
        )

    def analyze_batch(self, reviews: list) -> List[EnhancedAnalysisResult]:
        return [self.analyze(r) for r in reviews]


# =============================================================================
# ENHANCED REPORTING
# =============================================================================

def generate_detailed_report(results: List[EnhancedAnalysisResult], output_path: str = None, profile: str = None):
    """Generate comprehensive analysis report."""
    print("\n" + "=" * 80)
    print("RULE-BASED REVIEW ANALYSIS REPORT")
    print("=" * 80)
    
    n = len(results)
    
    # === OVERVIEW ===
    print(f"\n{'─' * 40}")
    print("📊 OVERVIEW")
    print(f"{'─' * 40}")
    print(f"   Total Reviews: {n}")
    
    ratings = [r.rating for r in results if r.rating]
    if ratings:
        print(f"   Average Rating: {sum(ratings)/len(ratings):.2f} ★")
    
    damage_count = sum(1 for r in results if r.has_property_damage)
    print(f"   Property Damage Mentions: {damage_count} ({100*damage_count/n:.1f}%)")
    
    # === SENTIMENT ===
    print(f"\n{'─' * 40}")
    print("💭 SENTIMENT BREAKDOWN")
    print(f"{'─' * 40}")
    sentiment_counts = Counter(r.sentiment for r in results)
    for sent in ["Positive", "Neutral", "Negative"]:
        count = sentiment_counts.get(sent, 0)
        pct = 100 * count / n
        bar = "█" * int(pct / 2)
        emoji = {"Positive": "😊", "Neutral": "😐", "Negative": "😠"}[sent]
        print(f"   {emoji} {sent:10s} {count:4d} ({pct:5.1f}%) {bar}")
    
    # === ISSUE TYPES ===
    print(f"\n{'─' * 40}")
    print("🔧 ISSUE TYPES")
    print(f"{'─' * 40}")
    issue_counts = Counter(r.main_issue_type for r in results)
    for issue, count in issue_counts.most_common(10):
        pct = 100 * count / n
        bar = "█" * int(pct / 2)
        print(f"   {issue:20s} {count:4d} ({pct:5.1f}%) {bar}")
    
    # === AFFECTED COMPONENTS ===
    print(f"\n{'─' * 40}")
    print("🔩 AFFECTED COMPONENTS")
    print(f"{'─' * 40}")
    component_counts = Counter(r.main_component for r in results if r.main_issue_type != NO_ISSUE)
    for comp, count in component_counts.most_common(10):
        pct = 100 * count / len([r for r in results if r.main_issue_type != NO_ISSUE]) if component_counts else 0
        bar = "█" * int(pct / 2)
        print(f"   {comp:20s} {count:4d} ({pct:5.1f}%) {bar}")
    
    # === ROOT CAUSES ===
    print(f"\n{'─' * 40}")
    print("🎯 ROOT CAUSES")
    print(f"{'─' * 40}")
    cause_counts = Counter(r.main_root_cause for r in results if r.main_root_cause != "Unknown")
    for cause, count in cause_counts.most_common():
        pct = 100 * count / n
        print(f"   {cause:25s} {count:4d} ({pct:5.1f}%)")
    
    # === SEVERITY ===
    print(f"\n{'─' * 40}")
    print("⚠️  SEVERITY DISTRIBUTION")
    print(f"{'─' * 40}")
    severity_counts = Counter(r.severity for r in results)
    severity_colors = {"Critical": "🔴", "Major": "🟠", "Minor": "🟡", "None": "🟢"}
    for sev in ["Critical", "Major", "Minor", "None"]:
        count = severity_counts.get(sev, 0)
        pct = 100 * count / n
        print(f"   {severity_colors[sev]} {sev:10s} {count:4d} ({pct:5.1f}%)")
    
    # === TOP ISSUE COMBINATIONS ===
    print(f"\n{'─' * 40}")
    print("🏆 TOP SPECIFIC ISSUES (Component + Issue Type)")
    print(f"{'─' * 40}")
    
    issue_combos = Counter(
        f"{r.main_component} → {r.main_issue_type}"
        for r in results if r.main_issue_type != NO_ISSUE
    )
    for combo, count in issue_combos.most_common(10):
        pct = 100 * count / n
        print(f"   {combo:40s} {count:4d} ({pct:5.1f}%)")
    
    # === CRITICAL ISSUES (with property damage) ===
    critical = [r for r in results if r.has_property_damage]
    if critical:
        print(f"\n{'─' * 40}")
        print(f"🚨 REVIEWS MENTIONING PROPERTY DAMAGE ({len(critical)} reviews)")
        print(f"{'─' * 40}")
        
        critical_components = Counter(r.main_component for r in critical)
        for comp, count in critical_components.most_common(5):
            print(f"   • {comp}: {count} incidents")
    
    # === SAMPLE REVIEWS ===
    print(f"\n{'─' * 40}")
    print("📝 SAMPLE DETAILED CLASSIFICATIONS")
    print(f"{'─' * 40}")
    
    # Show interesting examples
    examples = {
        "Critical Issue": next((r for r in results if r.severity == "Critical"), None),
        "Component Issue": next((r for r in results if r.main_component != WHOLE_UNIT), None),
        "Positive Review": next((r for r in results if r.sentiment == "Positive"), None)
    }
    
    for label, example in examples.items():
        if example:
            print(f"\n   [{label}]")
            print(f"   Title: \"{example.title[:50]}{'...' if len(example.title) > 50 else ''}\"")
            print(f"   Rating: {example.rating}★ | Sentiment: {example.sentiment}")
            print(f"   Issue: {example.issue_summary}")
            print(f"   Severity: {example.severity}")
            if example.issues and example.issues[0].evidence:
                print(f"   Evidence: {', '.join(example.issues[0].evidence[:3])}")
    
    print("\n" + "=" * 80)
    
    # === SAVE DETAILED RESULTS ===
    if output_path:
        # Aggregate statistics
        stats = {
            "overview": {
                "total_reviews": n,
                "avg_rating": round(sum(ratings)/len(ratings), 2) if ratings else 0,
                "property_damage_count": damage_count
            },
            "sentiment_distribution": dict(sentiment_counts),
            "issue_type_distribution": dict(issue_counts),
            "component_distribution": dict(component_counts),
            "root_cause_distribution": dict(cause_counts),
            "severity_distribution": dict(severity_counts),
            "top_issue_combinations": dict(issue_combos.most_common(20))
        }
        
        output = {
            "metadata": {
                "generated_at": datetime.now().isoformat(),
                "total_reviews": n,
                "analysis_type": "enhanced_rule_based",
                "profile": profile
            },
            "statistics": stats,
            "results": [r.to_dict() for r in results]
        }
        
        with open(output_path, 'w', encoding='utf-8') as f:
            json.dump(output, f, indent=2, ensure_ascii=False, allow_nan=False)
        
        print(f"\n✓ Detailed results saved to {output_path}")


def main():
    use_utf8_output()
    parser = argparse.ArgumentParser(description="Rule-based review analyzer (no model needed)")
    parser.add_argument('-i', '--input', required=True, help='Input file (CSV or JSON)')
    parser.add_argument('-o', '--output', default=None, help='Output JSON file for detailed results')
    parser.add_argument('--profile', default=DEFAULT_PROFILE,
                        help=f"Product profile: {', '.join(available_profiles())}, or a path to a .toml file")
    parser.add_argument('--limit', type=int, default=None, help='Limit number of reviews')
    args = parser.parse_args()

    try:
        profile = load_profile(args.profile)
        reviews, _ = load_reviews(args.input)
    except (OSError, ValueError) as e:
        print(f"❌ {e}")
        return 1
    if args.limit is not None:
        reviews = reviews[:args.limit]
        print(f"ℹ️  Limited to {len(reviews)} reviews")
    if not reviews:
        print("❌ No reviews to analyze")
        return 1

    generate_detailed_report(EnhancedAnalyzer(profile).analyze_batch(reviews), args.output, profile.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
