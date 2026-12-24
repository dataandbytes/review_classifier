# Evaluation

Compares rules, LLM and hybrid on the same reviews, using one LLM answer per review.

**Amazon Nova: not evaluated yet.** The project is built for Nova 2 Lite. The results below are from open models run locally on the same reviews, and are the baseline to beat. The original project used Mistral 7B, which has not been run on these reviews.

**Human labels: not collected yet.** The results score each system against the labels intended by the author of the synthetic reviews. One AI assistant wrote the reviews, their labels and the rules. Do not quote these numbers as real-world accuracy.

## Results

100 synthetic reviews, one run per model, with the same prompt and rules.

| | Rules | Gemma 4 E4B | Qwen3 14B |
|---|---|---|---|
| Issue type correct | 56% | 82% | 80% |
| Component correct | 61% | 75% | 78% |
| Severity correct | 36% | 90% | 85% |
| Critical cases rated Critical | 4 of 16 | 15 of 16 | 11 of 16 |
| False Critical alarms | 0 | 2 | 2 |
| Property damage caught | 6 of 8 | 8 of 8 | 8 of 8 |
| False property damage alarms | 0 | 4 | 5 |
| Reviews sent to a person, before the random sample | – | 31 | 30 |
| Critical cases sent to a person | – | 16 of 16 | 16 of 16 |

Full reports: [Gemma 4 E4B](report_gemma-4-e4b_intended_labels.md), [Qwen3 14B](report_qwen3-14b_intended_labels.md). Gemma ran as a 4-bit file. The exact file and settings are in the `metadata` of [its predictions](predictions_gemma-4-e4b.json).

## What this suggests

- **Gemma may be the safer of the two, but the test is small.** The accuracy differences are within the margin of error. The gap in Critical cases is 4 reviews.
- **Hybrid adds almost nothing here.** The rules changed 4 of Gemma's answers and 1 of Qwen3's, and found none of the Critical cases that either model missed.
- **The rules do not generalise.** They were written after reviews 1–50 and before 51–100. Their issue type accuracy was 86% on the first half and 26% on the second.
- **Neither model is safe unsupervised.** Both rated SYN-064 only Major.
- **Both raise false property damage alarms.**

The labelling guide counts near misses as Critical. The LLM prompt does not say so, which may explain some of the missed Critical cases. Neither the prompt nor the rules were changed after seeing the results of either run.

## Label with two people

```bash
# 1. Make one workbook each. The order differs, and no model output or intended label is shown.
python evaluate.py sheets --profile quillmere_air_fryer -i samples/quillmere_air_fryer_reviews.csv --labelers labeler_1 labeler_2

# 2. Each person reads the Guide sheet and fills in the yellow columns alone.
#    They must not open the sample CSV, which contains the intended labels.

# 3. Measure agreement and list the disagreements.
python evaluate.py agree --profile quillmere_air_fryer labeling/labels_labeler_1.xlsx labeling/labels_labeler_2.xlsx

# 4. Settle the blank cells in labeling/adjudication.xlsx together, then compare.
#    Leave out --adjudicated if there were no disagreements.
python evaluate.py compare --profile quillmere_air_fryer --predictions evaluation/predictions_gemma-4-e4b.json --human labeling/labels_labeler_1.xlsx labeling/labels_labeler_2.xlsx --adjudicated labeling/adjudication.xlsx -o evaluation/report_human_labels.md
```

## Evaluate Nova

```bash
python classifier.py --profile quillmere_air_fryer -i samples/quillmere_air_fryer_reviews.csv -o evaluation/predictions_nova-2-lite.json
python evaluate.py compare --profile quillmere_air_fryer --predictions evaluation/predictions_nova-2-lite.json --intended samples/quillmere_air_fryer_reviews.csv -o evaluation/report_nova_intended_labels.md
```

The same two steps work for any other model. Changing the rules does not need a new LLM run, because `compare` applies the current rules to the saved answers.

Human labels on synthetic reviews remove the author's bias from the labels, but not from the reviews. A claim about real accuracy still needs real reviews.
