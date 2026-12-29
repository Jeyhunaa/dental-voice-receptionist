"""Optional text embeddings. Without them, FAQ search still works in lexical mode."""

import asyncio
import logging
from typing import Protocol

from receptionist.config import Settings

log = logging.getLogger(__name__)


class Embedder(Protocol):
    async def embed(self, texts: list[str], *, is_query: bool) -> list[list[float]]: ...


class LocalEmbedder:
    """sentence-transformers model. E5-family models expect "query:" and "passage:" prefixes."""

    def __init__(self, model_name: str) -> None:
        from sentence_transformers import SentenceTransformer

        self._model = SentenceTransformer(model_name)

    async def embed(self, texts: list[str], *, is_query: bool) -> list[list[float]]:
        prefix = "query: " if is_query else "passage: "
        vectors = await asyncio.to_thread(
            self._model.encode, [prefix + t for t in texts], normalize_embeddings=True
        )
        return [v.tolist() for v in vectors]


def create_embedder(settings: Settings) -> Embedder | None:
    if settings.embedding_provider == "none":
        return None
    try:
        return LocalEmbedder(settings.embedding_model)
    except Exception:
        log.exception("embedding model unavailable, using lexical FAQ search only")
        return None
