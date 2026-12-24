# Model card: review defect classifier

Synthetic replica of a real enterprise project. All companies, reviews and labels in this repository are invented.

| | |
|---|---|
| **Status** | Prototype. Not approved for production |
| **Business owner** | _To be assigned_ |
| **Technical owner** | _To be assigned_ |
| **Risk rating** | Proposed: **high**, because a missed safety case could leave a hazard uninvestigated. _To be confirmed by the owner_ |
| **Approved by, date** | _Not yet approved_ |
| **Next review** | _To be set_ |

## The system

- **Model:** Amazon Nova 2 Lite on Amazon Bedrock, through the US inference profile `us.amazon.nova-2-lite-v1:0`.
- **Around it:** redaction of patterned personal data, a strict output schema, keyword rules, human review and an audit log.
- **Input:** review title, text, star rating and date.
- **Output:** category, issue type, component, root cause, severity, sentiment and a property damage flag.

## Use

**Intended:** help a product quality or safety team find and sort defect reports in customer reviews, with a person checking the risky ones.

**Not for:**

- deciding on a recall, refund, insurance claim or legal position without a person
- judging or profiling individual reviewers
- medical, legal or regulatory reporting
- languages other than English, or products without their own profile, until they are tested

## Evidence

**Nova 2 Lite has not been evaluated yet.** Run it and complete this section before anyone relies on it.

A different model, Gemma 4 E4B, was run on 100 synthetic reviews and scored against their author's intended labels:

| | Rules | LLM | Hybrid |
|---|---|---|---|
| Issue type correct | 56% | 82% | 82% |
| Severity correct | 36% | 90% | 90% |
| Critical cases rated Critical | 4 of 16 | 15 of 16 | 15 of 16 |

These figures say nothing about Nova or about real reviews. See [evaluation/README.md](evaluation/README.md).

## Human oversight

A person must check every result that is Critical, flags property damage, has a 1-star rating, or could not be classified by the model. A random 10% of the rest is also checked, to measure what the policy misses.

On the Gemma results, the first four conditions sent 31 of 100 reviews to a person and included all 16 Critical cases. Rating a review Critical was not enough alone: that would have missed 1, and 5 with Qwen3 14B. The policy was chosen using the Qwen3 results on those same 100 reviews, so expect it to do worse on new ones. It would miss a hazard in a 2-star review that the model underrates, except by random sample.

Until a person decides, a result is marked `pending`. Overrides need a reason.

## Data and privacy

- Review text is sent to Amazon Bedrock. The US profile processes it in US regions. A `global.` model ID may route it anywhere.
- Emails, phone numbers, card and US social security numbers, order IDs, street addresses, handles and long numbers are redacted before the model, the output or the queue sees them. **Names and unusual formats are not detected.**
- The results file and the review queue hold redacted review text. `review_queue.py purge` clears the queue. Results files must be deleted separately. The service erases finished jobs after 90 days by default, and one review on request. The right period needs a decision.
- Review IDs are kept, and may identify a reviewer on the original site.
- Confirm Bedrock's data terms, and your own invocation logging settings, with your privacy team before using real reviews.

## Traceability

Each run records the model ID, region, prompt, profile, policy and code hashes, Git commit, input file hash and token counts. Each result has the AWS request ID. Nova is a managed service, so there is no model file to fingerprint: AWS could change its behaviour behind the same ID.

## Known risks

| Risk | Current control | What is left |
|---|---|---|
| Missed safety case | Review policy, random sample | Depends on people clearing the queue |
| Prompt injection in a review | Forced schema, 1-star rule, sample | An attacker can still choose valid but wrong labels |
| Personal data leaving the company | Redaction by pattern | Names, unusual formats |
| Service outage | `fallback` and `failed` status, all sent to review | The command line does not rerun. The service retries for about three hours first |
| Altered audit log | Hash chain, `verify --expect` | Someone with file or database owner access could rebuild it, unless a hash is kept elsewhere. The service's own account cannot |
| Reviewer identity | Single sign-on in the service, operating system user name on the command line | The command line login is not verified. Not tested with a real sign-in provider |
| Model retirement or change | Model ID recorded | AWS states no end of life before 2 December 2026, which has passed. Check the lifecycle page |

## Changes and monitoring

Before changing the model, prompt, rules or policy: rerun `evaluate.py compare`, compare it with the last report, update this card and have the owner approve it. This is a process, not something the code enforces.

`review_queue.py stats` shows the backlog, LLM failures and how often people override results. Agree thresholds and who acts on them before go-live.

## NIST AI RMF

| Function | Here | Missing |
|---|---|---|
| Govern | This card, audit log | Named owners, approval |
| Map | Intended use, risks | Review with affected teams |
| Measure | `evaluate.py` | Nova results, human labels, real reviews |
| Manage | Review queue, override statistics | Connected alerts (rules are in `deploy/alerts.yml`), incident process, enforced release gate |

This is a self-assessment, not a statement of compliance.
