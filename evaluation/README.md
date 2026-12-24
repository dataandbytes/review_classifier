# Evaluation

Compares rules, LLM and hybrid on the same reviews, using one LLM answer per review.

**Amazon Nova: not evaluated yet.** The project now uses Nova 2 Lite. The result below is from an earlier build with Qwen3 14B, and is kept as the baseline to beat.

**Human labels: not collected yet.** The only result so far, [report_intended_labels.md](report_intended_labels.md), scores the systems against the labels intended by the author of the synthetic reviews. One AI assistant wrote the reviews, their labels and the rules. Do not quote these numbers as real-world accuracy.

## What the first run suggests

Qwen3 14B, 100 synthetic reviews, one run.

- **Hybrid adds almost nothing here.** The rules changed 1 of 100 LLM answers. They found none of the 5 Critical cases the LLM missed.
- **The rules do not generalise.** They were written after reviews 1–50 and before 51–100. Their issue type accuracy was 86% on the first half and 26% on the second.
- **The LLM is not safe unsupervised.** It rated 11 of 16 Critical cases as Critical. The misses include exposed wiring and a fryer that turned itself on.
- **The LLM contradicts itself.** It flagged SYN-067 and SYN-087 as property damage but rated them only Major.
- **It confuses injury and hazard with property damage.** It caught all 8 real cases, with 5 false alarms.

The labelling guide counts near misses as Critical. The LLM prompt does not say so, which may explain some of the missed Critical cases. Neither the prompt nor the rules were changed after seeing these results.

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
python evaluate.py compare --profile quillmere_air_fryer --predictions evaluation/predictions_qwen3-14b.json --human labeling/labels_labeler_1.xlsx labeling/labels_labeler_2.xlsx --adjudicated labeling/adjudication.xlsx -o evaluation/report_human_labels.md
```

## Evaluate Nova

```bash
python classifier.py --profile quillmere_air_fryer -i samples/quillmere_air_fryer_reviews.csv -o evaluation/predictions_nova-2-lite.json
python evaluate.py compare --profile quillmere_air_fryer --predictions evaluation/predictions_nova-2-lite.json --intended samples/quillmere_air_fryer_reviews.csv -o evaluation/report_nova_intended_labels.md
```

The same two steps work for any other model. Changing the rules does not need a new LLM run, because `compare` applies the current rules to the saved answers.

Human labels on synthetic reviews remove the author's bias from the labels, but not from the reviews. A claim about real accuracy still needs real reviews.
