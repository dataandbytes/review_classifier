#!/usr/bin/env python3
"""
Amazon Review Classifier
Hybrid LLM + Rule-based classification using Ollama/Mistral with Enhanced Taxonomy
"""

import json
import time
import argparse
import requests
from datetime import datetime
from pathlib import Path
from typing import Optional, List
from dataclasses import dataclass, asdict, field
import pandas as pd
from tqdm import tqdm

from config import (
    PRIMARY_CATEGORIES, ISSUE_TYPES, COMPONENTS, ROOT_CAUSES, SEVERITY_LEVELS,
    SENTIMENTS, ASPECTS, OLLAMA_MODEL, OLLAMA_URL,
    REQUEST_TIMEOUT, CLASSIFICATION_PROMPT, SYSTEM_PROMPT,
    get_category_list, validate_classification,
    parse_rating, parse_date, RATING_SENTIMENT_MAP
)

# Import enhanced analyzer for hybrid approach
from analyzer_enhanced import EnhancedAnalyzer


@dataclass
class ClassificationResult:
    """Structured classification result with enhanced taxonomy."""
    review_id: str
    title: str
    text: str
    rating: float
    date: str
    
    # Enhanced classification fields
    primary_category: str
    issue_type: str
    component: str
    root_cause: str
    severity: str
    sentiment: str
    confidence: float
    has_property_damage: bool
    
    # Additional metadata
    reasoning: str
    processing_time_seconds: float
    validation_errors: List[str] = None
    raw_response: str = None
    
    def to_dict(self):
        return asdict(self)
    
    @property
    def issue_summary(self) -> str:
        """Generate human-readable issue summary."""
        if self.issue_type == "No Issue":
            return "No issues reported"
        comp = self.component if self.component != "System/Unit" else ""
        cause = f"({self.root_cause.lower()})" if self.root_cause != "Unknown" else ""
        return f"{comp} {self.issue_type} {cause}".strip().capitalize()


