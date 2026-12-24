#!/usr/bin/env python3
"""
Review Data Preparation
Converts review CSV exports to standardized JSON format for classification
"""

import json
import argparse
from pathlib import Path
from datetime import datetime
import pandas as pd

from config import RATING_SENTIMENT_MAP
from reviews import load_reviews, use_utf8_output


def convert_csv_to_json(
    input_path: str,
    output_path: str,
    limit: int = None,
    include_rating_sentiment: bool = False
) -> dict:
    """Convert a review CSV to standardized JSON format."""
    reviews, skipped = load_reviews(input_path)
    if limit is not None:
        reviews = reviews[:limit]
        print(f"  Limited to {len(reviews)} reviews")

    if include_rating_sentiment:
        # What the stars imply. This is a proxy, not a human label.
        for review in reviews:
            review['rating_sentiment'] = RATING_SENTIMENT_MAP.get(review['rating'])

    # Build output structure
    output = {
        'metadata': {
            'source_file': Path(input_path).name,
            'generated_at': datetime.now().isoformat(),
            'total_reviews': len(reviews),
            'skipped_rows': skipped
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
    """Check that the classifier can load a file."""
    try:
        load_reviews(input_path)
        return True
    except (OSError, ValueError) as e:
        print(f"❌ {e}")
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
        with open(input_path, encoding='utf-8-sig') as f:
            data = json.load(f)
        
        reviews = data if isinstance(data, list) else data.get('reviews', data.get('results', [data]))
        print(f"\n📄 JSON Preview ({len(reviews)} reviews):")
        
        if isinstance(data, dict) and 'metadata' in data:
            print(f"   Metadata: {data['metadata']}")
        
        print("\n   Sample reviews:")
        for i, review in enumerate(reviews[:n]):
            print(f"\n   [{i}]")
            for key, val in review.items():
                val_str = str(val)[:80]
                print(f"      {key}: {val_str}{'...' if len(str(val)) > 80 else ''}")


def json_to_csv(input_path: str, output_path: str):
    """Convert JSON analysis results to CSV for easy readability."""
    with open(input_path, encoding='utf-8-sig') as f:
        data = json.load(f)
    
    # Get results array
    if isinstance(data, list):
        records = data
    elif 'results' in data:
        records = data['results']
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
                flat[key] = ' | '.join(
                    json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else str(v) for v in value)
            elif isinstance(value, dict):
                for k2, v2 in value.items():
                    flat[f"{key}_{k2}"] = v2
            else:
                flat[key] = value
        flat_records.append(flat)
    
    df = pd.DataFrame(flat_records)
    
    # Reorder columns for readability
    priority_cols = [
        'review_id', 'status', 'error', 'title', 'rating', 'date',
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
    df.to_csv(output_path, index=False, encoding='utf-8-sig')
    
    print(f"✓ Converted {len(flat_records)} records to {output_path}")
    print(f"  Columns ({len(cols)}): {', '.join(cols[:6])}...")
    
    return df


def main():
    use_utf8_output()
    parser = argparse.ArgumentParser(
        description="Prepare review data for classification",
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
    parser.add_argument('--rating-sentiment', action='store_true',
                        help='Add the sentiment implied by the star rating (a proxy, not a label)')
    parser.add_argument('--validate',
                        help='Validate a JSON file format')
    parser.add_argument('--preview',
                        help='Preview contents of a file')
    parser.add_argument('--to-csv',
                        help='Convert JSON results to CSV')
    
    args = parser.parse_args()
    
    # Validate mode
    if args.validate:
        return 0 if validate_json(args.validate) else 1
    
    # Preview mode
    if args.preview:
        show_sample(args.preview)
        return 0
    
    # JSON to CSV mode
    if args.to_csv:
        output = args.output or str(Path(args.to_csv).with_suffix('.csv'))
        return 1 if json_to_csv(args.to_csv, output) is None else 0
    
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
            include_rating_sentiment=args.rating_sentiment
        )
        return 0
    except Exception as e:
        print(f"❌ Error: {e}")
        return 1


if __name__ == "__main__":
    exit(main())
