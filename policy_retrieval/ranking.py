"""Rank text only. Standards and mandatory references are never subject to top-k."""


def rrf(*runs, k=60):
    scores = {}
    for run in runs:
        seen = set()
        for item in run:
            entry = item["entry_id"]
            if entry not in seen:
                seen.add(entry)
                scores[entry] = scores.get(entry, 0.0) + 1 / (k + len(seen))
    return sorted(scores, key=lambda i: (-scores[i], i))
