"""
Assign every generated question to a topic of the prerequisite graph.

1. Title rules (data/topic_title_rules.json) label questions whose section heading names
   a topic.
2. A logistic regression over MiniLM question embeddings, trained on those labels, places
   the rest when its probability is at least CONFIDENCE.
3. Everything else is "<subject>:unsorted".

There are no human topic labels. The reported agreement is with held-out title-rule
labels, split so that questions sharing a heading never straddle the split.

Usage:
  uv run python -m scripts.assign_card_topics
"""

from __future__ import annotations

import json
from collections import Counter

import numpy as np
from sentence_transformers import SentenceTransformer
from sklearn.linear_model import LogisticRegression

from scripts.topic_assignment import (
    ASSIGNMENTS_PATH,
    ROOT,
    graph_topics,
    question_id,
    topic_from_title,
    unsorted_key,
)

QUESTIONS = ROOT / "eval/generation/output/generated_questions.validated.jsonl"
CONFIDENCE = 0.5
FOLDS = 5


def predict(x_train, y_train, x, subjects) -> tuple[np.ndarray, np.ndarray]:
    """Best topic within each question's own subject, and its renormalised probability."""
    model = LogisticRegression(C=20, max_iter=2000, class_weight="balanced")
    model.fit(x_train, y_train)
    allowed = np.array([[c.startswith(f"{s}:") for c in model.classes_] for s in subjects])
    scores = np.where(allowed, model.predict_proba(x), 0.0)
    scores /= scores.sum(axis=1, keepdims=True)
    return model.classes_[scores.argmax(axis=1)], scores.max(axis=1)


def main() -> None:
    rows = QUESTIONS.read_text(encoding="utf-8").splitlines()
    questions = [json.loads(row) for row in rows if row.startswith("{")]
    subjects = np.array([q["source_subject"] for q in questions])
    headers = np.array([q["source_header"] for q in questions])
    x = SentenceTransformer("all-MiniLM-L6-v2").encode(
        [q["query"] for q in questions], normalize_embeddings=True
    )
    topics = [topic_from_title(s, h) for s, h in zip(subjects, headers)]
    ruled = np.array([i for i, t in enumerate(topics) if t])
    rest = np.array([i for i, t in enumerate(topics) if not t])
    y = np.array([topics[i] for i in ruled])

    names = sorted(set(headers))
    fold_of = dict(zip(names, np.random.default_rng(0).permutation(len(names)) % FOLDS))
    fold = np.array([fold_of[h] for h in headers[ruled]])
    agree, confidence = np.zeros(len(ruled), bool), np.zeros(len(ruled))
    for k in range(FOLDS):
        test = fold == k
        guess, confidence[test] = predict(
            x[ruled[~test]], y[~test], x[ruled[test]], subjects[ruled[test]]
        )
        agree[test] = guess == y[test]

    guesses, sure = predict(x[ruled], y, x[rest], subjects[rest])
    for i, guess, p in zip(rest, guesses, sure):
        topics[i] = str(guess) if p >= CONFIDENCE else unsorted_key(subjects[i])

    kept = confidence >= CONFIDENCE
    on_graph = Counter(t for t in topics if t in graph_topics())
    report = {
        "questions": len(questions),
        "by_title_rule": len(ruled),
        "by_classifier": int((sure >= CONFIDENCE).sum()),
        "unsorted": int((sure < CONFIDENCE).sum()),
        "graph_topics": len(graph_topics()),
        "graph_topics_with_questions": len(on_graph),
        "classifier_confidence_cutoff": CONFIDENCE,
        "held_out_agreement_with_title_rules": round(float(agree[kept].mean()), 3),
        "held_out_share_above_cutoff": round(float(kept.mean()), 3),
        "labels": "title rules, not human judgements",
    }
    assignments = {question_id(q["query"]): t for q, t in zip(questions, topics)}
    ASSIGNMENTS_PATH.write_text(
        json.dumps({"report": report, "assignments": dict(sorted(assignments.items()))}, indent=0)
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