class AmazonReviewClassifier:
    """Hybrid classifier combining LLM intelligence with rule-based heuristics."""
    
    def __init__(self, model: str = OLLAMA_MODEL, base_url: str = OLLAMA_URL, 
                 use_hybrid: bool = True):
        self.model = model
        self.base_url = base_url.rstrip('/')
        self.api_url = f"{self.base_url}/api/generate"
        self.use_hybrid = use_hybrid
        
        # Initialize rule-based analyzer for hybrid approach
        self.rule_analyzer = EnhancedAnalyzer()
        
        self._verify_connection()
    
    def _verify_connection(self):
        """Verify Ollama is running and model is available."""
        try:
            resp = requests.get(f"{self.base_url}/api/tags", timeout=10)
            resp.raise_for_status()
            models = [m['name'] for m in resp.json().get('models', [])]
            
            # Check if our model is available (handle tag variations)
            model_base = self.model.split(':')[0]
            available = any(model_base in m for m in models)
            
            if not available:
                print(f"⚠️  Model '{self.model}' not found. Available: {models}")
                print(f"   Run: ollama pull {self.model}")
            else:
                print(f"✓ Connected to Ollama, model '{self.model}' ready")
                if self.use_hybrid:
                    print(f"✓ Hybrid mode enabled (LLM + rule-based heuristics)")
        except requests.exceptions.ConnectionError:
            raise ConnectionError(
                f"Cannot connect to Ollama at {self.base_url}. "
                "Please run 'ollama serve' first."
            )
    
    def _build_prompt(self, review: dict) -> str:
        """Build classification prompt for a review."""
        return CLASSIFICATION_PROMPT.format(
            title=review.get('title', 'N/A'),
            text=review.get('text', 'N/A'),
            rating=review.get('rating', 'N/A'),
            date=review.get('date', 'N/A')
        )
    
    def _call_llm(self, prompt: str) -> str:
        """Call the LLM API."""
        payload = {
            "model": self.model,
            "prompt": prompt,
            "system": SYSTEM_PROMPT,
            "stream": False,
            "options": {
                "temperature": 0.1,
                "num_predict": 500
            }
        }
        
        try:
            resp = requests.post(
                self.api_url,
                json=payload,
                timeout=REQUEST_TIMEOUT
            )
            resp.raise_for_status()
            return resp.json().get('response', '')
        except requests.exceptions.Timeout:
            raise TimeoutError(f"LLM request timed out after {REQUEST_TIMEOUT}s")
        except requests.exceptions.RequestException as e:
            raise RuntimeError(f"LLM API error: {e}")
    
    def _parse_response(self, response: str) -> dict:
        """Parse JSON from LLM response."""
        # Try to extract JSON from response
        response = response.strip()
        
        # Find JSON block
        start_idx = response.find('{')
        end_idx = response.rfind('}') + 1
        
        if start_idx == -1 or end_idx == 0:
            raise ValueError("No JSON found in response")
        
        json_str = response[start_idx:end_idx]
        
        try:
            return json.loads(json_str)
        except json.JSONDecodeError as e:
            # Try to fix common issues
            json_str = json_str.replace("'", '"')
            json_str = json_str.replace('\n', ' ')
            try:
                return json.loads(json_str)
            except:
                raise ValueError(f"Failed to parse JSON: {e}")
    
    def classify(self, review: dict) -> ClassificationResult:
        """Classify a single review using hybrid LLM + heuristic approach."""
        start_time = time.time()
        
        # Normalize review data
        review_id = review.get('reviewId', review.get('id', 'unknown'))
        title = review.get('title', '')
        text = review.get('text', '')
        rating = parse_rating(review.get('rating', 0))
        date = parse_date(review.get('date', ''))
        
        # Step 1: Get rule-based heuristic analysis first
        heuristic_result = self.rule_analyzer.analyze(review)
        
        # Step 2: Call LLM for classification
        prompt = self._build_prompt({
            'title': title,
            'text': text,
            'rating': rating,
            'date': date
        })
        
        try:
            raw_response = self._call_llm(prompt)
            parsed = self._parse_response(raw_response)
            llm_success = True
        except (ValueError, TimeoutError, RuntimeError) as e:
            # LLM failed, fall back to heuristics
            parsed = {}
            raw_response = str(e)
            llm_success = False
        
        # Step 3: Hybrid merge - combine LLM with heuristics
        if self.use_hybrid:
            result = self._merge_hybrid_results(
                llm_result=parsed,
                heuristic_result=heuristic_result,
                llm_success=llm_success
            )
        else:
            result = parsed if llm_success else {}
        
        # Step 4: Extract final values with validation
        issue_type = result.get('issue_type', heuristic_result.main_issue_type)
        if issue_type not in ISSUE_TYPES:
            issue_type = self._fuzzy_match(issue_type, ISSUE_TYPES) or heuristic_result.main_issue_type
        
        component = result.get('component', heuristic_result.main_component)
        if component not in COMPONENTS:
            component = self._fuzzy_match(component, COMPONENTS) or heuristic_result.main_component
        
        root_cause = result.get('root_cause', heuristic_result.main_root_cause)
        if root_cause not in ROOT_CAUSES:
            root_cause = self._fuzzy_match(root_cause, ROOT_CAUSES) or heuristic_result.main_root_cause
        
        severity = result.get('severity', heuristic_result.severity)
        if severity not in SEVERITY_LEVELS:
            severity = self._fuzzy_match(severity, SEVERITY_LEVELS) or heuristic_result.severity
        
        sentiment = result.get('sentiment', heuristic_result.sentiment)
        if sentiment not in SENTIMENTS:
            sentiment = self._fuzzy_match(sentiment, SENTIMENTS) or heuristic_result.sentiment
        
        primary_category = result.get('primary_category', heuristic_result.primary_category)
        if primary_category not in PRIMARY_CATEGORIES:
            primary_category = self._fuzzy_match(primary_category, list(PRIMARY_CATEGORIES.keys())) or heuristic_result.primary_category
        
        # Determine confidence based on agreement
        llm_confidence = float(result.get('confidence', 0.5)) if llm_success else 0.0
        heuristic_confidence = heuristic_result.issues[0].confidence if heuristic_result.issues else 0.5
        
        # Higher confidence if LLM and heuristics agree
        if llm_success and issue_type == heuristic_result.main_issue_type:
            final_confidence = min(1.0, (llm_confidence + heuristic_confidence) / 2 + 0.15)
        else:
            final_confidence = max(llm_confidence, heuristic_confidence)
        
        # Property damage: trust heuristics (keyword-based is reliable for this)
        has_property_damage = result.get('has_property_damage', False) or heuristic_result.has_property_damage
        
        classification = ClassificationResult(
            review_id=review_id,
            title=title,
            text=text,
            rating=rating,
            date=date,
            primary_category=primary_category,
            issue_type=issue_type,
            component=component,
            root_cause=root_cause,
            severity=severity,
            sentiment=sentiment,
            confidence=round(final_confidence, 2),
            has_property_damage=has_property_damage,
            reasoning=result.get('reasoning', f"Hybrid: LLM {'+ heuristics' if self.use_hybrid else 'only'}"),
            processing_time_seconds=time.time() - start_time,
            raw_response=raw_response if llm_success else None
        )
        
        # Validate
        classification.validation_errors = validate_classification(result) if llm_success else []
        
        return classification
    
    def _merge_hybrid_results(self, llm_result: dict, heuristic_result, llm_success: bool) -> dict:
        """
        Merge LLM and heuristic results using smart rules.
        
        Strategy:
        - Property damage: Trust heuristics (keyword detection is reliable)
        - Severity: Use higher severity (be conservative about safety)
        - Component: Trust heuristics if LLM gives generic "System/Unit"
        - Issue type: Trust heuristics if LLM is vague or disagrees with keywords
        - Sentiment: Trust LLM if successful, else heuristics
        """
        if not llm_success:
            # Full fallback to heuristics
            return {
                'primary_category': heuristic_result.primary_category,
                'issue_type': heuristic_result.main_issue_type,
                'component': heuristic_result.main_component,
                'root_cause': heuristic_result.main_root_cause,
                'severity': heuristic_result.severity,
                'sentiment': heuristic_result.sentiment,
                'confidence': heuristic_result.issues[0].confidence if heuristic_result.issues else 0.5,
                'has_property_damage': heuristic_result.has_property_damage,
                'reasoning': 'Heuristic fallback (LLM failed)'
            }
        
        merged = dict(llm_result)
        
        # Property damage: OR logic (if either detects it, flag it)
        if heuristic_result.has_property_damage:
            merged['has_property_damage'] = True
        
        # Severity: Use more severe assessment (safety first)
        severity_rank = {'Critical': 4, 'Major': 3, 'Minor': 2, 'None': 1}
        llm_sev = llm_result.get('severity', 'Minor')
        heuristic_sev = heuristic_result.severity
        if severity_rank.get(heuristic_sev, 0) > severity_rank.get(llm_sev, 0):
            merged['severity'] = heuristic_sev
        
        # Component: If LLM says generic "System/Unit" but heuristics found specific
        if llm_result.get('component') == 'System/Unit' and heuristic_result.main_component != 'System/Unit':
            merged['component'] = heuristic_result.main_component
        
        # Issue type: If LLM says "No Issue" but heuristics detected issues
        if llm_result.get('issue_type') == 'No Issue' and heuristic_result.main_issue_type != 'No Issue':
            # Check if heuristic has strong evidence
            if heuristic_result.issues and heuristic_result.issues[0].confidence > 0.5:
                merged['issue_type'] = heuristic_result.main_issue_type
        
        # Root cause: If LLM says "Unknown" but heuristics found cause
        if llm_result.get('root_cause') == 'Unknown' and heuristic_result.main_root_cause != 'Unknown':
            merged['root_cause'] = heuristic_result.main_root_cause
        
        # Add evidence from heuristics to reasoning
        evidence = []
        if heuristic_result.issues:
            evidence = heuristic_result.issues[0].evidence[:3]
        if evidence:
            merged['reasoning'] = f"{merged.get('reasoning', '')} [Heuristic evidence: {', '.join(evidence)}]"
        
        return merged
    
    def _fuzzy_match(self, value: str, options: list) -> Optional[str]:
        """Fuzzy match a value to valid options."""
        if not value:
            return None
        value_lower = value.lower().strip()
        for option in options:
            if option.lower() == value_lower:
                return option
            if value_lower in option.lower() or option.lower() in value_lower:
                return option
        return None
    
    def classify_batch(
        self,
        reviews: list,
        progress: bool = True,
        on_result: callable = None
    ) -> list:
        """Classify multiple reviews."""
        results = []
        iterator = tqdm(reviews, desc="Classifying") if progress else reviews
        
        for review in iterator:
            try:
                result = self.classify(review)
                results.append(result)
                
                if on_result:
                    on_result(result)
                    
            except Exception as e:
                print(f"\n⚠️  Error classifying {review.get('reviewId', 'unknown')}: {e}")
                # Add error result
                results.append(ClassificationResult(
                    review_id=review.get('reviewId', review.get('id', 'unknown')),
                    title=review.get('title', ''),
                    text=review.get('text', ''),
                    rating=parse_rating(review.get('rating', 0)),
                    date=parse_date(review.get('date', '')),
                    primary_category="Error",
                    issue_type="Unknown",
                    component="System/Unit",
                    root_cause="Unknown",
                    severity="Minor",
                    sentiment="Neutral",
                    confidence=0.0,
                    has_property_damage=False,
                    reasoning=str(e),
                    processing_time_seconds=0.0,
                    validation_errors=[str(e)]
                ))
        
        return results


