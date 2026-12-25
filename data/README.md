# Data

Everything in this folder is **synthetic**. The notices, names, companies, phone numbers and amounts are fictional and
were written for this project; none of it comes from real messages, and it should not be presented as real data.
AI assistance was used to write it.

| File | Rows | Purpose |
| --- | --- | --- |
| `train/category_train.jsonl` | 112 | Trains the category classifier (16 short texts for each of 7 categories) |
| `eval/dev.jsonl` | 72 | Development set: rules and thresholds were tuned on this. 54 rows came from two earlier test sets, each retired once its errors had been studied |
| `eval/test.jsonl` | 22 | Held-out test set: written after tuning stopped, used only to report results |
| `eval/long_dev.jsonl`, `eval/long_test.jsonl` | 7, 3 | Longer notices used only to score summaries |
| `eval/offtopic_questions.json` | 3 | Questions no document answers |

Each evaluation row has `ref` (the date the text is treated as written on), gold `deadlines`, `events`, `amounts`, required
`documents`, dates that should be flagged for confirmation (`confirm`), a `priority` label and question/answer pairs. An
`answer` of `null` means the text does not contain the answer and the system should say so.

The sets are small and were written by the same process as the system, so scores show relative behaviour and catch
regressions. They are not evidence of accuracy on arbitrary real-world mail.
