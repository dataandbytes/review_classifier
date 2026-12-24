# Review defect classifier

Turns product reviews into structured defect signals: what broke, which part, how severe it was, and whether property was damaged. It uses Amazon Nova on Amazon Bedrock, cross-checked by keyword rules, and sends risky results to a person.

**This is a synthetic replica of a real enterprise project.** The company, reviews and labels in this repository are invented, so the whole workflow can be shown without exposing customer data.

**Status: prototype.** It runs as command-line scripts, or as a [service](deploy/README.md) with an API, PostgreSQL, background workers, single sign-on and monitoring. The service has only been tested on one machine, with stand-ins for Bedrock and the sign-in provider. Nova has not been evaluated on this task yet, and accuracy on real reviews has not been measured. See the [model card](MODEL_CARD.md) for intended use, risks and open items.

## How it works

1. `reviews.py` loads a CSV or JSON file, and `privacy.py` redacts emails, phone numbers and other patterned personal data. This happens before anything else sees the text.
2. The rules in a product profile score the text. Simple negation such as "never leaked" is handled.
3. Nova classifies the review through a forced tool call, and its answer must match a strict schema. An invalid answer is retried once, then rejected. It is never repaired or guessed.
4. In hybrid mode, the rules can override Nova in a few cases, such as when they find property damage. Every override is recorded with the original answer.
5. Risky results go to a human review queue, and the run is written to an audit log.

## Run it as a service

The demo needs Docker and Python, with no AWS account. See [deploy/README.md](deploy/README.md) for the four commands, the API, the roles and what is still missing. The rest of this page covers the command line.

## Setup

Needs Python 3.11 or later, and an AWS account with access to Amazon Nova 2 Lite.

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # macOS or Linux
pip install -r requirements.txt
```

Credentials and region come from your normal AWS configuration (`aws configure`, single sign-on or a role). Never put keys in this project. [infra/bedrock-policy.json](infra/bedrock-policy.json) is a starting point for a least-privilege policy: replace `ACCOUNT_ID`, and have it reviewed, because it has not been tested against a live account.

To use a Bedrock API key instead, set it as `AWS_BEARER_TOKEN_BEDROCK` in your shell, with `AWS_REGION`. The scripts do not read `.env` files.

| Error | Meaning |
|---|---|
| `Too many tokens per day` | The daily Bedrock token limit for your account and region. It covers all models. Wait, or ask AWS for an increase |
| `CERTIFICATE_VERIFY_FAILED` | Antivirus or a company proxy is inspecting HTTPS. Set `AWS_CA_BUNDLE` to a file with its root certificate. Do not turn verification off |

Bedrock charges per token. Each run records the tokens it used.

## Try it

The repository includes 100 synthetic reviews for **Quillmere Kitchen**, an invented air fryer company. See [samples/README.md](samples/README.md).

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
| `--profile NAME` | Product profile, or a path to a `.toml` file (default `water_filter`) |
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

## Add a product

Copy a file in `profiles/` and edit its issue types, components, keywords and patterns. The prompt, the output schema and the rules all follow the profile. No code changes are needed.

## Evaluation

`evaluate.py` makes blind labelling workbooks for two people, measures their agreement, and compares rules, LLM and hybrid. See [evaluation/README.md](evaluation/README.md) for the steps, the first results and why they are not proof of accuracy.

## Known limits

- **Nova's accuracy is unknown.** Only an earlier model has been scored, on synthetic reviews against their author's labels. Agreement with star ratings is not accuracy, because the model sees the rating.
- **The rules are crude.** They miss sarcasm and unusual wording, and words such as "fit" or "slow" can trigger an issue in a positive review. In hybrid mode, enough keyword hits can override a correct "No Issue" from the LLM: "I expected cheap plastic but it is solid" does. In the one synthetic test so far, run on an earlier model, hybrid mode did no better than the LLM alone.
- **Critical cases are missed.** In that test the LLM rated 11 of 16 Critical cases as Critical, which is why human review does not rely on severity alone.
- **Results can vary between runs.** The same model can label the same review differently.
- **One main issue per review.** The other faults in a review are not reported by the classifier.
- **Prompt injection is not fully prevented.** The schema limits what a malicious review can change to valid labels, but it could still pick the wrong ones.
- **Redaction is by pattern only.** Names and unusual formats are not detected.
- **On the command line, reviewers are identified by operating system user name**, not a verified login. The service uses single sign-on. The audit log detects tampering but cannot prevent it.
- **CSV output is not hardened against spreadsheet formulas.** Take care opening untrusted reviews in Excel.
- **On the command line, results are saved at the end.** An interrupted run loses its progress. The service saves each review as it finishes.
- The command line has no access control or enforced retention. The service has both, but no web page for reviewers.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests replace Bedrock with a fake, so they need no AWS account and cost nothing. They check behaviour, not classification quality.

The service tests are skipped unless `TEST_DATABASE_URL` points to a **throwaway** PostgreSQL. They erase everything in it:

```bash
docker run -d --rm --name review-defects-test-db -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:16-alpine
```

Then set `TEST_DATABASE_URL` to `postgresql+psycopg://postgres:test@127.0.0.1:55432/postgres`.

To change a dependency, edit the `.in` file and regenerate the lock files:

```bash
uv pip compile --universal --python-version 3.11 requirements.in -o requirements.txt
uv pip compile --universal --python-version 3.11 --generate-hashes -c requirements.txt requirements-service.in -o requirements-service.txt
uv pip compile --universal --python-version 3.11 -c requirements.txt requirements-dev.in -o requirements-dev.txt
```

## Data and licence

Real review files are excluded from Git because their source and usage rights have not been confirmed. No licence file has been added yet.
