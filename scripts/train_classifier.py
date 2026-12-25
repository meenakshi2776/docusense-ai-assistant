"""Train the category classifier (logistic regression on MiniLM vectors) and compare it with baselines by cross-validation."""
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, f1_score
from sklearn.model_selection import StratifiedKFold, cross_val_predict
from sklearn.pipeline import make_pipeline

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.nlp.classify import MODEL_PATH, document_vector, keyword_baseline  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    rows = [json.loads(line) for line in (ROOT / "data/train/category_train.jsonl").read_text().splitlines()]
    texts, labels = [r["text"] for r in rows], np.array([r["category"] for r in rows])
    vectors = np.vstack([document_vector(t) for t in texts])
    folds = StratifiedKFold(5, shuffle=True, random_state=7)
    tfidf = make_pipeline(TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True), LogisticRegression(alpha=0.1, max_iter=2000))
    model = LogisticRegression(alpha=0.1, max_iter=2000)
    results = {}
    for name, predicted in {
        "keyword rules": np.array([keyword_baseline(t) for t in texts]),
        "TF-IDF + logistic regression": cross_val_predict(tfidf, texts, labels, cv=folds),
        "MiniLM + logistic regression": cross_val_predict(model, vectors, labels, cv=folds),
    }.items():
        results[name] = {"accuracy": round(accuracy_score(labels, predicted), 3), "macro_f1": round(f1_score(labels, predicted, average="macro"), 3)}
        print(f"{name:32} {results[name]}")
    model.fit(vectors, labels)
    np.savez(MODEL_PATH, coef=model.coef_.astype(np.float32), intercept=model.intercept_.astype(np.float32), classes=np.array(model.classes_, dtype="U20"))
    (ROOT / "reports/classifier_cv.json").write_text(json.dumps({"rows": len(rows), "folds": 5, "results": results}, indent=2) + "\n")


if __name__ == "__main__":
    main()
