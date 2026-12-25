"""Measure extraction, classification, priority, retrieval, answers, summaries and speed.

    python scripts/evaluate.py dev     # while tuning
    python scripts/evaluate.py test    # held-out set; writes reports/evaluation.json
"""
import json
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sklearn.metrics import accuracy_score, f1_score

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.nlp import classify, extract, priority, qa, summarize  # noqa: E402
from app.nlp.dates import find_dates  # noqa: E402
from app.nlp.preprocess import chunk, clean_text, sentences  # noqa: E402

TZ = ZoneInfo("Asia/Kolkata")
VERBOSE = "-v" in sys.argv


def ref_of(row):
    return datetime.fromisoformat(row["ref"]).replace(hour=9, tzinfo=TZ)


def prf(pairs):
    tp = sum(len(g & p) for g, p in pairs)
    fp = sum(len(p - g) for g, p in pairs)
    fn = sum(len(g - p) for g, p in pairs)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": round(precision, 3), "recall": round(recall, 3), "f1": round(f1, 3), "tp": tp, "fp": fp, "fn": fn}


def money(value):
    text = re.sub(r"rs\.?|inr|rupees|[₹$€£,/\-\s]", "", value.lower())
    return re.sub(r"lakhs?", "lakh", text)


def dateparser_baseline(text, ref):
    """dateparser's own search, with deadline/event decided by keywords in the sentence."""
    from dateparser.search import search_dates

    deadlines, events = set(), set()
    for s in sentences(text):
        found = search_dates(s.text, languages=["en"], settings={
            "RELATIVE_BASE": ref.replace(tzinfo=None), "DATE_ORDER": "DMY", "PREFER_DATES_FROM": "future"}) or []
        for _, when in found:
            due = re.search(r"\b(?:deadline|last date|due|by|before|closes|expires)\b", s.text, re.I)
            (deadlines if due else events).add(when.date().isoformat())
    return deadlines, events


def match_docs(gold, predicted):
    """Compare by phrase: a gold item counts once if any predicted item contains it."""
    unused, hit = list(predicted), 0
    for g in gold:
        found = next((p for p in unused if g.lower() in p.lower()), None)
        if found is None and any(g.lower() in p.lower() for p in predicted):
            hit += 1
        elif found is not None:
            hit += 1
            unused.remove(found)
    return hit, len(unused), len(gold) - hit


