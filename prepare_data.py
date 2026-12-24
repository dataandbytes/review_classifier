#!/usr/bin/env python3
"""
Amazon Review Data Preparation
Converts Amazon review CSV exports to standardized JSON format for classification
"""

import json
import argparse
import re
from pathlib import Path
from datetime import datetime
import pandas as pd

from config import parse_rating, parse_date, RATING_SENTIMENT_MAP


def clean_text(text: str) -> str:
    """Clean and normalize review text."""
    if pd.isna(text):
        return ""
    
    text = str(text)
    
    # Remove excessive whitespace
    text = re.sub(r'\s+', ' ', text)
    
    # Remove special characters but keep punctuation
    text = re.sub(r'[^\w\s.,!?\'"-]', '', text)
    
    return text.strip()


def detect_csv_format(df: pd.DataFrame) -> dict:
    """Detect the format of the CSV and return column mappings."""
    columns = [c.lower() for c in df.columns]
    
    # Common column name variations
    mappings = {
        'review_id': ['reviewid', 'review_id', 'id', 'asin'],
        'title': ['title', 'review_title', 'headline', 'summary'],
        'text': ['text', 'review_text', 'body', 'content', 'review', 'reviewtext'],
        'rating': ['rating', 'star_rating', 'stars', 'score', 'overall'],
        'date': ['date', 'review_date', 'reviewdate', 'timestamp', 'time']
    }
    
    detected = {}
    for field, variations in mappings.items():
        for var in variations:
            if var in columns:
                # Get original column name (with original case)
                idx = columns.index(var)
                detected[field] = df.columns[idx]
                break
    
    return detected


def convert_csv_to_json(
    input_path: str,
    output_path: str,
    limit: int = None,
    include_ground_truth: bool = False
) -> dict:
    """Convert Amazon CSV to standardized JSON format."""
    
    # Load CSV
    df = pd.read_csv(input_path)
    original_count = len(df)
    print(f"✓ Loaded {original_count} reviews from {Path(input_path).name}")
    
    # Detect column format
    col_map = detect_csv_format(df)
    print(f"  Detected columns: {col_map}")
    
    # Validate required columns
    required = ['text']
    missing = [r for r in required if r not in col_map]
    if missing:
        raise ValueError(f"Missing required columns: {missing}. Available: {list(df.columns)}")
    
    # Apply limit if specified
    if limit:
        df = df.head(limit)
        print(f"  Limited to {limit} reviews")
    
    # Convert to standardized format
    reviews = []
    for idx, row in df.iterrows():
        review = {
            'id': str(row.get(col_map.get('review_id', ''), f'review_{idx}')),
            'title': clean_text(row.get(col_map.get('title', ''), '')),
            'text': clean_text(row.get(col_map.get('text', ''), '')),
            'rating': parse_rating(row.get(col_map.get('rating', ''), None)),
            'date': parse_date(row.get(col_map.get('date', ''), ''))
        }
        
        # Skip empty reviews
        if not review['text']:
            continue
        
        # Add ground truth sentiment based on rating (for evaluation)
        if include_ground_truth and review['rating']:
            review['ground_truth_sentiment'] = RATING_SENTIMENT_MAP.get(
                review['rating'], 'Neutral'
            )
        
        reviews.append(review)
    
    # Build output structure
    output = {
        'metadata': {
            'source_file': Path(input_path).name,
            'generated_at': datetime.now().isoformat(),
            'total_reviews': len(reviews),
            'original_count': original_count
        },
        'reviews': reviews
    }
    
    # Calculate statistics
    ratings = [r['rating'] for r in reviews if r['rating']]
    if ratings:
        output['metadata']['rating_stats'] = {
            'min': min(ratings),
            'max': max(ratings),
            'avg': round(sum(ratings) / len(ratings), 2),
            'distribution': {
                f'{int(r)}★': ratings.count(r) 
                for r in sorted(set(ratings))
            }
        }
    
    # Save JSON
    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(output, f, indent=2, ensure_ascii=False)
    
    print(f"✓ Saved {len(reviews)} reviews to {output_path}")
    
    return output


def validate_json(input_path: str) -> bool:
    """Validate a JSON file is in the correct format for classification."""
    try:
        with open(input_path, 'r') as f:
            data = json.load(f)
        
        if 'reviews' not in data:
            print("❌ Missing 'reviews' key")
            return False
        
        reviews = data['reviews']
        if not isinstance(reviews, list):
            print("❌ 'reviews' should be a list")
            return False
        
        if not reviews:
            print("❌ No reviews found")
            return False
        
        # Check first review structure
        sample = reviews[0]
        required_fields = ['text']
        optional_fields = ['id', 'title', 'rating', 'date']
        
        for field in required_fields:
            if field not in sample:
                print(f"❌ Missing required field: {field}")
                return False
        
        print(f"✓ Valid JSON format with {len(reviews)} reviews")
        print(f"  Fields: {list(sample.keys())}")
        
        return True
        
    except json.JSONDecodeError as e:
        print(f"❌ Invalid JSON: {e}")
        return False
    except Exception as e:
        print(f"❌ Error: {e}")
        return False


