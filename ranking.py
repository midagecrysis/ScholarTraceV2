"""Rank already eligible profiles. Scores describe evidence, not probabilities."""
import re
from scholar import norm, name_keys, names


DEFAULTS = {"home": 45, "subject": 30, "org": 15, "name": 10}
SUBJECTS = {
    "cs.CL": ("natural language processing", "computational linguistics", "machine translation",
              "language model", "topic modeling", "speech recognition", "translation studies",
              "language and linguistics", "text mining", "sentiment analysis"),
    "cs.AI": ("artificial intelligence", "knowledge representation", "automated reasoning"),
    "cs.LG": ("machine learning", "deep learning", "reinforcement learning", "neural network"),
    "cs.CV": ("computer vision", "image processing", "object detection", "image recognition"),
    "cs.IR": ("information retrieval", "search engines", "recommender systems"),
}


def signals(row, fields, matches, affiliations, page_hits, total):
    selected = fields.get("subjects", [])
    patterns = [term for code in selected for term in SUBJECTS[code]]
    topics = row.get("topics") or []
    evidence = []
    for topic in topics:
        text = (topic["display_name"] + " " + (topic.get("subfield") or {}).get("display_name","")).casefold()
        if any(re.search(r"\b"+re.escape(term)+r"s?\b", text) for term in patterns):
            evidence.append(topic)
    mass = sum(t.get("count") or 0 for t in topics)
    subject = sum(t.get("count") or 0 for t in evidence)/mass if selected and mass else None
    # Primary spelling, reversed name order, and recorded aliases provide different support.
    display = norm(row["display_name"])
    exact = display in {norm(n) for n in names(fields["name"])}
    name = 1 if exact else (0.9 if display in name_keys(fields["name"]) else 0.7)
    scores = {
        "home": len(page_hits)/total if total else None,
        "subject": subject,
        "org": len(matches)/len(affiliations) if fields["org"] and affiliations else None,
        "name": name,
    }
    return dict(signals=scores, topic_matches=[t["display_name"] for t in evidence],
                topic_count=len(topics), recent_count=len(affiliations))


def rank(candidates, weights):
    if not isinstance(weights, dict) or any(type(weights.get(k)) is not int or
            not 0 <= weights[k] <= 100 for k in DEFAULTS) or not any(weights[k] for k in DEFAULTS):
        raise ValueError("至少保留一项非零权重，各项范围为 0–100。")
    result = []
    for a in candidates:
        if not a["matched"]:
            continue
        available = {k:weights[k] for k in DEFAULTS if a["signals"][k] is not None}
        total = sum(available.values())
        effective = {k:v/total for k,v in available.items()} if total else {}
        score = sum(a["signals"][k]*v for k,v in effective.items()) if total else None
        result.append(dict(a, score=score, effective=effective))
    return sorted(result, key=lambda a: (a["score"] if a["score"] is not None else -1,
                                        a["count"]), reverse=True)
