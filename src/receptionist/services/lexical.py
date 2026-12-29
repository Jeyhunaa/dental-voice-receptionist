"""Rarity-weighted word matching for a small Azerbaijani FAQ collection.

The score is the share of the question's information that an FAQ covers. Rare words weigh more,
and words that no FAQ contains count against every FAQ, which is what makes refusal work.
"""

import math
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher

from receptionist.language.text import stems

ANSWER_WEIGHT = 0.6  # a word found only in the answer is weaker evidence than one in a question


@dataclass(frozen=True)
class FaqDocument:
    faq_id: str
    question: str
    answer: str
    phrasings: tuple[str, ...]


class LexicalIndex:
    def __init__(self, documents: list[FaqDocument]) -> None:
        self.documents = documents
        self._terms: list[dict[str, float]] = []
        frequency: Counter[str] = Counter()
        for doc in documents:
            terms = dict.fromkeys(stems(doc.answer).split(), ANSWER_WEIGHT)
            terms |= dict.fromkeys(" ".join(stems(p) for p in doc.phrasings).split(), 1.0)
            self._terms.append(terms)
            frequency.update(terms.keys())
        total = max(len(documents), 1)
        self._weights = {t: math.log(1 + total / n) for t, n in frequency.items()}
        self._unknown_weight = math.log(1 + total)

    def search(self, question: str, limit: int = 10) -> list[tuple[FaqDocument, float]]:
        query = {word: self._closest(word) for word in stems(question).split()}
        if not query:
            return []
        total = sum(self._weights[t] if t else self._unknown_weight for t in query.values())
        scored = []
        for doc, terms in zip(self.documents, self._terms, strict=True):
            covered = sum(self._weights[t] * terms.get(t, 0.0) for t in query.values() if t)
            if covered:
                scored.append((doc, covered / total))
        return sorted(scored, key=lambda x: -x[1])[:limit]

    def _closest(self, word: str) -> str | None:
        """Exact stem, or a near-identical one to absorb typing and recognition errors."""
        if word in self._weights:
            return word
        if len(word) < 4:
            return None
        best = max(
            self._weights, key=lambda t: SequenceMatcher(None, word, t).ratio(), default=None
        )
        return best if best and SequenceMatcher(None, word, best).ratio() >= 0.8 else None
