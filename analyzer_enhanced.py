#!/usr/bin/env python3
"""
Amazon Review Analyzer - Enhanced Version
Multi-dimensional classification with detailed issue tracking
"""

import re
import json
import argparse
from pathlib import Path
from datetime import datetime
from collections import Counter, defaultdict
from dataclasses import dataclass, asdict, field
from typing import List, Optional
import pandas as pd

from config import parse_rating, parse_date, RATING_SENTIMENT_MAP


# =============================================================================
# ENHANCED TAXONOMY - Hierarchical Issue Classification
# =============================================================================

# Level 1: Primary Categories
PRIMARY_CATEGORIES = {
    "Product Defect": "Physical defects, manufacturing issues, material failures",
    "Performance Issue": "Functional problems affecting product operation",
    "Design Flaw": "Inherent design problems causing usability issues",
    "Installation Problem": "Issues during setup or installation",
    "Maintenance Issue": "Problems with upkeep, replacement, or servicing",
    "Customer Service": "Support, warranty, and communication issues",
    "Value Assessment": "Price, worth, and cost-related feedback",
    "Positive Experience": "Satisfaction and praise"
}

# Level 2: Issue Types (what kind of problem)
ISSUE_TYPES = {
    "Leak": {
        "keywords": ["leak", "leaking", "leaked", "drip", "dripping", "seep", "spray", "spraying"],
        "patterns": [r"water (everywhere|damage)", r"flood(ed|ing)?", r"wet (floor|cabinet)"]
    },
    "Crack/Break": {
        "keywords": ["crack", "cracked", "broke", "broken", "split", "shattered", "snapped"],
        "patterns": [r"(crack|broke|split) (in|on|at)", r"fell apart"]
    },
    "Clog/Blockage": {
        "keywords": ["clog", "clogged", "blocked", "blockage", "stuck", "jammed"],
        "patterns": [r"(no|low|slow) (water )?flow", r"won't (flow|drain)"]
    },
    "Pressure Issue": {
        "keywords": ["pressure", "flow", "slow", "weak", "trickle"],
        "patterns": [r"(low|no|weak|lost) pressure", r"flow (stopped|reduced|slow)"]
    },
    "Fit/Compatibility": {
        "keywords": ["fit", "doesn't fit", "wrong size", "incompatible", "mismatch"],
        "patterns": [r"(doesn't|won't|does not) fit", r"wrong (size|model|part)"]
    },
    "Wear/Degradation": {
        "keywords": ["worn", "degraded", "deteriorated", "aged", "corroded", "rust"],
        "patterns": [r"(wore|worn) out", r"after (\d+) (year|month)"]
    },
    "Assembly Difficulty": {
        "keywords": ["difficult", "hard", "impossible", "struggle", "frustrating"],
        "patterns": [r"(hard|difficult|impossible) to (install|assemble|replace|remove)"]
    },
    "Missing/Wrong Part": {
        "keywords": ["missing", "wrong part", "incomplete", "not included"],
        "patterns": [r"missing (part|piece|component)", r"wrong (part|item)"]
    },
    "Quality Concern": {
        "keywords": ["cheap", "flimsy", "poor quality", "thin", "weak material"],
        "patterns": [r"(cheap|flimsy|poor) (plastic|material|quality)", r"feels? cheap"]
    },
    "No Issue": {
        "keywords": ["works great", "perfect", "excellent", "no problems", "love it"],
        "patterns": [r"no (issues|problems|complaints)", r"works (great|perfectly|well)"]
    }
}

