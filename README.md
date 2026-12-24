# Review defect classifier

[![CI](https://github.com/dataandbytes/review_classifier/actions/workflows/ci.yml/badge.svg)](https://github.com/dataandbytes/review_classifier/actions/workflows/ci.yml)

Finds product defects and safety hazards in customer reviews. An AI model labels each review, keyword rules cross-check it, and a person decides the risky ones, with every decision recorded.

![The review page. A customer review tries to instruct the AI to ignore its rules. The labels, the reason it was sent to a person and the model's explanation are shown.](docs/review-page.png)

*This review tries to give the AI instructions. It still goes to a person.*

> **This is a synthetic replica of a real enterprise project.** The company, reviews and labels are invented. It is a working prototype, not a production system: it has run on one machine, never on AWS, and **Amazon Nova has not been evaluated on this task yet**.

## The problem

A maker of kitchen appliances gets thousands of reviews. A few describe a fire, a shock or a flooded kitchen, and those need action today. Reading everything is slow, keyword search misses unusual wording, and an AI model alone misses some hazards and cannot be held to account.

This project uses the AI for volume and people for judgement, and keeps the evidence for both.

## See it working

You need Docker and Python. No AWS account is needed.

```bash
docker build -t review-defects:local .
python deploy/make_env.py
docker compose -f deploy/compose.yaml -f deploy/compose.demo.yaml up -d --wait
docker compose -f deploy/compose.yaml -f deploy/compose.demo.yaml exec stubs python /dev-tools/demo.py
```

The last command sends 100 synthetic reviews and checks the access rules, retries, erasure and audit log. Then open http://127.0.0.1:18080, choose **raj**, and review the cases yourself.

The demo replays answers recorded from Gemma 4 E4B, a small open model, in place of Amazon Bedrock. A stand-in also replaces the company sign-in. To remove the demo and its data, run the same `docker compose` command with `down -v`. If something fails, see [deploy/README.md](deploy/README.md).

## How it works

```mermaid
flowchart LR
  client[Client system] -->|reviews| api[API<br>redacts personal data]
  api --> db[(PostgreSQL<br>jobs, queue, audit log)]
  db <--> worker[Workers<br>AI and rules]
  worker <-->|redacted text| nova[Amazon Nova<br>on Bedrock]
  person[Reviewer] -->|decides| page[Review page]
  page --> api
```

1. **Redact.** Emails, phone numbers and other patterned personal data are removed before anything is stored or sent.
2. **Classify.** The model must answer in a strict format. An invalid answer is retried once, then rejected, never guessed.
3. **Cross-check.** Keyword rules can override the model in a few cases, and each override is recorded.
4. **Route.** Critical, property damage, 1-star and failed results go to a person, with a random 10% of the rest.
5. **Decide.** A reviewer confirms or corrects the labels. Corrections need a reason.

## Built for enterprise use

| Concern | What is here |
|---|---|
| Access | Single sign-on (OpenID Connect) with submitter, reviewer, auditor and admin roles. Submitters see only their own jobs |
| Audit | Append-only, hash-chained log. The service's database account cannot change or delete entries |
| Privacy | Redaction first, erasure of one review on request, automatic retention, no review text in logs |
| Traceability | Each result records its model, prompt, rules and code versions |
| Failure | Bedrock outages are retried for about three hours. A crashed worker's review is picked up again, and finished work is never repeated |
| Operations | Health checks, Prometheus metrics, alert rules, JSON logs |
| Containers | Non-root, read-only file system, dependencies locked by hash |
| Governance | [Model card](MODEL_CARD.md) with intended use, risks and open approvals |

## Results so far

100 synthetic reviews on **Gemma 4 E4B, not Nova**, scored against labels intended by their author:

| | Rules only | AI only | AI and rules |
|---|---|---|---|
| Issue type correct | 56% | 82% | 82% |
| Severity correct | 36% | 90% | 90% |
| Critical cases rated Critical | 4 of 16 | 15 of 16 | 15 of 16 |

- **People are still needed.** Gemma missed 1 of 16 Critical cases, and an earlier run on Qwen3 14B missed 5. The review policy sent all 16 to a person both times, with about 15 others. It was chosen using these same reviews, so expect it to do worse on new ones.
- **The rules added almost nothing to the AI's answers.** They remain as a fallback when the AI is unavailable.
- **This is not evidence of real accuracy.** One AI assistant wrote the reviews, the labels and the rules. Two people still need to label the reviews, and real reviews are needed after that. See [evaluation/README.md](evaluation/README.md).

## Before production

- **Evaluate Nova**, first on the synthetic reviews, then on real ones labelled by two people.
- **Run it on AWS with your sign-in provider.** The [Bedrock policy](infra/bedrock-policy.json) is untested.
- **Add** backups, high availability, a load test, rate limits and database migrations.
- **Agree** the owners, the approver, the retention period and the alert thresholds.

Known weaknesses:

- Names and unusual formats are not redacted.
- A malicious review can still push the model towards wrong but valid labels.
- The model can label the same review differently on another run.
- Only the main issue in each review is reported.
- The rules miss sarcasm, and can be triggered by ordinary words such as "fit".

## Find your way around

| Path | What it is |
|---|---|
| [deploy/](deploy/README.md) | Running the service: settings, API, roles, failure behaviour |
| [docs/command-line.md](docs/command-line.md) | Using the classifier on files, without the service |
| [evaluation/](evaluation/README.md) | Labelling with two people, comparing models, results |
| [MODEL_CARD.md](MODEL_CARD.md) | Intended use, risks, oversight |
| `classifier.py`, `analyzer_enhanced.py`, `privacy.py`, `governance.py` | AI, rules, redaction, audit log and queue |
| `service/` | API, job queue, workers, sign-on, review page |
| `profiles/` | One file per product |
| `dev/` | Demo stand-ins and walkthrough |

To add a product, copy a file in `profiles/` and edit its issues, parts, keywords and patterns. The prompt, the output format, the rules and the review page all follow it. The service needs a new image build to pick it up.

## Tests and dependencies

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests replace Bedrock with a fake, so they need no AWS account and cost nothing. They check behaviour, not classification quality.

GitHub Actions runs all the tests against PostgreSQL on every push to `main` and every pull request. It also builds the container, runs the demo and scans the image for known vulnerabilities. The scan only reports: it does not fail the build yet.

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
