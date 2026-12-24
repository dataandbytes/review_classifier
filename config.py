# config.py
# Amazon Review Sentiment Classifier Configuration

# =============================================================================
# ENHANCED TAXONOMY CONFIGURATION
# =============================================================================

# Primary Categories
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

# Issue Types (what kind of problem)
ISSUE_TYPES = [
    "Leak",
    "Crack/Break",
    "Clog/Blockage",
    "Pressure Issue",
    "Fit/Compatibility",
    "Wear/Degradation",
    "Assembly Difficulty",
    "Missing/Wrong Part",
    "Quality Concern",
    "No Issue"
]

# Components (what part is affected)
COMPONENTS = [
    "O-Ring/Seal",
    "Filter/Cartridge",
    "Housing/Canister",
    "Faucet/Spout",
    "Connection/Fitting",
    "Tubing/Hose",
    "Valve",
    "Mounting/Bracket",
    "System/Unit",
    "Instructions/Manual"
]

# Root Causes
ROOT_CAUSES = [
    "Manufacturing Defect",
    "Material Failure",
    "Design Problem",
    "Normal Wear",
    "Installation Error",
    "Compatibility Issue",
    "Unknown"
]

# Severity Levels
SEVERITY_LEVELS = ["Critical", "Major", "Minor", "None"]

# Legacy taxonomy for backward compatibility
TAXONOMY = {
    "Product Defect": ISSUE_TYPES[:5],
    "Performance Issue": ["Works Great", "Not As Expected", "Stopped Working", "Intermittent Issues"],
    "Installation Problem": ["Easy Install", "Difficult Install", "Missing Parts", "Instructions Unclear"],
    "Design Flaw": ["Well Designed", "Poor Design", "Usability Issue", "Inconvenient"],
    "Value Assessment": ["Great Value", "Overpriced", "Worth It", "Not Worth It"],
    "Customer Service": ["Helpful Support", "Poor Support", "No Response", "Warranty Issues"],
    "Positive Experience": ["Excellent", "Recommended", "Satisfied", "No Issues"]
}

SENTIMENTS = ["Positive", "Neutral", "Negative"]

ASPECTS = [
    "Product",
    "Seller",
    "Delivery",
    "Price",
    "Service",
    "Comparison"
]

# =============================================================================
# MODEL CONFIGURATION
# =============================================================================

# OLLAMA_MODEL = "mistral:7b-instruct"
OLLAMA_MODEL = "phi4:latest"
OLLAMA_URL = "http://localhost:11434"
REQUEST_TIMEOUT = 120  # seconds

# =============================================================================
# CLASSIFICATION PROMPTS
# =============================================================================

SYSTEM_PROMPT = """You are an expert Amazon product review analyst. Your task is to perform detailed issue analysis on customer reviews, identifying specific problems, affected components, and root causes.

Be precise and specific. Instead of generic categories, identify the exact issue type, which component is affected, and what caused the problem."""

CLASSIFICATION_PROMPT = """Analyze this Amazon product review and provide detailed issue classification.

## Review Information
- **Title**: {title}
- **Review Text**: {text}
- **Star Rating**: {rating}
- **Date**: {date}

## Classification Task

Identify the following:

1. **Primary Category** (choose ONE):
   - Product Defect: Physical defects, manufacturing issues
   - Performance Issue: Functional problems
   - Design Flaw: Inherent design problems
   - Installation Problem: Setup/installation issues
   - Maintenance Issue: Upkeep/replacement problems
   - Customer Service: Support/warranty issues
   - Value Assessment: Price/worth feedback
   - Positive Experience: Satisfaction/praise

2. **Issue Type** (what kind of problem):
   - Leak, Crack/Break, Clog/Blockage, Pressure Issue
   - Fit/Compatibility, Wear/Degradation, Assembly Difficulty
   - Missing/Wrong Part, Quality Concern, No Issue

3. **Component Affected** (what part has the issue):
   - O-Ring/Seal, Filter/Cartridge, Housing/Canister
   - Faucet/Spout, Connection/Fitting, Tubing/Hose
   - Valve, Mounting/Bracket, System/Unit, Instructions/Manual

4. **Root Cause** (why did it happen):
   - Manufacturing Defect, Material Failure, Design Problem
   - Normal Wear, Installation Error, Compatibility Issue, Unknown

5. **Severity**:
   - Critical: Property damage, flooding, major loss
   - Major: Product failure, unusable
   - Minor: Annoyance, inconvenience
   - None: No issues

6. **Sentiment**: Positive, Neutral, or Negative

## Response Format

Respond ONLY with valid JSON:
{{
    "primary_category": "category name",
    "issue_type": "specific issue",
    "component": "affected component",
    "root_cause": "cause of issue",
    "severity": "Critical|Major|Minor|None",
    "sentiment": "Positive|Neutral|Negative",
    "has_property_damage": true/false,
    "confidence": 0.0-1.0,
    "reasoning": "Brief explanation"
}}
"""

# =============================================================================
# RATING TO SENTIMENT MAPPING (for validation/comparison)
# =============================================================================