# Level 3: Components (what part is affected)
COMPONENTS = {
    "O-Ring/Seal": {
        "keywords": ["o-ring", "o ring", "oring", "seal", "gasket", "washer", "rubber ring"],
        "patterns": [r"o[- ]?ring", r"rubber (seal|ring|gasket)"]
    },
    "Filter/Cartridge": {
        "keywords": ["filter", "cartridge", "element", "replacement filter"],
        "patterns": [r"filter (cartridge|element|housing)", r"(red|blue|white) filter"]
    },
    "Housing/Canister": {
        "keywords": ["housing", "canister", "casing", "shell", "container", "tube"],
        "patterns": [r"(filter |cartridge )?(housing|canister|casing)", r"plastic (housing|tube)"]
    },
    "Faucet/Spout": {
        "keywords": ["faucet", "spout", "tap", "dispenser", "nozzle"],
        "patterns": [r"(faucet|spout|tap) (leak|broke|crack)"]
    },
    "Connection/Fitting": {
        "keywords": ["connection", "fitting", "connector", "joint", "coupling", "adapter"],
        "patterns": [r"(brass |plastic )?(fitting|connector|connection)", r"where .* connects"]
    },
    "Tubing/Hose": {
        "keywords": ["tubing", "tube", "hose", "line", "pipe"],
        "patterns": [r"(water |supply )?(line|tube|hose|tubing)"]
    },
    "Valve": {
        "keywords": ["valve", "shutoff", "shut-off", "on/off"],
        "patterns": [r"(shut[- ]?off |water )?valve"]
    },
    "Mounting/Bracket": {
        "keywords": ["mount", "mounting", "bracket", "hardware", "screws"],
        "patterns": [r"(wall |under sink )?mount", r"mounting (bracket|hardware)"]
    },
    "System/Unit": {
        "keywords": ["system", "unit", "whole thing", "entire", "product"],
        "patterns": [r"(whole|entire) (system|unit|thing)", r"the (system|unit|product)"]
    },
    "Instructions/Manual": {
        "keywords": ["instructions", "manual", "directions", "guide"],
        "patterns": [r"instruction(s)? (unclear|confusing|wrong)"]
    }
}

# Level 4: Root Causes
ROOT_CAUSES = {
    "Manufacturing Defect": {
        "keywords": ["defect", "defective", "factory", "out of box", "DOA"],
        "patterns": [r"(manufacturing |factory )?defect", r"arrived (broken|defective|damaged)"]
    },
    "Material Failure": {
        "keywords": ["plastic cracked", "material failed", "cheap plastic", "thin material"],
        "patterns": [r"(plastic|material) (crack|fail|broke)", r"(cheap|thin|weak) (plastic|material)"]
    },
    "Design Problem": {
        "keywords": ["design flaw", "poorly designed", "bad design", "design issue"],
        "patterns": [r"(design|engineering) (flaw|problem|issue)", r"(poorly|badly) designed"]
    },
    "Normal Wear": {
        "keywords": ["wear and tear", "wore out", "after years", "over time", "eventually"],
        "patterns": [r"after (\d+) (year|month)", r"(normal |expected )?wear"]
    },
    "Installation Error": {
        "keywords": ["installed wrong", "user error", "my fault", "didn't follow"],
        "patterns": [r"(my |user |installation )?(error|mistake|fault)"]
    },
    "Compatibility Issue": {
        "keywords": ["not compatible", "wrong model", "doesn't match", "different version"],
        "patterns": [r"(not |in)?compatible", r"wrong (model|version|type)"]
    },
    "Unknown": {
        "keywords": [],
        "patterns": []
    }
}

# Severity Indicators
SEVERITY_INDICATORS = {
    "Critical": {
        "keywords": ["flooded", "ruined", "destroyed", "thousands", "insurance", "disaster"],
        "patterns": [r"flood(ed)? (my |the )?(house|kitchen|floor)", r"\$\d{4,}", r"water damage"]
    },
    "Major": {
        "keywords": ["leaked", "damaged", "broken", "doesn't work", "failed", "unusable"],
        "patterns": [r"(doesn't|won't|stopped) work", r"had to replace", r"(cabinet|floor) damage"]
    },
    "Minor": {
        "keywords": ["annoying", "inconvenient", "frustrating", "difficult", "tricky"],
        "patterns": [r"(minor|small) (issue|problem|leak)", r"bit (difficult|annoying)"]
    },
    "None": {
        "keywords": ["perfect", "great", "excellent", "no issues", "works well"],
        "patterns": [r"no (issues|problems)", r"works (great|perfectly)"]
    }
}


# =============================================================================
# ENHANCED ANALYSIS RESULT
# =============================================================================

@dataclass
class DetailedIssue:
    """Detailed issue identification."""
    issue_type: str
    component: str
    root_cause: str
    severity: str
    confidence: float
    evidence: List[str] = field(default_factory=list)
    
    def to_dict(self):
        return asdict(self)


@dataclass 
class EnhancedAnalysisResult:
    """Enhanced analysis result with detailed issue tracking."""
    review_id: str
    title: str
    text: str
    rating: float
    date: str
    
    # Primary classification
    primary_category: str
    sentiment: str
    sentiment_score: float
    
    # Detailed issues (can have multiple)
    issues: List[DetailedIssue]
    
    # Aggregated fields for filtering
    main_issue_type: str
    main_component: str
    main_root_cause: str
    severity: str
    
    # Additional metadata
    aspects: List[str]
    key_phrases: List[str]
    word_count: int
    has_property_damage: bool
    mentions_warranty: bool
    would_recommend: Optional[bool]
    
    def to_dict(self):
        result = asdict(self)
        result['issues'] = [i.to_dict() if hasattr(i, 'to_dict') else i for i in self.issues]
        return result
    
    @property
    def issue_summary(self) -> str:
        """Generate human-readable issue summary."""
        if not self.issues or self.main_issue_type == "No Issue":
            return "No issues reported"
        
        parts = []
        if self.main_component != "System/Unit":
            parts.append(self.main_component)
        parts.append(self.main_issue_type.lower())
        
        if self.main_root_cause != "Unknown":
            parts.append(f"({self.main_root_cause.lower()})")
        
        return " ".join(parts).capitalize()


