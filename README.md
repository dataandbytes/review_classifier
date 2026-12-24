# Amazon Review Sentiment Classifier

Complete ML pipeline for classifying Amazon product reviews with category, subcategory, and sentiment analysis.

## Features

- **🤖 LLM Classification (Phase 1)**: Zero-shot classification using Mistral 7B via Ollama
- **🌐 Web Dashboard**: Flask-based UI for upload, classification, and analytics
- **🗄️ Database Storage**: SQLite/PostgreSQL support for storing results
- **⚡ Fine-tuning Pipeline (Phase 2)**: Train fast DeBERTa model on your labeled data (10x faster inference)
- **📊 Analytics**: Category distribution, sentiment trends, confidence metrics
- **🏷️ Training Data Management**: Verify LLM labels and export for fine-tuning

## Hardware Requirements

- **Minimum**: 8GB VRAM, 16GB RAM
- **Recommended**: 8GB+ VRAM, 32GB RAM, 8+ CPU cores
- Works great on your setup (24 cores, 8GB VRAM, 32GB RAM)

## Quick Start

### 1. Install Dependencies

```bash
# Core + Web UI
pip install -r requirements.txt

# Install Ollama
curl -fsSL https://ollama.ai/install.sh | sh
ollama pull mistral:7b-instruct
ollama serve  # Run in separate terminal
```

### 2. Prepare Your Data

```bash
# Convert Amazon reviews CSV to JSON format
python prepare_data.py -i amazon_reviews.csv -o reviews.json
python analyzer_enhanced.py -i amazon_reviews.csv -o reviews_1.json

```
python prepare_data.py --to-csv results.json -o llmoutput.csv

### 3. Run Web UI

```bash
python web_app.py --port 5000
# Open http://localhost:5000
```

### 4. Or Use CLI

```bash
# Batch classify
python classifier.py -i reviews.json -o results.json --evaluate

# Interactive mode
python inference.py --interactive
```

## Project Structure

```
amazon_review_classifier/
├── README.md                    # This file
├── requirements.txt             # Python dependencies
├── config.py                    # Taxonomy and settings
│
├── # Phase 1: LLM Classification
├── prepare_data.py              # CSV to JSON converter for Amazon data
├── classifier.py                # Core LLM classification logic
├── inference.py                 # Production inference script
│
├── # Web UI & Database
├── web_app.py                   # Flask web application
├── database.py                  # SQLite/PostgreSQL storage
├── templates/                   # HTML templates
│   ├── base.html
│   ├── index.html               # Dashboard
│   ├── classify.html            # Single classification
│   ├── batch.html               # Batch upload
│   ├── history.html             # Classification history
│   ├── analytics.html           # Analytics dashboard
│   └── training.html            # Training data management
│
├── # Phase 2: Fine-tuning
└── finetune.py                  # DeBERTa fine-tuning pipeline
```

## Taxonomy for Amazon Product Reviews

### Categories & Subcategories

| Category | Subcategories | Description |
|----------|---------------|-------------|
| **Product Quality** | Durability, Defective, Materials, Workmanship | Issues with physical product quality |
| **Performance** | Works Great, Not As Expected, Stopped Working, Intermittent Issues | How well the product functions |
| **Installation/Setup** | Easy Install, Difficult Install, Missing Parts, Instructions Unclear | Setup experience |
| **Usability** | Easy to Use, Complicated, Design Flaw, Inconvenient | Day-to-day use experience |
| **Value** | Great Value, Overpriced, Worth It, Not Worth It | Price-to-value assessment |
| **Customer Service** | Helpful Support, Poor Support, No Response, Warranty Issues | Post-purchase support experience |
| **Shipping/Packaging** | Fast Delivery, Delayed, Damaged Package, Wrong Item | Delivery experience |
| **Compatibility** | Perfect Fit, Doesn't Fit, Wrong Size, Incompatible | Product compatibility issues |
| **Safety** | Safety Concern, Leak/Flood Risk, Electrical Issue, Injury Risk | Safety-related concerns |
| **Longevity** | Long Lasting, Short Lifespan, Wear and Tear, Replacement Needed | Product lifespan |

### Sentiment Labels

| Sentiment | Rating Correlation | Indicators |
|-----------|-------------------|------------|
| **Positive** | 4-5 stars | Satisfaction, recommendation, praise |
| **Neutral** | 3 stars | Mixed feelings, balanced pros/cons |
| **Negative** | 1-2 stars | Complaints, frustration, warnings |

### Review Aspects (Multi-label)

Reviews can mention multiple aspects:

- **Product**: The physical item itself
- **Seller**: The vendor/retailer
- **Delivery**: Shipping and fulfillment
- **Price**: Cost and value
- **Service**: Customer support
- **Comparison**: vs. other products/brands

## Configuration

Edit `config.py` to customize the taxonomy:

```python
# config.py
TAXONOMY = {
    "Product Quality": [
        "Durability",
        "Defective", 
        "Materials",
        "Workmanship"
    ],
    "Performance": [
        "Works Great",
        "Not As Expected",
        "Stopped Working",
        "Intermittent Issues"
    ],
    "Installation/Setup": [
        "Easy Install",
        "Difficult Install",
        "Missing Parts",
        "Instructions Unclear"
    ],
    "Usability": [
        "Easy to Use",
        "Complicated",
        "Design Flaw",
        "Inconvenient"
    ],
    "Value": [
        "Great Value",
        "Overpriced",
        "Worth It",
        "Not Worth It"
    ],
    "Customer Service": [
        "Helpful Support",
        "Poor Support",
        "No Response",
        "Warranty Issues"
    ],
    "Shipping/Packaging": [
        "Fast Delivery",
        "Delayed",
        "Damaged Package",
        "Wrong Item"
    ],
    "Compatibility": [
        "Perfect Fit",
        "Doesn't Fit",
        "Wrong Size",
        "Incompatible"
    ],
    "Safety": [
        "Safety Concern",
        "Leak/Flood Risk",
        "Electrical Issue",
        "Injury Risk"
    ],
    "Longevity": [
        "Long Lasting",
        "Short Lifespan",
        "Wear and Tear",
        "Replacement Needed"
    ]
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

# Model settings
OLLAMA_MODEL = "mistral:7b-instruct"
OLLAMA_URL = "http://localhost:11434"

# Classification prompt template
CLASSIFICATION_PROMPT = """Analyze this Amazon product review and classify it.

Review Title: {title}
Review Text: {text}
Star Rating: {rating}

Classify into:
1. Category: {categories}
2. Subcategory: Based on category selection
3. Sentiment: Positive, Neutral, or Negative
4. Aspects mentioned: {aspects}

Respond in JSON format:
{{
    "category": "...",
    "subcategory": "...",
    "sentiment": "...",
    "aspects": ["...", "..."],
    "reasoning": "Brief explanation"
}}
"""
```

## Data Format

### Input Format (CSV)

```csv
date,rating,reviewId,text,title
"Reviewed in the United States on September 10, 2025",5.0 out of 5 stars,R29BS57LLDFJPG,"Great product, easy install!",Easy to install
```

### Output Format (JSON)

```json
{
    "id": "R29BS57LLDFJPG",
    "title": "Easy to install",
    "text": "Great product, easy install!",
    "rating": 5.0,
    "date": "2025-09-10",
    "predicted_category": "Installation/Setup",
    "predicted_category_confidence": 0.92,
    "predicted_subcategory": "Easy Install",
    "predicted_subcategory_confidence": 0.88,
    "predicted_sentiment": "Positive",
    "predicted_sentiment_confidence": 0.95,
    "predicted_aspects": ["Product"],
    "processing_time_seconds": 2.34
}
```

## Web UI

Start the web interface:

```bash
python web_app.py --port 5000 --debug
```

**Features:**
- 📝 **Classify**: Paste a review and get instant classification
- 📁 **Batch Upload**: Upload CSV files for bulk processing
- 📜 **History**: Browse and filter past classifications
- 📊 **Analytics**: View category distribution, sentiment trends, rating correlations
- 🏷️ **Training Data**: Review LLM labels, verify correctness, export for fine-tuning

## API Endpoints

```bash
# Single classification
curl -X POST http://localhost:5000/api/classify \
  -H "Content-Type: application/json" \
  -d '{"title": "Great product!", "text": "Easy to install and works perfectly.", "rating": 5.0}'

# Batch classification
curl -X POST http://localhost:5000/api/batch \
  -H "Content-Type: application/json" \
  -d '{"reviews": [{"id": "1", "title": "...", "text": "...", "rating": 5.0}]}'

# Get statistics
curl http://localhost:5000/api/stats

# Export training data
curl http://localhost:5000/api/export?verified=true > training_data.json

# Get category distribution
curl http://localhost:5000/api/analytics/categories

# Get sentiment by rating
curl http://localhost:5000/api/analytics/sentiment-rating
```

## Database

Classifications are automatically stored in SQLite (default) or PostgreSQL.

```bash
# Initialize database
python database.py init

# View statistics
python database.py stats

# Export training data
python database.py export --output training_data.json --verified-only

# Export by category
python database.py export --category "Safety" --output safety_reviews.json
```