RATING_SENTIMENT_MAP = {
    1.0: "Negative",
    2.0: "Negative",
    3.0: "Neutral",
    4.0: "Positive",
    5.0: "Positive"
}

# =============================================================================
# DATABASE CONFIGURATION
# =============================================================================

DATABASE_URL = "sqlite:///amazon_reviews.db"
# For PostgreSQL: "postgresql://user:password@localhost/amazon_reviews"

# =============================================================================
# WEB APP CONFIGURATION
# =============================================================================

FLASK_HOST = "0.0.0.0"
FLASK_PORT = 5000
FLASK_DEBUG = True

# Pagination
ITEMS_PER_PAGE = 50

# =============================================================================
# FINE-TUNING CONFIGURATION
# =============================================================================

FINETUNE_CONFIG = {
    "model_name": "microsoft/deberta-v3-base",
    "max_length": 512,
    "batch_size": 8,
    "epochs": 5,
    "learning_rate": 2e-5,
    "warmup_ratio": 0.1,
    "weight_decay": 0.01,
    "output_dir": "./finetuned_model"
}

# =============================================================================
# HELPER FUNCTIONS
# =============================================================================

def get_category_list():
    """Return formatted list of categories for prompt."""
    return "\n".join([f"   - {cat}: {desc}" for cat, desc in PRIMARY_CATEGORIES.items()])


def get_issue_types():
    """Return list of issue types."""
    return ISSUE_TYPES


def get_components():
    """Return list of components."""
    return COMPONENTS


def get_root_causes():
    """Return list of root causes."""
    return ROOT_CAUSES


def get_subcategory_info():
    """Return formatted category->subcategory mapping for prompt (legacy)."""
    lines = []
    for cat, subcats in TAXONOMY.items():
        subcats_str = ", ".join(subcats)
        lines.append(f"   - If {cat}: {subcats_str}")
    return "\n".join(lines)


def get_all_subcategories():
    """Return flat list of all subcategories."""
    all_subcats = []
    for subcats in TAXONOMY.values():
        all_subcats.extend(subcats)
    return all_subcats


def parse_rating(rating_str):
    """Parse Amazon rating string to float."""
    # Handle "5.0 out of 5 stars" format
    if isinstance(rating_str, str):
        try:
            return float(rating_str.split()[0])
        except (ValueError, IndexError):
            return None
    return float(rating_str)


def parse_date(date_str):
    """Parse Amazon date string to ISO format."""
    import re
    from datetime import datetime
    
    # Handle "Reviewed in the United States on September 10, 2025" format
    if isinstance(date_str, str):
        match = re.search(r'(\w+ \d+, \d+)', date_str)
        if match:
            try:
                dt = datetime.strptime(match.group(1), "%B %d, %Y")
                return dt.strftime("%Y-%m-%d")
            except ValueError:
                pass
    return date_str


# =============================================================================
# VALIDATION
# =============================================================================

def validate_classification(result):
    """Validate classification result against enhanced taxonomy."""
    errors = []
    
    # Check primary category
    if result.get("primary_category") and result.get("primary_category") not in PRIMARY_CATEGORIES:
        errors.append(f"Invalid primary_category: {result.get('primary_category')}")
    
    # Check issue type
    if result.get("issue_type") and result.get("issue_type") not in ISSUE_TYPES:
        errors.append(f"Invalid issue_type: {result.get('issue_type')}")
    
    # Check component
    if result.get("component") and result.get("component") not in COMPONENTS:
        errors.append(f"Invalid component: {result.get('component')}")
    
    # Check root cause
    if result.get("root_cause") and result.get("root_cause") not in ROOT_CAUSES:
        errors.append(f"Invalid root_cause: {result.get('root_cause')}")
    
    # Check severity
    if result.get("severity") and result.get("severity") not in SEVERITY_LEVELS:
        errors.append(f"Invalid severity: {result.get('severity')}")
    
    # Check sentiment
    if result.get("sentiment") not in SENTIMENTS:
        errors.append(f"Invalid sentiment: {result.get('sentiment')}")
    
    return errors


# Print taxonomy summary when run directly
if __name__ == "__main__":
    print("=" * 60)
    print("AMAZON REVIEW CLASSIFIER - TAXONOMY")
    print("=" * 60)
    
    print("\n📁 CATEGORIES & SUBCATEGORIES:")
    for cat, subcats in TAXONOMY.items():
        print(f"\n  {cat}:")
        for subcat in subcats:
            print(f"    • {subcat}")
    
    print(f"\n📊 SENTIMENTS: {', '.join(SENTIMENTS)}")
    print(f"\n🏷️  ASPECTS: {', '.join(ASPECTS)}")
    
    total_subcats = sum(len(s) for s in TAXONOMY.values())
    print(f"\n📈 STATS:")
    print(f"   • {len(TAXONOMY)} categories")
    print(f"   • {total_subcats} subcategories")
    print(f"   • {len(SENTIMENTS)} sentiment labels")
    print(f"   • {len(ASPECTS)} aspect labels")