# =============================================================================
# ENHANCED ANALYZER
# =============================================================================

class EnhancedAnalyzer:
    """Enhanced rule-based analyzer with detailed issue detection."""
    
    def __init__(self):
        self._compile_patterns()
    
    def _compile_patterns(self):
        """Compile all regex patterns."""
        self.issue_patterns = {}
        for issue, data in ISSUE_TYPES.items():
            self.issue_patterns[issue] = {
                'keywords': [k.lower() for k in data['keywords']],
                'patterns': [re.compile(p, re.IGNORECASE) for p in data['patterns']]
            }
        
        self.component_patterns = {}
        for comp, data in COMPONENTS.items():
            self.component_patterns[comp] = {
                'keywords': [k.lower() for k in data['keywords']],
                'patterns': [re.compile(p, re.IGNORECASE) for p in data['patterns']]
            }
        
        self.cause_patterns = {}
        for cause, data in ROOT_CAUSES.items():
            self.cause_patterns[cause] = {
                'keywords': [k.lower() for k in data['keywords']],
                'patterns': [re.compile(p, re.IGNORECASE) for p in data['patterns']]
            }
        
        self.severity_patterns = {}
        for sev, data in SEVERITY_INDICATORS.items():
            self.severity_patterns[sev] = {
                'keywords': [k.lower() for k in data['keywords']],
                'patterns': [re.compile(p, re.IGNORECASE) for p in data['patterns']]
            }
    
    def _score_match(self, text: str, keywords: list, patterns: list) -> tuple:
        """Score text and collect evidence."""
        text_lower = text.lower()
        score = 0.0
        evidence = []
        
        for kw in keywords:
            if kw in text_lower:
                score += 1.0
                evidence.append(f"keyword: {kw}")
        
        for pattern in patterns:
            match = pattern.search(text)
            if match:
                score += 2.0
                evidence.append(f"pattern: {match.group()}")
        
        return score, evidence
    
    def _detect_all_matches(self, text: str, pattern_dict: dict) -> List[tuple]:
        """Detect all matching items with scores."""
        matches = []
        for name, data in pattern_dict.items():
            score, evidence = self._score_match(text, data['keywords'], data['patterns'])
            if score > 0:
                matches.append((name, score, evidence))
        return sorted(matches, key=lambda x: -x[1])
    
    def detect_issues(self, text: str) -> List[DetailedIssue]:
        """Detect all issues mentioned in the review."""
        issues = []
        
        # Detect issue types
        issue_matches = self._detect_all_matches(text, self.issue_patterns)
        component_matches = self._detect_all_matches(text, self.component_patterns)
        cause_matches = self._detect_all_matches(text, self.cause_patterns)
        severity_matches = self._detect_all_matches(text, self.severity_patterns)
        
        # Get primary detections
        main_issue = issue_matches[0] if issue_matches else ("No Issue", 0, [])
        main_component = component_matches[0] if component_matches else ("System/Unit", 0, [])
        main_cause = cause_matches[0] if cause_matches else ("Unknown", 0, [])
        main_severity = severity_matches[0] if severity_matches else ("Minor", 0, [])
        
        # Create primary issue
        if main_issue[0] != "No Issue":
            total_score = main_issue[1] + main_component[1] + main_cause[1]
            confidence = min(total_score / 10.0, 1.0)
            
            evidence = main_issue[2] + main_component[2] + main_cause[2]
            
            issues.append(DetailedIssue(
                issue_type=main_issue[0],
                component=main_component[0],
                root_cause=main_cause[0],
                severity=main_severity[0],
                confidence=round(confidence, 2),
                evidence=evidence[:5]  # Limit evidence
            ))
        
        # Check for secondary issues (different issue types)
        for issue_name, score, evidence in issue_matches[1:3]:  # Top 3 issues
            if score >= 2 and issue_name != main_issue[0]:
                # Find best component for this issue
                comp = main_component[0]
                cause = main_cause[0]
                
                issues.append(DetailedIssue(
                    issue_type=issue_name,
                    component=comp,
                    root_cause=cause,
                    severity=main_severity[0],
                    confidence=round(min(score / 8.0, 0.9), 2),
                    evidence=evidence[:3]
                ))
        
        return issues
    
    def detect_sentiment(self, text: str, rating: float = None) -> tuple:
        """Enhanced sentiment detection."""
        positive_words = [
            "love", "great", "excellent", "perfect", "amazing", "best", "recommend",
            "happy", "satisfied", "fantastic", "wonderful", "easy", "works well"
        ]
        negative_words = [
            "terrible", "horrible", "awful", "worst", "hate", "disappointed",
            "frustrating", "avoid", "waste", "regret", "disaster", "nightmare",
            "leaked", "flooded", "broke", "failed", "useless", "defective"
        ]
        
        text_lower = text.lower()
        pos_score = sum(1 for w in positive_words if w in text_lower)
        neg_score = sum(1 for w in negative_words if w in text_lower)
        
        # Weight by rating
        if rating is not None:
            if rating >= 4:
                pos_score += 3
            elif rating <= 2:
                neg_score += 3
            elif rating == 3:
                pass  # Neutral weight
        
        total = pos_score + neg_score
        if total > 0:
            sentiment_score = (pos_score - neg_score) / total
        else:
            sentiment_score = 0.0
        
        if sentiment_score > 0.2:
            sentiment = "Positive"
        elif sentiment_score < -0.2:
            sentiment = "Negative"
        else:
            sentiment = "Neutral"
        
        return sentiment, round(sentiment_score, 3)
    
    def detect_primary_category(self, issues: List[DetailedIssue], sentiment: str) -> str:
        """Determine primary category based on issues."""
        if not issues or all(i.issue_type == "No Issue" for i in issues):
            return "Positive Experience" if sentiment == "Positive" else "Value Assessment"
        
        main_issue = issues[0]
        
        # Map issue types to categories
        category_map = {
            "Leak": "Product Defect",
            "Crack/Break": "Product Defect",
            "Clog/Blockage": "Performance Issue",
            "Pressure Issue": "Performance Issue",
            "Fit/Compatibility": "Design Flaw",
            "Wear/Degradation": "Product Defect",
            "Assembly Difficulty": "Installation Problem",
            "Missing/Wrong Part": "Installation Problem",
            "Quality Concern": "Product Defect",
            "No Issue": "Positive Experience"
        }
        
        return category_map.get(main_issue.issue_type, "Product Defect")
    
    def detect_additional_signals(self, text: str) -> dict:
        """Detect additional review signals."""
        text_lower = text.lower()
        
        return {
            'has_property_damage': any(w in text_lower for w in 
                ["flood", "damage", "ruined", "destroyed", "insurance", "repair"]),
            'mentions_warranty': any(w in text_lower for w in 
                ["warranty", "guarantee", "return", "refund", "replacement"]),
            'would_recommend': (
                True if any(w in text_lower for w in ["recommend", "would buy again", "love it"]) 
                else False if any(w in text_lower for w in ["don't buy", "avoid", "don't recommend", "stay away"])
                else None
            )
        }
    
    def extract_key_phrases(self, text: str) -> List[str]:
        """Extract key phrases from text."""
        phrases = []
        
        # Issue-related phrases
        issue_patterns = [
            r"(leaked?|flood(ed)?|crack(ed)?|broke|burst).{0,30}",
            r"(after|within) \d+ (year|month|week|day)s?",
            r"(easy|hard|difficult|impossible) to (install|replace|use)",
            r"(great|poor|excellent|terrible) (product|quality|value)",
            r"(would|wouldn't|don't|do) recommend"
        ]
        
        for pattern in issue_patterns:
            matches = re.findall(pattern, text, re.IGNORECASE)
            if matches:
                if isinstance(matches[0], tuple):
                    phrases.extend([' '.join(m).strip() for m in matches[:2]])
                else:
                    phrases.extend(matches[:2])
        
        return list(set(phrases))[:5]
    
    def analyze(self, review: dict) -> EnhancedAnalysisResult:
        """Perform enhanced analysis on a review."""
        review_id = review.get('reviewId', review.get('id', 'unknown'))
        title = review.get('title', '')
        text = review.get('text', '')
        rating = parse_rating(review.get('rating'))
        date = parse_date(review.get('date', ''))
        
        combined_text = f"{title} {text}"
        
        # Core analysis
        issues = self.detect_issues(combined_text)
        sentiment, sentiment_score = self.detect_sentiment(combined_text, rating)
        primary_category = self.detect_primary_category(issues, sentiment)
        
        # Additional signals
        signals = self.detect_additional_signals(combined_text)
        key_phrases = self.extract_key_phrases(text)
        
        # Determine main values
        main_issue = issues[0] if issues else None
        
        return EnhancedAnalysisResult(
            review_id=review_id,
            title=title,
            text=text,
            rating=rating,
            date=date,
            primary_category=primary_category,
            sentiment=sentiment,
            sentiment_score=sentiment_score,
            issues=issues,
            main_issue_type=main_issue.issue_type if main_issue else "No Issue",
            main_component=main_issue.component if main_issue else "System/Unit",
            main_root_cause=main_issue.root_cause if main_issue else "Unknown",
            severity=main_issue.severity if main_issue else "None",
            aspects=["Product"],  # Simplified for now
            key_phrases=key_phrases,
            word_count=len(text.split()),
            has_property_damage=signals['has_property_damage'],
            mentions_warranty=signals['mentions_warranty'],
            would_recommend=signals['would_recommend']
        )
    
    def analyze_batch(self, reviews: list) -> List[EnhancedAnalysisResult]:
        """Analyze multiple reviews."""
        return [self.analyze(r) for r in reviews]