def main():
    split = next((a for a in sys.argv[1:] if not a.startswith("-")), "dev")
    rows = [json.loads(line) for line in (ROOT / f"data/eval/{split}.jsonl").read_text().splitlines()]
    for r in rows:
        r["text"] = clean_text(r["text"])
    out = {"split": split, "documents": len(rows)}
    pairs = {k: [] for k in ("deadlines", "events", "event_times", "amounts", "confirm", "base_deadlines", "base_events")}
    docs = [0, 0, 0]
    cats, pris, base_pris, seconds, coverage = [], [], [], [], {"ours": [], "lead": []}
    compression = {"ours": [], "lead": []}
    review = []
    classify.classify("warm up")
    extract.nlp()
    for r in rows:
        ref = ref_of(r)
        started = time.perf_counter()
        res = extract.extract_segment(r["text"], ref)
        category, _ = classify.classify(r["text"])
        summary = summarize.summarize(r["text"], dates=[(h.start, h.end) for h in find_dates(r["text"], ref)])
        seconds.append(time.perf_counter() - started)
        iso = lambda f: f.when.date().isoformat()  # noqa: E731
        deadlines = {iso(f) for f in res.facts if f.kind == "deadline"}
        events = {iso(f) for f in res.facts if f.kind == "event"}
        gold_events = {e[:10] for e in r["events"]}
        times = {f.when.strftime("%Y-%m-%dT%H:%M") for f in res.facts if f.kind == "event" and f.has_time}
        b_dead, b_ev = dateparser_baseline(r["text"], ref)
        amounts = {money(f.value) for f in res.facts if f.kind == "amount"}
        flagged = {iso(f) for f in res.facts if f.kind in ("deadline", "event") and f.needs_confirmation}
        for key, gold, got in [
            ("deadlines", set(r["deadlines"]), deadlines), ("events", gold_events, events),
            ("event_times", {e for e in r["events"] if "T" in e}, times), ("amounts", {money(a) for a in r["amounts"]}, amounts),
            ("confirm", set(r["confirm"]), flagged), ("base_deadlines", set(r["deadlines"]), b_dead), ("base_events", gold_events, b_ev),
        ]:
            pairs[key].append((gold, got))
            if VERBOSE and gold != got and not key.startswith("base"):
                print(f"{r['id']} {key}: gold={sorted(gold)} got={sorted(got)}")
        items = [f.value for f in res.facts if f.kind == "required_document"]
        got = match_docs(r["documents"], items)
        docs = [a + b for a, b in zip(docs, got, strict=True)]
        if VERBOSE and (got[1] or got[2]):
            print(f"{r['id']} documents: gold={r['documents']} got={items}")
        cats.append((r["category"], category, classify.keyword_baseline(r["text"])))
        scored = [priority.score(f"{t.title} {t.excerpt} {r['text'][:1500]}", ref, due=t.due, has_time=t.has_time, kind=t.kind,
                                 event_type=t.event_type) for t in res.tasks] or [priority.score(r["text"], ref, action=False)]
        level = max(scored, key=lambda p: p.score).level
        pris.append((r["priority"], level))
        base_pris.append((r["priority"], priority.keyword_baseline(r["text"])))
        if VERBOSE:
            if r["category"] != category:
                print(f"{r['id']} category: gold={r['category']} got={category}")
            if r["priority"] != level:
                print(f"{r['id']} priority: gold={r['priority']} got={level} {max(scored, key=lambda p: p.score).factors}")
        review.append({"id": r["id"], "source_chars": len(r["text"]), "summary": summary})

    # Summaries are scored on longer notices: short messages are already their own summary.
    # The score is the share of gold dates and amounts that survive into four sentences.
    for r in map(json.loads, (ROOT / f"data/eval/long_{split}.jsonl").read_text().splitlines()):
        ref, text = ref_of(r), clean_text(r["text"])
        ours = summarize.summarize(text, dates=[(h.start, h.end) for h in find_dates(text, ref)])
        for name, got in (("ours", ours), ("lead", summarize.lead(text, 4))):
            kept = {h.day.isoformat() for h in find_dates(got, ref)} | {money(m.group()) for m in extract._AMOUNT.finditer(got)}
            coverage[name].append(len(set(r["key_facts"]) & kept) / len(r["key_facts"]))
            compression[name].append(len(got) / len(text))
        review.append({"id": r["id"], "source_chars": len(text), "summary": ours})

    out["extraction"] = {k: prf(v) for k, v in pairs.items() if not k.startswith("base")}
    hit, extra, miss = docs
    p, rc = hit / max(hit + extra, 1), hit / max(hit + miss, 1)
    out["extraction"]["required_documents"] = {"precision": round(p, 3), "recall": round(rc, 3), "f1": round(2 * p * rc / max(p + rc, 1e-9), 3), "tp": hit, "fp": extra, "fn": miss}
    out["extraction_baseline_dateparser"] = {"deadlines": prf(pairs["base_deadlines"]), "events": prf(pairs["base_events"])}

    gold = [c[0] for c in cats]
    out["classification"] = {name: {"accuracy": round(accuracy_score(gold, [c[i] for c in cats]), 3),
                                    "macro_f1": round(f1_score(gold, [c[i] for c in cats], average="macro", zero_division=0), 3)}
                             for name, i in (("minilm_logreg", 1), ("keyword_baseline", 2))}
    order = priority.THRESHOLDS
    rank = {name: i for i, (_, name) in enumerate(order)}
    out["priority"] = {name: {"accuracy": round(accuracy_score([a for a, _ in v], [b for _, b in v]), 3),
                              "macro_f1": round(f1_score([a for a, _ in v], [b for _, b in v], average="macro", zero_division=0), 3),
                              "within_one_level": round(statistics.mean(abs(rank[a] - rank[b]) <= 1 for a, b in v), 3)}
                       for name, v in (("score", pris), ("keyword_baseline", base_pris))}

    passages = [qa.Passage(s.text, r["id"], "") for r in rows for s in chunk(r["text"])]
    retriever = qa.Retriever(passages)
    asked = [(r["id"], q["q"], q["answer"]) for r in rows for q in r["qa"]]
    asked += [(None, q, None) for q in json.loads((ROOT / "data/eval/offtopic_questions.json").read_text())]
    answerable = [a for a in asked if a[2] is not None]
    out["retrieval"] = {"passages": len(passages), "questions": len(answerable)}
    for method in ("bm25", "dense", "hybrid"):
        ranks = []
        for doc_id, q, _ in answerable:
            ids = [p.source_id for p, _ in retriever.search(q, 10, method)]
            ranks.append(ids.index(doc_id) + 1 if doc_id in ids else 0)
        out["retrieval"][method] = {"recall_at_1": round(statistics.mean(r == 1 for r in ranks), 3),
                                    "recall_at_3": round(statistics.mean(0 < r <= 3 for r in ranks), 3),
                                    "mrr": round(statistics.mean(1 / r if r else 0 for r in ranks), 3)}
    correct = refused = 0
    for doc_id, q, want in asked:
        a = qa.answer(q, retriever)
        ok = (not a.found) if want is None else (a.found and want.lower() in a.text.lower())
        correct += ok and want is not None
        refused += ok and want is None
        if VERBOSE and not ok:
            print(f"{doc_id} QA [{a.kind}] {q!r} want={want!r} got={a.text[:120]!r} {a.evidence[0].score if a.evidence else ''}")
    unanswerable = len(asked) - len(answerable)
    out["answers"] = {"answerable": len(answerable), "correct": correct, "accuracy": round(correct / len(answerable), 3),
                      "unanswerable": unanswerable, "correctly_refused": refused}
    out["summary_long_notices"] = {name: {"key_fact_coverage": round(statistics.mean(coverage[name]), 3), "length_ratio": round(statistics.mean(compression[name]), 3)} for name in coverage}
    out["processing_ms_per_document"] = {"median": round(statistics.median(seconds) * 1000), "max": round(max(seconds) * 1000)}
    print(json.dumps(out, indent=2))
    if split == "test":
        (ROOT / "reports/evaluation.json").write_text(json.dumps(out, indent=2) + "\n")
        lines = ["id,source_chars,summary,faithful_1_5,covers_key_points_1_5,readable_1_5,reviewer_notes"]
        lines += [f"{r['id']},{r['source_chars']},\"{r['summary'].replace(chr(34), chr(34) * 2)}\",,,," for r in review]
        (ROOT / "reports/summary_review_sheet.csv").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
