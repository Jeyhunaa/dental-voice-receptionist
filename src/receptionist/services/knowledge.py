"""FAQ retrieval: lexical and vector search, fused by rank, with a refusal threshold."""

import logging
from typing import Any
from uuid import UUID

import asyncpg

from receptionist.config import Settings
from receptionist.models import FaqHit
from receptionist.services.embeddings import Embedder
from receptionist.services.lexical import FaqDocument, LexicalIndex

log = logging.getLogger(__name__)
_RRF_K = 60


def _vector(values: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in values) + "]"


class KnowledgeService:
    def __init__(
        self, pool: asyncpg.Pool, settings: Settings, embedder: Embedder | None = None
    ) -> None:
        self._pool = pool
        self._settings = settings
        self._embedder = embedder
        self._index: LexicalIndex | None = None  # built on first use; restart after changing FAQs

    async def search(self, question: str, limit: int = 3) -> list[FaqHit]:
        """Rank FAQs. Each one is scored by its best-matching phrasing."""
        hits: dict[str, FaqHit] = {}
        ranks: dict[str, float] = {}
        for column, rows in (
            ("lexical", await self._lexical(question)),
            ("cosine", await self._semantic(question)),
        ):
            for rank, row in enumerate(rows, 1):
                hit = hits.setdefault(
                    row["id"],
                    FaqHit(faq_id=row["id"], question=row["question"], answer=row["answer"]),
                )
                setattr(hit, column, float(row["score"]))
                ranks[hit.faq_id] = ranks.get(hit.faq_id, 0.0) + 1 / (_RRF_K + rank)
        ordered = sorted(hits.values(), key=lambda h: (-ranks[h.faq_id], -h.lexical))
        return ordered[:limit]

    async def answer(self, question: str) -> list[FaqHit]:
        """Return only hits strong enough to answer from. An empty list means "we don't know"."""
        return [
            h
            for h in await self.search(question)
            if h.lexical >= self._settings.faq_min_lexical
            or h.cosine >= self._settings.faq_min_cosine
        ]

    async def log_unanswered(self, question: str, conversation_id: UUID | None) -> None:
        await self._pool.execute(
            "INSERT INTO unanswered_questions (conversation_id, question) VALUES ($1, $2)",
            conversation_id,
            question[:500],
        )

    async def embed_all(self) -> int:
        """Compute vectors for phrasings that do not have one yet."""
        if self._embedder is None:
            return 0
        rows = await self._pool.fetch("SELECT id, text FROM faq_phrasings WHERE embedding IS NULL")
        if rows:
            vectors = await self._embedder.embed([r["text"] for r in rows], is_query=False)
            await self._pool.executemany(
                "UPDATE faq_phrasings SET embedding = $2::text::vector WHERE id = $1",
                [(r["id"], _vector(v)) for r, v in zip(rows, vectors, strict=True)],
            )
        return len(rows)

    async def _lexical(self, question: str) -> list[dict[str, Any]]:
        if self._index is None:
            self._index = LexicalIndex(await self._load_documents())
        return [
            {"id": doc.faq_id, "question": doc.question, "answer": doc.answer, "score": score}
            for doc, score in self._index.search(question)
        ]

    async def _load_documents(self) -> list[FaqDocument]:
        rows = await self._pool.fetch(
            """
            SELECT f.id, f.question, f.answer, array_agg(p.text) AS phrasings
            FROM faqs f JOIN faq_phrasings p ON p.faq_id = f.id GROUP BY f.id ORDER BY f.id
            """
        )
        return [
            FaqDocument(r["id"], r["question"], r["answer"], tuple(r["phrasings"])) for r in rows
        ]

    async def _semantic(self, question: str) -> list[dict[str, Any]]:
        if self._embedder is None:
            return []
        try:
            [vector] = await self._embedder.embed([question], is_query=True)
        except Exception:
            log.exception("query embedding failed, continuing with lexical search")
            return []
        rows = await self._pool.fetch(
            """
            SELECT f.id, f.question, f.answer, max(1 - (p.embedding <=> $1::text::vector)) AS score
            FROM faq_phrasings p JOIN faqs f ON f.id = p.faq_id
            WHERE p.embedding IS NOT NULL
            GROUP BY f.id ORDER BY score DESC LIMIT 10
            """,
            _vector(vector),
        )
        return [dict(r) for r in rows]