# =============================================================================
# ENHANCED REPORTING
# =============================================================================

def generate_detailed_report(results: List[EnhancedAnalysisResult], output_path: str = None):
    """Generate comprehensive analysis report."""
    print("\n" + "=" * 80)
    print("ENHANCED AMAZON REVIEW ANALYSIS REPORT")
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
    component_counts = Counter(r.main_component for r in results if r.main_issue_type != "No Issue")
    for comp, count in component_counts.most_common(10):
        pct = 100 * count / len([r for r in results if r.main_issue_type != "No Issue"]) if component_counts else 0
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
        for r in results if r.main_issue_type != "No Issue"
    )
    for combo, count in issue_combos.most_common(10):
        pct = 100 * count / n
        print(f"   {combo:40s} {count:4d} ({pct:5.1f}%)")
    
    # === CRITICAL ISSUES (with property damage) ===
    critical = [r for r in results if r.has_property_damage]
    if critical:
        print(f"\n{'─' * 40}")
        print(f"🚨 CRITICAL ISSUES WITH PROPERTY DAMAGE ({len(critical)} reviews)")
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
        "Major Leak": next((r for r in results if r.main_issue_type == "Leak" and r.severity in ["Critical", "Major"]), None),
        "Component Failure": next((r for r in results if r.main_component in ["O-Ring/Seal", "Housing/Canister"]), None),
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
                "analysis_type": "enhanced_rule_based"
            },
            "statistics": stats,
            "results": [r.to_dict() for r in results]
        }
        
        with open(output_path, 'w') as f:
            json.dump(output, f, indent=2, default=str)
        
        print(f"\n✓ Detailed results saved to {output_path}")


