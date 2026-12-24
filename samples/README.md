# Synthetic samples

`quillmere_air_fryer_reviews.csv` holds 100 invented reviews of an invented air
fryer from an invented company, **Quillmere Kitchen**. An AI assistant wrote
them for demos and tests. No real customer, product or incident is described.

The `expected_*` columns are the author's intended answers. They are never sent
to the model. Do not quote agreement with them as accuracy: one author wrote
both the reviews and the labels, and the text is cleaner than real reviews.

Some rows are deliberately awkward: negation ("never smoked"), sarcasm, a
missing rating, several faults in one review, and a prompt-injection attempt
(`SYN-050`).

Reviews 51–100 were written after the air fryer rules in `profiles/`, so they are the
fairer test of those rules.
