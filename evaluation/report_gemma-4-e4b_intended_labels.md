# Rules, LLM and hybrid compared

- Date: 2026-12-24
- Reviews: 100
- Model: gemma-4-E4B-it (Q4_0)
- Profile: quillmere_air_fryer
- LLM failures: 0 (counted as wrong for the LLM)
- Reference: **intended labels written by the author of the synthetic reviews, not by people reading them.** This shows that the comparison works. It is not evidence of accuracy on real reviews.

## Accuracy

Brackets show the 95% interval. 'Most common' is the score for always guessing the most frequent label.

| Field | Most common | Rules | LLM | Hybrid |
|---|---|---|---|---|
| issue_type | 29% | 56% (46%–66%) | 82% (74%–89%) | 82% (74%–89%) |
| component | 41% | 61% (51%–70%) | 75% (66%–83%) | 77% (69%–85%) |
| severity | 33% | 36% (27%–45%) | 90% (84%–95%) | 90% (84%–95%) |
| has_property_damage | 92% | 98% (95%–100%) | 96% (92%–99%) | 96% (92%–99%) |

Macro-F1, which weights rare labels equally:

| Field | Rules | LLM | Hybrid |
|---|---|---|---|
| issue_type | 0.61 | 0.82 | 0.82 |
| component | 0.54 | 0.78 | 0.81 |
| severity | 0.31 | 0.90 | 0.90 |
| has_property_damage | 0.92 | 0.89 | 0.89 |

## Do the rules help the LLM?

| Field | Fixed by rules | Broken by rules | Change (95% interval) | Verdict |
|---|---|---|---|---|
| issue_type | 0 | 0 | +0 points (+0 to +0) | no clear difference |
| component | 3 | 1 | +2 points (-2 to +6) | no clear difference |
| severity | 0 | 0 | +0 points (+0 to +0) | no clear difference |
| has_property_damage | 0 | 0 | +0 points (+0 to +0) | no clear difference |

## Safety cases

| Case | System | Caught | Missed | False alarms |
|---|---|---|---|---|
| Critical severity | rules | 4 of 16 | SYN-007, SYN-022, SYN-050, SYN-052, SYN-055, SYN-064, SYN-067, SYN-070, SYN-073, SYN-083 … | 0 |
| Critical severity | llm | 15 of 16 | SYN-064 | 2 |
| Critical severity | hybrid | 15 of 16 | SYN-064 | 2 |
| Property damage | rules | 6 of 8 | SYN-087, SYN-097 | 0 |
| Property damage | llm | 8 of 8 | none | 4 |
| Property damage | hybrid | 8 of 8 | none | 4 |
