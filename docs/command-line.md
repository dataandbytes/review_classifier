# Command line

The same classifier without the service: files in, files out, with a local SQLite audit log and review queue. Run the commands from the project folder.

## Set up

Needs Python 3.11 or later, and an AWS account with access to Amazon Nova 2 Lite.

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # macOS or Linux
pip install -r requirements.txt
```

Credentials and region come from your normal AWS configuration (`aws configure`, single sign-on or a role). Never put keys in this project. [infra/bedrock-policy.json](../infra/bedrock-policy.json) is a starting point for a least-privilege policy: replace `ACCOUNT_ID`, and have it reviewed, because it has not been tested against a live account.

To use a Bedrock API key instead, set it as `AWS_BEARER_TOKEN_BEDROCK` in your shell, with `AWS_REGION`. The scripts do not read `.env` files.

| Error | Meaning |
|---|---|
| `Too many tokens per day` | The daily Bedrock token limit for your account and region. It covers all models. Wait, or ask AWS for an increase |
| `CERTIFICATE_VERIFY_FAILED` | Antivirus or a company proxy is inspecting HTTPS. Set `AWS_CA_BUNDLE` to a file with its root certificate. Do not turn verification off |

Bedrock charges per token. Each run records the tokens it used.

## Try it

The repository includes 100 synthetic reviews for **Quillmere Kitchen**, an invented air fryer company. See [samples/README.md](../samples/README.md).

```bash
# Rules only, no AWS account needed
python analyzer_enhanced.py --profile quillmere_air_fryer -i samples/quillmere_air_fryer_reviews.csv

# Nova and rules
python classifier.py --profile quillmere_air_fryer -i samples/quillmere_air_fryer_reviews.csv -o results.json --summary

# Results as CSV
python prepare_data.py --to-csv results.json -o results.csv
```

| `classifier.py` option | Effect |
|---|---|
| `--profile NAME` | Product profile, or a path to a `.toml` file (default `quillmere_air_fryer`) |
| `--model ID` | Bedrock model or inference profile ID (default `us.amazon.nova-2-lite-v1:0`) |
| `--region NAME` | AWS region (default: from your AWS configuration) |
| `--db PATH` | Audit log and review queue (default `governance.db`) |
| `--no-hybrid` | LLM only: no overrides and no fallback |
| `--limit N` | Process the first N reviews |
| `--summary` | Print result distributions |

The environment variables `BEDROCK_MODEL_ID` and `GOVERNANCE_DB` change the defaults. Redacted review text is sent to Amazon Bedrock. The `us.` model ID keeps processing in US regions; a `global.` ID may not.

## Input

A CSV or JSON file with a review text column. Title, rating, date and ID are optional, and common column names are recognised. Any other column is ignored and never reaches the model.

## Output

Each result has a `status`. Check it before using the other fields.

| Status | Meaning |
|---|---|
| `ok` | The LLM returned valid output |
| `fallback` | The LLM failed, so the values come from the rules only. `error` says why |
| `failed` | No classification. The fields are empty and `error` says why |

`classifier.py` exits with 0 if every review is `ok`, 1 if it could not run, and 2 if it finished with any `fallback` or `failed` results.

Other fields worth knowing:

- `overrides`: each value the rules changed, with the LLM's answer and the reason.
- `rules_agree`: whether the rules found the same issue type as the LLM.
- `llm_confidence`: the model's own estimate. It is not calibrated, so do not treat it as a probability.
- `review_status` and `review_reasons`: whether a person must check the result, and why.
- `request_id`: the AWS request ID, for matching with AWS logs.

The file's `metadata` records the model, region, prompt, profile, policy and code versions behind the run.

## Human review

Results that are Critical, flag property damage, have a 1-star rating or could not be classified by the model go to a queue, with a random 10% of the rest.

```bash
python review_queue.py list
python review_queue.py show 1
python review_queue.py decide 1 --confirm
python review_queue.py decide 2 --set severity=Critical --reason "Exposed wiring"
python review_queue.py export results.json -o reviewed.json    # exits with 2 while any are pending
python review_queue.py stats
python review_queue.py verify                                  # checks the audit log
python review_queue.py purge --review-id SYN-001               # erasure request
```

`export` refuses a results file that was changed after its run. Keep the hash that `verify` prints somewhere else, and pass it to `--expect` later: that is how removed entries are detected.

## Limits of the command line

- Results are saved at the end, so an interrupted run loses its progress.
- Reviewers are identified by operating system user name, not a verified login.
- There is no access control or enforced retention.
- CSV output is not hardened against spreadsheet formulas. Take care opening untrusted reviews in Excel.