def load_reviews(input_path: str) -> list:
    """Load reviews from CSV or JSON file."""
    path = Path(input_path)
    
    if path.suffix.lower() == '.csv':
        df = pd.read_csv(path)
        reviews = df.to_dict('records')
    elif path.suffix.lower() == '.json':
        with open(path, 'r') as f:
            reviews = json.load(f)
            if isinstance(reviews, dict):
                reviews = reviews.get('reviews', [reviews])
    else:
        raise ValueError(f"Unsupported file format: {path.suffix}")
    
    print(f"✓ Loaded {len(reviews)} reviews from {path.name}")
    return reviews


def save_results(results: list, output_path: str):
    """Save classification results to JSON."""
    output = {
        "metadata": {
            "generated_at": datetime.now().isoformat(),
            "total_reviews": len(results),
            "model": OLLAMA_MODEL
        },
        "results": [r.to_dict() for r in results]
    }
    
    with open(output_path, 'w') as f:
        json.dump(output, f, indent=2)
    
    print(f"✓ Saved {len(results)} results to {output_path}")


def evaluate_results(results: list):
    """Print evaluation summary with enhanced taxonomy."""
    print("\n" + "=" * 70)
    print("ENHANCED CLASSIFICATION SUMMARY")
    print("=" * 70)
    
    # Basic stats
    total = len(results)
    errors = sum(1 for r in results if r.validation_errors)
    avg_time = sum(r.processing_time_seconds for r in results) / total if total else 0
    damage_count = sum(1 for r in results if r.has_property_damage)
    
    print(f"\n📊 Overview:")
    print(f"   • Total reviews: {total}")
    print(f"   • Classification errors: {errors} ({100*errors/total:.1f}%)" if total else "")
    print(f"   • Property damage mentions: {damage_count} ({100*damage_count/total:.1f}%)" if total else "")
    print(f"   • Avg processing time: {avg_time:.2f}s per review")
    
    # Issue Type distribution
    issue_types = {}
    for r in results:
        it = r.issue_type
        issue_types[it] = issue_types.get(it, 0) + 1
    
    print(f"\n🔧 Issue Type Distribution:")
    for it, count in sorted(issue_types.items(), key=lambda x: -x[1]):
        pct = 100 * count / total if total else 0
        bar = "█" * int(pct / 3)
        print(f"   {it:22s} {count:4d} ({pct:5.1f}%) {bar}")
    
    # Component distribution
    components = {}
    for r in results:
        if r.issue_type != "No Issue":
            comp = r.component
            components[comp] = components.get(comp, 0) + 1
    
    if components:
        print(f"\n🔩 Affected Components:")
        for comp, count in sorted(components.items(), key=lambda x: -x[1])[:8]:
            pct = 100 * count / sum(components.values())
            bar = "█" * int(pct / 3)
            print(f"   {comp:22s} {count:4d} ({pct:5.1f}%) {bar}")
    
    # Root Cause distribution
    causes = {}
    for r in results:
        if r.root_cause != "Unknown":
            causes[r.root_cause] = causes.get(r.root_cause, 0) + 1
    
    if causes:
        print(f"\n🎯 Root Causes:")
        for cause, count in sorted(causes.items(), key=lambda x: -x[1]):
            pct = 100 * count / total if total else 0
            print(f"   {cause:25s} {count:4d} ({pct:5.1f}%)")
    
    # Severity distribution
    severities = {}
    for r in results:
        sev = r.severity
        severities[sev] = severities.get(sev, 0) + 1
    
    print(f"\n⚠️  Severity Distribution:")
    severity_colors = {"Critical": "🔴", "Major": "🟠", "Minor": "🟡", "None": "🟢"}
    for sev in ["Critical", "Major", "Minor", "None"]:
        count = severities.get(sev, 0)
        pct = 100 * count / total if total else 0
        print(f"   {severity_colors.get(sev, '')} {sev:10s} {count:4d} ({pct:5.1f}%)")
    
    # Sentiment distribution
    sentiments = {}
    for r in results:
        sent = r.sentiment
        sentiments[sent] = sentiments.get(sent, 0) + 1
    
    print(f"\n💭 Sentiment Distribution:")
    for sent, count in sorted(sentiments.items(), key=lambda x: -x[1]):
        pct = 100 * count / total if total else 0
        emoji = {"Positive": "😊", "Neutral": "😐", "Negative": "😠"}.get(sent, "")
        print(f"   {emoji} {sent:15s} {count:4d} ({pct:5.1f}%)")
    
    # Top specific issues (Component + Issue Type)
    combos = {}
    for r in results:
        if r.issue_type != "No Issue":
            combo = f"{r.component} → {r.issue_type}"
            combos[combo] = combos.get(combo, 0) + 1
    
    if combos:
        print(f"\n🏆 Top Specific Issues:")
        for combo, count in sorted(combos.items(), key=lambda x: -x[1])[:10]:
            pct = 100 * count / total if total else 0
            print(f"   {combo:40s} {count:4d} ({pct:5.1f}%)")
    
    # Rating vs Sentiment alignment
    print(f"\n🎯 Rating-Sentiment Alignment:")
    aligned = 0
    for r in results:
        expected = RATING_SENTIMENT_MAP.get(r.rating, "Neutral")
        if r.sentiment == expected:
            aligned += 1
    
    alignment_pct = 100 * aligned / total if total else 0
    print(f"   Aligned with star rating: {aligned}/{total} ({alignment_pct:.1f}%)")
    
    # Confidence stats
    confidences = [r.confidence for r in results if r.confidence > 0]
    
    if confidences:
        print(f"\n📈 Confidence Scores:")
        print(f"   Avg: {sum(confidences)/len(confidences):.2f}, Min: {min(confidences):.2f}, Max: {max(confidences):.2f}")
    
    print("\n" + "=" * 70)


