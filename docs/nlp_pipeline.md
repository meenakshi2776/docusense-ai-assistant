# NLP pipeline

| Step | Method | Kind |
| --- | --- | --- |
| Cleaning, sentence splitting, chunking | Unicode normalisation, re-joining wrapped lines, abbreviation-aware splitting, passages of about 420 characters with one sentence of overlap | Rules |
| Dates and times | 14 patterns resolved against the date the text was written, plus ambiguity checks | Rules |
| What a date means | Words around each date decide between deadline, event and neither. A future date with a clock time that is not a deadline counts as an appointment | Rules |
| Tasks | Imperatives ("submit", "please send"), obligations ("must", "are requested to"), deadlines and events; a payment is linked to its amount | Rules |
| People, organisations, places | spaCy `en_core_web_sm`, with rules for greetings, venues and institution names | Pretrained model + rules |
| Category (7 classes) | Logistic regression on MiniLM vectors | **Trained for this project** |
| Embeddings | `all-MiniLM-L6-v2`, int8 ONNX, 384 dimensions | Pretrained model |
| Priority | Sum of named factors | Rules |
| Summary | Sentences scored by closeness to the document's average vector, dates, amounts, actions and position, with a penalty for repetition | Pretrained vectors + rules |
| Unanswered questions in chats | Replies compared with the question by similarity | Pretrained vectors + rules |
| Retrieval | FAISS exact search and BM25, merged by reciprocal rank fusion | Pretrained vectors + rules |
| Answers | The best-matching sentence, accepted only if it has the right kind of content (a date for "when") and mentions the names in the question | Rules |
| Answer wording | Any OpenAI-compatible model, optional | External service, off by default |

Summaries and answers are copied from the source, so without the external model the system cannot make up a fact. With it, an answer is discarded unless it cites a passage and every number in it appears in the cited text.

## Priority score

| Factor | Points |
| --- | --- |
| Overdue / today / tomorrow / 2-3 days / 4-7 / 8-14 / 15-30 / later | 38 / 40 / 37 / 34 / 26 / 16 / 10 / 6 |
| Interview / exam / meeting / other event | 22 / 20 / 10 / 2 |
| Task or payment / attending an event | 16 / 8 (4 for general events) |
| Payment required / money mentioned | 10 / 4 |
| A stated consequence (late fee, disconnection, rejection) | 8 |
| Urgent wording | 8 |
| Mandatory | 5 |

Critical is 62 or more, high 42, normal 16. Urgent words alone cannot lift an item above normal. Scores are recomputed as deadlines approach. Weights were set by hand on the development set.

## Evaluation

`python scripts/evaluate.py test` writes [`reports/evaluation.json`](../reports/evaluation.json).

Tuning used `dev.jsonl`. Results come from `test.jsonl`. Two earlier test sets were retired into the development set after their errors were studied, and a new one was written each time. That history is worth showing, because the development score hid the problem:

| | Development at the time | First held-out set (30) | Second (24) | **Third, reported (22)** |
| --- | --- | --- | --- | --- |
| Deadline F1 | 1.00 | 0.75 | 0.96 | **1.00** |
| Event F1 | 1.00 | 0.64 | 0.50 | **0.96** |
| Answer accuracy | 1.00 | 0.84 | 0.76 | **0.77** |

The second drop in event F1 came from relying on a list of event words. It was replaced with the clock-time rule above.

Other results on the third set: category accuracy 0.73 (keywords 0.50), priority accuracy 0.95 (keywords 0.23), documents to bring recall 0.50, correct refusals 3 of 5, median processing time 6 ms per short text on a 2-core machine, without OCR. Retrieval found the right document first for all 22 questions with BM25, vectors and both combined. With 22 passages that shows little; on the larger development set BM25 (0.99) was slightly ahead of vectors alone (0.95).

Category classifier, 5-fold cross-validation on 112 training texts ([report](../reports/classifier_cv.json)): keywords 0.78, TF-IDF 0.58, MiniLM 0.88. TF-IDF does worst because 16 examples per class are too few to learn vocabulary from, while pretrained vectors already know that "invoice" and "bill" are close.

Summaries are scored on three longer notices by how many key dates and amounts survive: 78%, at 21% of the original length. The first four sentences keep none, because these notices open with small talk, which favours any method that looks further. **No human review has been done yet**: [`reports/summary_review_sheet.csv`](../reports/summary_review_sheet.csv) is ready to be filled in.

## Limits

- **The data is the biggest limit.** It is small, synthetic and written by the same process as the system.
- **Rules** are precise and explainable, but miss phrasings nobody thought of, and are English only.
- **spaCy's small model** was trained on news and web text. It misses many Indian names and sometimes mistakes a heading for an organisation. Entities are shown for reference and never create tasks.
- **MiniLM** reads the first 256 word pieces of a passage and handles negation and numbers poorly, which is why answers are also checked by type.
- **The classifier** saw 112 short texts. A shown confidence of 80% is not a calibrated probability.
- **External models** can still misread a passage. The number check catches invented figures, not wrong reasoning.
