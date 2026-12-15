"""Small, dependency-free text normalization used by CRL rule learning.

The compiler only uses this module to group equivalent counterexample signals.
It deliberately avoids a language model and never supplies hidden benchmark
labels or facts to the compiler.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from difflib import SequenceMatcher
from typing import Iterable

_PUNCT = re.compile(r"[^\w\s%.-]+", re.UNICODE)
_SPACE = re.compile(r"\s+")
_TOKEN_ALIASES = {
    "machine-washable": "machine washable",
    "short-sleeved": "short sleeve",
    "short sleeved": "short sleeve",
    "short-sleeves": "short sleeve",
    "cancelable": "cancellation allowed",
    "cancellable": "cancellation allowed",
    "idempotent-retry": "idempotent retry",
}


def normalize_text(value: object) -> str:
    """Case-fold punctuation and normalize a few domain-neutral phrases."""
    text = str(value or "").casefold().replace("–", "-").replace("—", "-")
    for source, target in _TOKEN_ALIASES.items():
        text = text.replace(source, target)
    text = _PUNCT.sub(" ", text)
    text = _SPACE.sub(" ", text).strip()
    return _SPACE.sub(" ", text).strip()


def tokens(value: object) -> list[str]:
    return [token for token in normalize_text(value).split(" ") if token]


def semantic_key(value: object) -> str:
    """Stable key for grouping equivalent signals across providers."""
    return " ".join(sorted(set(tokens(value))))


def cosine_similarity(left: object, right: object) -> float:
    """Token cosine similarity with a sequence-ratio tie breaker."""
    a, b = Counter(tokens(left)), Counter(tokens(right))
    if not a or not b:
        return 0.0
    dot = sum(a[key] * b[key] for key in set(a) & set(b))
    norm = math.sqrt(sum(value * value for value in a.values()) *
                     sum(value * value for value in b.values()))
    cosine = dot / norm if norm else 0.0
    return round(max(cosine, SequenceMatcher(None, normalize_text(left), normalize_text(right)).ratio() * 0.25), 6)


def best_match(query: object, choices: Iterable[object]) -> tuple[int | None, float]:
    scored = [(index, cosine_similarity(query, choice)) for index, choice in enumerate(choices)]
    return max(scored, key=lambda item: item[1], default=(None, 0.0))