def main():
    parser = argparse.ArgumentParser(
        description="Classify Amazon reviews using hybrid LLM + heuristics",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Hybrid mode (default) - LLM + rule-based heuristics
  python classifier.py -i reviews.csv -o results.json
  
  # LLM-only mode (disable heuristics)
  python classifier.py -i reviews.csv -o results.json --no-hybrid
  
  # With evaluation summary
  python classifier.py -i reviews.csv -o results.json --evaluate
  
  # Limit to first 10 reviews
  python classifier.py -i reviews.csv -o results.json --limit 10
        """
    )
    
    parser.add_argument('-i', '--input', required=True,
                        help='Input file (CSV or JSON)')
    parser.add_argument('-o', '--output', required=True,
                        help='Output JSON file')
    parser.add_argument('--evaluate', action='store_true',
                        help='Print evaluation summary')
    parser.add_argument('--limit', type=int, default=None,
                        help='Limit number of reviews to process')
    parser.add_argument('--model', default=OLLAMA_MODEL,
                        help=f'Ollama model to use (default: {OLLAMA_MODEL})')
    parser.add_argument('--no-progress', action='store_true',
                        help='Disable progress bar')
    parser.add_argument('--no-hybrid', action='store_true',
                        help='Disable hybrid mode (use LLM only)')
    
    args = parser.parse_args()
    
    # Load reviews
    reviews = load_reviews(args.input)
    
    if args.limit:
        reviews = reviews[:args.limit]
        print(f"ℹ️  Limited to {args.limit} reviews")
    
    # Initialize classifier
    try:
        classifier = AmazonReviewClassifier(
            model=args.model,
            use_hybrid=not args.no_hybrid
        )
    except ConnectionError as e:
        print(f"❌ {e}")
        return 1
    
    # Classify
    print(f"\n🔄 Classifying {len(reviews)} reviews...")
    results = classifier.classify_batch(reviews, progress=not args.no_progress)
    
    # Save results
    save_results(results, args.output)
    
    # Evaluate
    if args.evaluate:
        evaluate_results(results)
    
    return 0


if __name__ == "__main__":
    exit(main())
