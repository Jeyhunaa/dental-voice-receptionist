"""Conversation storage: messages, agent state and voice timings."""

from typing import Any, Literal
from uuid import UUID

import asyncpg

from receptionist.models import ConversationState


class ConversationService:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def create(self, channel: Literal["text", "voice"]) -> UUID:
        return await self._pool.fetchval(
            "INSERT INTO conversations (channel) VALUES ($1) RETURNING id", channel
        )

    async def channel(self, conversation_id: UUID) -> str | None:
        return await self._pool.fetchval(
            "SELECT channel FROM conversations WHERE id = $1", conversation_id
        )

    async def load_state(self, conversation_id: UUID) -> ConversationState:
        data = await self._pool.fetchval(
            "SELECT state FROM conversations WHERE id = $1", conversation_id
        )
        return ConversationState.model_validate(data or {})

    async def save_state(self, conversation_id: UUID, state: ConversationState) -> None:
        await self._pool.execute(
            "UPDATE conversations SET state = $2, updated_at = now() WHERE id = $1",
            conversation_id,
            state.model_dump(mode="json"),
        )

    async def add_message(
        self,
        conversation_id: UUID,
        role: Literal["user", "assistant"],
        content: str,
        meta: dict[str, Any] | None = None,
    ) -> None:
        await self._pool.execute(
            "INSERT INTO messages (conversation_id, role, content, meta) VALUES ($1, $2, $3, $4)",
            conversation_id,
            role,
            content,
            meta or {},
        )

    async def messages(self, conversation_id: UUID, limit: int = 30) -> list[dict[str, Any]]:
        rows = await self._pool.fetch(
            "SELECT * FROM (SELECT id, role, content, meta, created_at FROM messages "
            "WHERE conversation_id = $1 ORDER BY id DESC LIMIT $2) recent ORDER BY id",
            conversation_id,
            limit,
        )
        return [dict(r) for r in rows]

    async def add_voice_metrics(self, conversation_id: UUID, data: dict[str, Any]) -> None:
        await self._pool.execute(
            "INSERT INTO voice_metrics (conversation_id, data) VALUES ($1, $2)",
            conversation_id,
            data,
        )

    async def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = await self._pool.fetch(
            """
            SELECT c.id, c.channel, c.started_at, count(m.id) AS message_count,
                   (SELECT content FROM messages WHERE conversation_id = c.id AND role = 'user'
                    ORDER BY id LIMIT 1) AS first_message
            FROM conversations c JOIN messages m ON m.conversation_id = c.id AND m.role = 'user'
            GROUP BY c.id ORDER BY c.started_at DESC LIMIT $1
            """,
            limit,
        )
        return [dict(r) for r in rows]

    async def purge(self, older_than_days: int) -> int:
        """Delete old conversations. Messages and timings are removed with them."""
        result = await self._pool.execute(
            "DELETE FROM conversations WHERE updated_at < now() - make_interval(days => $1)",
            older_than_days,
        )
        return int(result.split()[-1])
