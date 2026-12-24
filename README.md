# Review defect classifier

Turns product reviews into structured defect signals: what broke, which part, how severe it was, and whether property was damaged. It runs on your own machine with a local LLM through [Ollama](https://ollama.com), cross-checked by keyword rules.

**Status: prototype.** It is a set of command-line scripts. Its accuracy on real reviews has not been measured, so do not use the output for safety decisions without human review.

## How it works

1. `reviews.py` loads a CSV or JSON file into one consistent shape.
2. The rules in a product profile score the text. Simple negation such as "never leaked" is handled.
3. The LLM classifies the review. Its output must match a strict JSON schema. Invalid output is retried once, then rejected. It is never repaired or guessed.
4. In hybrid mode, the rules can override the LLM in a few cases, such as when they find property damage. Every override is recorded with the LLM's original answer.

## Setup

Needs Python 3.11 or later, and Ollama 0.5 or later for schema-constrained output.

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # macOS or Linux
pip install -r requirements.txt

ollama serve                    # in a separate terminal
ollama pull phi4
```

## Try it

The repository includes 100 synthetic reviews for **Quillmere Kitchen**, an invented air fryer company. See [samples/README.md](samples/README.md).

```bash
# Rules only, no model needed
python analyzer_enhanced.py --profile quillmere_air_fryer -i samples/quillmere_air_fryer_reviews.csv

# LLM and rules
python classifier.py --profile quillmere_air_fryer -i samples/quillmere_air_fryer_reviews.csv -o results.json --summary

# Results as CSV
python prepare_data.py --to-csv results.json -o results.csv
```

| `classifier.py` option | Effect |
|---|---|
| `--profile NAME` | Product profile, or a path to a `.toml` file (default `water_filter`) |
| `--model NAME` | Any installed Ollama model (default `phi4:latest`) |
| `--no-hybrid` | LLM only: no overrides and no fallback |
| `--limit N` | Process the first N reviews |
| `--summary` | Print result distributions |

The environment variables `OLLAMA_MODEL` and `OLLAMA_URL` change the defaults. Review text is sent to whatever `OLLAMA_URL` points to.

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

## Add a product

Copy a file in `profiles/` and edit its issue types, components, keywords and patterns. The prompt, the output schema and the rules all follow the profile. No code changes are needed.

## Evaluation

`evaluate.py` makes blind labelling workbooks for two people, measures their agreement, and compares rules, LLM and hybrid. See [evaluation/README.md](evaluation/README.md) for the steps, the first results and why they are not proof of accuracy.

## Known limits

- **Accuracy on real reviews is unknown.** So far it has only been scored on synthetic reviews against their author's labels. Agreement with star ratings is not accuracy, because the model sees the rating.
- **The rules are crude.** They miss sarcasm and unusual wording, and words such as "fit" or "slow" can trigger an issue in a positive review. In hybrid mode, enough keyword hits can override a correct "No Issue" from the LLM: "I expected cheap plastic but it is solid" does. In the one synthetic test so far, hybrid mode did no better than the LLM alone.
- **Critical cases are missed.** In that test the LLM rated 11 of 16 Critical cases as Critical.
- **Results can vary between runs.** The same model can label the same review differently.
- **One main issue per review.** The other faults in a review are not reported by the classifier.
- **Prompt injection is not fully prevented.** The schema limits what a malicious review can change to valid labels, but it could still pick the wrong ones.
- **No PII redaction.** Full review text is copied into the output.
- **CSV output is not hardened against spreadsheet formulas.** Take care opening untrusted reviews in Excel.
- **Reviews are processed one at a time, and results are saved at the end.** An interrupted run loses its progress.
- There is no web app, API, database, access control or audit log.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests replace the LLM with a fake, so they need neither Ollama nor a GPU. They check behaviour, not classification quality.

To change a dependency, edit the `.in` file and regenerate both lock files:

```bash
uv pip compile --universal --python-version 3.11 requirements.in -o requirements.txt
uv pip compile --universal --python-version 3.11 -c requirements.txt requirements-dev.in -o requirements-dev.txt
```

## Data and licence

Real review files are excluded from Git because their source and usage rights have not been confirmed. No licence file has been added yet.
