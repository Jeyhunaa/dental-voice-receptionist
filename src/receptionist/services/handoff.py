"""Requests for a human: stored for staff, who call the patient back."""

import logging
from typing import Any, Literal
from uuid import UUID

import asyncpg

log = logging.getLogger(__name__)
HandoffKind = Literal["request", "emergency", "technical"]


class HandoffService:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def create(
        self,
        kind: HandoffKind,
        reason: str,
        *,
        conversation_id: UUID | None = None,
        patient_name: str | None = None,
        phone: str | None = None,
    ) -> int:
        """Create a request, or update the open one of the same kind in this conversation."""
        async with self._pool.acquire() as conn, conn.transaction():
            handoff_id = await conn.fetchval(
                """
                UPDATE handoffs SET reason = $3, patient_name = coalesce($4, patient_name),
                                    phone = coalesce($5, phone)
                WHERE conversation_id = $1 AND kind = $2 AND status = 'open' RETURNING id
                """,
                conversation_id,
                kind,
                reason[:500],
                patient_name,
                phone,
            )
            if handoff_id is None:
                handoff_id = await conn.fetchval(
                    "INSERT INTO handoffs (conversation_id, kind, reason, patient_name, phone) "
                    "VALUES ($1, $2, $3, $4, $5) RETURNING id",
                    conversation_id,
                    kind,
                    reason[:500],
                    patient_name,
                    phone,
                )
        log.warning("handoff requested", extra={"kind": kind, "handoff_id": handoff_id})
        return handoff_id

    async def list_all(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self._pool.fetch(
            "SELECT * FROM handoffs ORDER BY (status = 'open') DESC, (kind = 'emergency') DESC, id DESC LIMIT $1",
            limit,
        )
        return [dict(r) for r in rows]

    async def resolve(self, handoff_id: int) -> bool:
        result = await self._pool.execute(
            "UPDATE handoffs SET status = 'done' WHERE id = $1", handoff_id
        )
        return result == "UPDATE 1"