def show_sample(input_path: str, n: int = 3):
    """Show sample reviews from a file."""
    path = Path(input_path)
    
    if path.suffix.lower() == '.csv':
        df = pd.read_csv(input_path)
        print(f"\n📄 CSV Preview ({len(df)} rows):")
        print(f"   Columns: {list(df.columns)}")
        print("\n   Sample rows:")
        for idx, row in df.head(n).iterrows():
            print(f"\n   [{idx}]")
            for col in df.columns:
                val = str(row[col])[:80]
                print(f"      {col}: {val}{'...' if len(str(row[col])) > 80 else ''}")
    
    elif path.suffix.lower() == '.json':
        with open(input_path, 'r') as f:
            data = json.load(f)
        
        reviews = data.get('reviews', data if isinstance(data, list) else [data])
        print(f"\n📄 JSON Preview ({len(reviews)} reviews):")
        
        if 'metadata' in data:
            print(f"   Metadata: {data['metadata']}")
        
        print("\n   Sample reviews:")
        for i, review in enumerate(reviews[:n]):
            print(f"\n   [{i}]")
            for key, val in review.items():
                val_str = str(val)[:80]
                print(f"      {key}: {val_str}{'...' if len(str(val)) > 80 else ''}")


def json_to_csv(input_path: str, output_path: str):
    """Convert JSON analysis results to CSV for easy readability."""
    with open(input_path, 'r') as f:
        data = json.load(f)
    
    # Get results array
    if 'results' in data:
        records = data['results']
    elif isinstance(data, list):
        records = data
    else:
        records = [data]
    
    if not records:
        print("❌ No records found in JSON")
        return None
    
    # Flatten nested structures
    flat_records = []
    for r in records:
        flat = {}
        for key, value in r.items():
            if key == 'issues' and isinstance(value, list):
                # Extract first issue details if not already present
                if value and 'issue_type' not in r:
                    issue = value[0]
                    flat['issue_type'] = issue.get('issue_type', '')
                    flat['component'] = issue.get('component', '')
                    flat['root_cause'] = issue.get('root_cause', '')
                    flat['issue_confidence'] = issue.get('confidence', '')
                    flat['evidence'] = ' | '.join(issue.get('evidence', [])[:3])
                continue
            elif isinstance(value, list):
                flat[key] = ' | '.join(str(v) for v in value)
            elif isinstance(value, dict):
                for k2, v2 in value.items():
                    flat[f"{key}_{k2}"] = v2
            else:
                flat[key] = value
        flat_records.append(flat)
    
    df = pd.DataFrame(flat_records)
    
    # Reorder columns for readability
    priority_cols = [
        'review_id', 'title', 'rating', 'date',
        'sentiment', 'sentiment_score',
        'primary_category', 'main_issue_type', 'main_component', 
        'main_root_cause', 'severity', 'has_property_damage',
        'issue_summary', 'key_phrases', 'word_count'
    ]
    
    cols = [c for c in priority_cols if c in df.columns]
    cols += [c for c in df.columns if c not in cols and c != 'text']
    if 'text' in df.columns:
        cols.append('text')
    
    df = df[cols]
    df.to_csv(output_path, index=False)
    
    print(f"✓ Converted {len(flat_records)} records to {output_path}")
    print(f"  Columns ({len(cols)}): {', '.join(cols[:6])}...")
    
    return df


def main():
    parser = argparse.ArgumentParser(
        description="Prepare Amazon review data for classification",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Convert CSV to JSON
  python prepare_data.py -i amazon_reviews.csv -o reviews.json
  
  # Convert with limit
  python prepare_data.py -i reviews.csv -o sample.json --limit 100
  
  # Validate existing JSON
  python prepare_data.py --validate reviews.json
  
  # Preview file contents
  python prepare_data.py --preview reviews.csv
  
  # Convert JSON results to CSV (for Excel/Sheets)
  python prepare_data.py --to-csv enhanced_analysis.json -o results.csv
        """
    )
    
    parser.add_argument('-i', '--input', 
                        help='Input CSV file')
    parser.add_argument('-o', '--output',
                        help='Output file (JSON or CSV)')
    parser.add_argument('--limit', type=int,
                        help='Limit number of reviews to convert')
    parser.add_argument('--ground-truth', action='store_true',
                        help='Include ground truth sentiment based on rating')
    parser.add_argument('--validate',
                        help='Validate a JSON file format')
    parser.add_argument('--preview',
                        help='Preview contents of a file')
    parser.add_argument('--to-csv',
                        help='Convert JSON results to CSV')
    
    args = parser.parse_args()
    
    # Validate mode
    if args.validate:
        validate_json(args.validate)
        return 0
    
    # Preview mode
    if args.preview:
        show_sample(args.preview)
        return 0
    
    # JSON to CSV mode
    if args.to_csv:
        output = args.output or args.to_csv.replace('.json', '.csv')
        json_to_csv(args.to_csv, output)
        return 0
    
    # CSV to JSON convert mode
    if not args.input or not args.output:
        parser.print_help()
        print("\n❌ Error: Both -i/--input and -o/--output are required for conversion")
        return 1
    
    try:
        convert_csv_to_json(
            args.input,
            args.output,
            limit=args.limit,
            include_ground_truth=args.ground_truth
        )
        return 0
    except Exception as e:
        print(f"❌ Error: {e}")
        return 1


if __name__ == "__main__":
    exit(main())
