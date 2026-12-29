import pytest

from receptionist.container import Container
from receptionist.services.knowledge import KnowledgeService


class TopicEmbedder:
    """Stand-in vectors: texts about money point one way, everything else another."""

    def __init__(self, broken: bool = False) -> None:
        self.broken = broken

    async def embed(self, texts: list[str], *, is_query: bool) -> list[list[float]]:
        if self.broken and is_query:
            raise RuntimeError("model crashed")
        return [
            [1.0, 0.0] + [0.0] * 382 if self._money(t) else [0.0, 1.0] + [0.0] * 382 for t in texts
        ]

    @staticmethod
    def _money(text: str) -> bool:
        return any(
            w in text.lower() for w in ("hissə-hissə", "taksit", "aylara", "kreditlə", "məvacib")
        )


async def test_typos_and_missing_diacritics_still_match(container: Container) -> None:
    for question in ("Klinikanin parkinqi var", "Parkinqq var?"):
        assert (await container.knowledge.answer(question))[0].faq_id == "parking"


async def test_vectors_find_what_keywords_miss(container: Container) -> None:
    question = "Məvacibdən məvacibə versəm?"
    assert await container.knowledge.answer(question) == []
    hybrid = KnowledgeService(container.pool, container.settings, TopicEmbedder())
    try:
        assert await hybrid.embed_all() == 156
        assert await hybrid.embed_all() == 0
        [first, *_] = await hybrid.answer(question)
        assert first.faq_id == "installments" and first.cosine == pytest.approx(1.0)
    finally:
        await container.pool.execute("UPDATE faq_phrasings SET embedding = NULL")


async def test_search_survives_an_embedding_failure(container: Container) -> None:
    service = KnowledgeService(container.pool, container.settings, TopicEmbedder(broken=True))
    assert (await service.answer("Parkinq var?"))[0].faq_id == "parking"
