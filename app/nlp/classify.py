"""Document category: a keyword baseline and the classifier trained for this project."""
import re
from functools import lru_cache

import numpy as np

from ..config import ROOT
from .embeddings import embed

MODEL_PATH = ROOT / "models" / "category_classifier.npz"
CATEGORIES = {
    "job": "Jobs and interviews", "academic": "College and exams", "payment": "Bills and payments",
    "meeting": "Meetings and work", "application": "Applications and admissions", "event": "Events", "general": "General",
}
_KEYWORDS = {
    "job": r"interview|recruit\w*|hiring|vacanc\w*|job|candidate|placement|offer letter|ctc|hr\b|shortlist\w*|resume|role",
    "academic": r"exam\w*|semester|assignment|lecture|students?|syllabus|hall ticket|marks|faculty|attendance|lab|professor|class",
    "payment": r"bill|payment|invoice|due|amount|₹|rs\.?|late fee|emi|premium|rent|balance|subscription|account",
    "meeting": r"meeting|agenda|minutes|client|sprint|stand-?up|team|project|review|sync|action items|deliverables?",
    "application": r"application|apply|admission|eligib\w*|scholarship|documents required|form|portal|visa|counselling",
    "event": r"workshop|webinar|seminar|fest|hackathon|event|conference|celebrat\w*|participants?|venue|competition",
}


def keyword_baseline(text: str) -> str:
    counts = {c: len(re.findall(rf"\b(?:{rx})", text, re.I)) for c, rx in _KEYWORDS.items()}
    best = max(counts, key=counts.get)
    return best if counts[best] else "general"


@lru_cache(maxsize=1)
def _model():
    # Plain arrays, not a pickle: loading the file cannot run code.
    with np.load(MODEL_PATH, allow_pickle=False) as data:
        return data["coef"], data["intercept"], [str(c) for c in data["classes"]]


def document_vector(text: str) -> np.ndarray:
    """Mean of the opening passages; the beginning of a notice says what it is."""
    parts = [text[i:i + 900] for i in range(0, min(len(text), 2700), 900)]
    vector = embed(parts).mean(axis=0)
    return vector / max(float(np.linalg.norm(vector)), 1e-9)


def classify(text: str) -> tuple[str, float]:
    coef, intercept, classes = _model()
    logits = coef @ document_vector(text) + intercept
    probs = np.exp(logits - logits.max())
    probs /= probs.sum()
    best = int(probs.argmax())
    return classes[best], float(probs[best])
