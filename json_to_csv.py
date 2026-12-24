import pandas as pd
import json

# Load JSON
with open('results.json', 'r') as f:
    data = json.load(f)

# If JSON is a list directly
if isinstance(data, list):
    df = pd.DataFrame(data)

# If JSON has nested structure like {"results": [...]}
elif 'results' in data:
    df = pd.DataFrame(data['results'])

# Save to CSV
df.to_csv('output_phi.csv', index=False)
print(f"Saved {len(df)} rows to output.csv")