## Phase 2: Fine-tuning

After collecting 500+ labeled samples, train a fast encoder model:

```bash
# Export training data from database
python database.py export --output training_data.json

# Train DeBERTa model (multi-task: category + sentiment)
python finetune.py train \
  --data training_data.json \
  --output finetuned_model \
  --epochs 5 \
  --batch-size 8

# Test fine-tuned model
python finetune.py test \
  --model-dir finetuned_model \
  --text "This product leaked and flooded my kitchen!"

# Compare speed: LLM vs Fine-tuned
python finetune.py compare \
  --model-dir finetuned_model \
  --data test_reviews.json
```

**Expected Results:**

| Model | Inference Time | Accuracy |
|-------|---------------|----------|
| Mistral 7B (LLM) | ~3-5 seconds | 85-90% |
| Fine-tuned DeBERTa | ~30-50 ms | 85-95% |
| **Speedup** | **~100x faster** | Same or better |

## Sample Classifications

Based on actual reviews from your dataset:

### Example 1: Safety Issue (Negative)
**Review**: "This will ruin your kitchen and life. Do you hate your kitchen? Your floors? If so, you're in luck, because you might just get to ditch all of those when this filter comes loose and floods your kitchen!"

**Classification**:
```json
{
    "category": "Safety",
    "subcategory": "Leak/Flood Risk",
    "sentiment": "Negative",
    "aspects": ["Product"],
    "reasoning": "Customer experienced flooding due to product failure, expressing strong dissatisfaction and warning others"
}
```

### Example 2: Easy Installation (Positive)
**Review**: "Easy install. Nice product. Nicely designed product."

**Classification**:
```json
{
    "category": "Installation/Setup",
    "subcategory": "Easy Install",
    "sentiment": "Positive",
    "aspects": ["Product"],
    "reasoning": "Customer praising ease of installation and overall product design"
}
```

### Example 3: Mixed Experience (Neutral)
**Review**: "The water tastes good, but every time I have to replace the filters I have trouble. It's fussy to seat it properly. I'd give it a 5 for water taste and 2 for ease of use."

**Classification**:
```json
{
    "category": "Usability",
    "subcategory": "Inconvenient",
    "sentiment": "Neutral",
    "aspects": ["Product"],
    "reasoning": "Mixed review highlighting good product performance but poor maintenance experience"
}
```

## Analytics Dashboard

The analytics page provides:

1. **Category Distribution**: Pie/bar chart of review categories
2. **Sentiment Trends**: Over time sentiment analysis
3. **Rating vs Sentiment**: Correlation between star ratings and predicted sentiment
4. **Top Issues**: Most common negative subcategories
5. **Word Clouds**: Key terms by category
6. **Confidence Metrics**: Model confidence distributions

## Troubleshooting

### "Cannot connect to Ollama"
```bash
ollama serve  # Make sure it's running
ollama list   # Check if model is downloaded
```

### Web UI won't start
```bash
pip install flask werkzeug pandas
```

### Fine-tuning out of memory
```bash
# Reduce batch size
python finetune.py train --batch-size 4 --max-length 256
```

### Low accuracy on specific categories
- Review misclassifications in the web UI
- Add more training examples for underperforming categories
- Adjust classification prompt in config.py
- Consider category merging if overlap is high

### CSV parsing issues
```bash
# Check encoding
file -i your_file.csv

# Convert if needed
iconv -f ISO-8859-1 -t UTF-8 your_file.csv > converted.csv
```

## Best Practices

1. **Start with LLM classification** to quickly label your dataset
2. **Review edge cases** manually in the training data UI
3. **Look for patterns** in misclassifications
4. **Balance your training data** across categories before fine-tuning
5. **Monitor confidence scores** - low confidence often indicates ambiguous reviews
6. **Consider multi-label** for reviews covering multiple issues

## Extending the Taxonomy

To add product-specific categories:

```python
# In config.py, add product-specific subcategories
PRODUCT_SPECIFIC = {
    "Water Filter": {
        "Flow Issues": ["Low Pressure", "No Flow", "Intermittent Flow"],
        "Filter Problems": ["Leak at Filter", "Hard to Replace", "Short Lifespan"],
        "Water Quality": ["Bad Taste", "Cloudy Water", "Contaminants"]
    }
}
```
# Convert CSV to JSON
python prepare_data.py -i amazon_reviews.csv -o reviews.json

# With ground truth labels (based on star rating)
python prepare_data.py -i reviews.csv -o reviews.json --ground-truth

# Preview file contents
python prepare_data.py --preview reviews.csv

# Validate JSON format
python prepare_data.py --validate reviews.json


## License

MIT