def load_data(input_path: str) -> pd.DataFrame:
    """Load reviews from CSV or JSON."""
    path = Path(input_path)
    
    if path.suffix.lower() == '.csv':
        df = pd.read_csv(path)
    elif path.suffix.lower() == '.json':
        with open(path, 'r') as f:
            data = json.load(f)
            if isinstance(data, list):
                df = pd.DataFrame(data)
            else:
                df = pd.DataFrame(data.get('reviews', data.get('results', [data])))
    else:
        raise ValueError(f"Unsupported format: {path.suffix}")
    
    print(f"✓ Loaded {len(df)} reviews from {path.name}")
    return df


def main():
    parser = argparse.ArgumentParser(
        description="Enhanced Amazon review analyzer with detailed issue detection"
    )
    
    parser.add_argument('-i', '--input', required=True,
                        help='Input file (CSV or JSON)')
    parser.add_argument('-o', '--output', default=None,
                        help='Output JSON file for detailed results')
    parser.add_argument('--limit', type=int, default=None,
                        help='Limit number of reviews')
    
    args = parser.parse_args()
    
    # Load data
    df = load_data(args.input)
    reviews = df.to_dict('records')
    
    if args.limit:
        reviews = reviews[:args.limit]
        print(f"ℹ️  Limited to {args.limit} reviews")
    
    # Analyze
    print(f"\n🔄 Analyzing {len(reviews)} reviews with enhanced detection...")
    analyzer = EnhancedAnalyzer()
    results = analyzer.analyze_batch(reviews)
    
    # Generate report
    generate_detailed_report(results, args.output)
    
    return 0


if __name__ == "__main__":
    exit(main())
