import json
import subprocess
from pathlib import Path

from .editorial import EVENT_ACTIONS, anchored_event, description_terms, terms

RANKER = Path(__file__).resolve().parent / "crimson-rank"


def batch_scores(items, history):
    if not RANKER.is_file() or not 128 <= len(history) <= 4096 or len(items) > 64:
        return {}
    vocabulary = {}
    encoded = {}

    def encode(words):
        key = frozenset(words)
        if key not in encoded:
            encoded[key] = [vocabulary.setdefault(word, len(vocabulary)) for word in words]
        return encoded[key]

    candidates = {}
    for item in items:
        if anchored_event(item["title"]):
            continue
        title = terms(item["title"])
        candidates[item["id"]] = dict(title=encode(title), extra=encode(description_terms(item) - title),
                                      actions=encode(title & EVENT_ACTIONS),
                                      quantities=encode({w for w in title if len(w) >= 5 and w.isascii() and w.isdigit()}))
    if not candidates:
        return {}
    positions = []
    groups = {}
    for row, title, summary in history:
        group = (frozenset(title), frozenset(summary), frozenset(description_terms(row)))
        positions.append(groups.setdefault(group, len(groups)))
    rows = [dict(title=encode(title), summary=encode(summary), body=encode(body))
            for title, summary, body in groups]
    if len(vocabulary) > 262144:
        return {}
    payload = json.dumps(dict(history=rows, articles=list(candidates.values())), separators=(",", ":")).encode()
    if len(payload) > 8388608:
        return {}
    try:
        result = subprocess.run([str(RANKER)], input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env={}, timeout=2, check=True)
        if len(result.stdout) > 2_097_152:
            return {}
        scores = json.loads(result.stdout)
        if (isinstance(scores, list) and len(scores) == len(candidates)
                and all(isinstance(row, list) and len(row) == len(rows)
                        and all(type(n) is int and 0 <= n < 2000 for n in row) for row in scores)):
            return {key: [row[pos] for pos in positions] for key, row in zip(candidates, scores)}
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError):
        pass
    return {}
