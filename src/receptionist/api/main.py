"""FastAPI application: conversations, voice sessions, clinic facts, staff panel and web pages."""

import json
import logging
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from receptionist import __version__
from receptionist.agent.prompts import GREETING
from receptionist.api.schemas import (
    AppStatus,
    ClinicOverview,
    ConversationCreated,
    MessageIn,
    MessageOut,
    StaffOverview,
    VoiceSession,
)
from receptionist.api.voice_token import (
    VoiceUnavailable,
    create_voice_token,
    missing_voice_settings,
)
from receptionist.config import Settings, get_settings, secret
from receptionist.container import Container, build_container
from receptionist.db import migrate
from receptionist.logging_setup import setup_logging
from receptionist.models import Appointment, DomainError

log = logging.getLogger(__name__)
WEB = Path(__file__).resolve().parents[1] / "web"


def get_container(request: Request) -> Container:
    return request.app.state.container


ContainerDep = Annotated[Container, Depends(get_container)]


def require_staff(container: ContainerDep, authorization: Annotated[str, Header()] = "") -> None:
    expected = secret(container.settings.staff_token)
    if not expected:
        raise HTTPException(503, "STAFF_TOKEN is not configured")
    if not secrets.compare_digest(authorization.encode(), f"Bearer {expected}".encode()):
        raise HTTPException(401, "Invalid staff token")


public = APIRouter(prefix="/api")
staff = APIRouter(prefix="/api/staff", dependencies=[Depends(require_staff)])


@public.get("/status")
async def status(c: ContainerDep) -> AppStatus:
    missing = missing_voice_settings(c.settings)
    return AppStatus(
        llm=c.brain.model_name,
        llm_is_ai=c.settings.resolved_llm != "offline",
        voice_available=not missing,
        voice_missing=missing,
        faq_search="lexical" if c.settings.embedding_provider == "none" else "hybrid",
    )


@public.get("/clinic")
async def clinic(c: ContainerDep) -> ClinicOverview:
    return ClinicOverview(
        info=await c.clinic.info(),
        services=await c.clinic.services(),
        doctors=await c.clinic.doctors(),
    )


@public.post("/conversations", status_code=201)
async def create_conversation(c: ContainerDep) -> ConversationCreated:
    conversation_id = await c.conversations.create("text")
    await c.conversations.add_message(conversation_id, "assistant", GREETING)
    return ConversationCreated(id=conversation_id, greeting=GREETING)


@public.post("/conversations/{conversation_id}/messages")
async def send_message(
    conversation_id: UUID, body: MessageIn, c: ContainerDep
) -> StreamingResponse:
    """Stream the reply as newline-delimited JSON, one sentence per line."""
    if await c.conversations.channel(conversation_id) != "text":
        raise HTTPException(404, "Conversation not found")

    async def lines() -> AsyncIterator[str]:
        async for sentence in c.brain.respond(conversation_id, body.text):
            yield json.dumps({"sentence": sentence}, ensure_ascii=False) + "\n"

    return StreamingResponse(lines(), media_type="application/x-ndjson")


@public.post("/voice/sessions", status_code=201)
async def create_voice_session(c: ContainerDep) -> VoiceSession:
    if missing := missing_voice_settings(c.settings):
        raise HTTPException(503, f"Voice is not configured: {', '.join(missing)}")
    conversation_id = await c.conversations.create("voice")
    try:
        token = create_voice_token(c.settings, conversation_id)
    except VoiceUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    return VoiceSession(
        conversation_id=conversation_id, url=c.settings.livekit_public_url, token=token
    )


@staff.get("/overview")
async def overview(c: ContainerDep) -> StaffOverview:
    unanswered = await c.pool.fetch(
        "SELECT id, question, created_at FROM unanswered_questions ORDER BY id DESC LIMIT 100"
    )
    return StaffOverview(
        appointments=await c.appointments.list_upcoming(),
        handoffs=await c.handoffs.list_all(),
        unanswered=[dict(r) for r in unanswered],
        conversations=await c.conversations.recent(),
    )


@staff.get("/conversations/{conversation_id}")
async def transcript(conversation_id: UUID, c: ContainerDep) -> list[MessageOut]:
    return [MessageOut(**m) for m in await c.conversations.messages(conversation_id, limit=200)]


@staff.post("/handoffs/{handoff_id}/resolve", status_code=204)
async def resolve_handoff(handoff_id: int, c: ContainerDep) -> None:
    if not await c.handoffs.resolve(handoff_id):
        raise HTTPException(404, "Handoff not found")


@staff.post("/appointments/{code}/cancel")
async def cancel_appointment(code: str, c: ContainerDep) -> Appointment:
    return await c.appointments.cancel(code, actor="staff")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        setup_logging(settings.log_level, settings.log_json)
        async with build_container(settings) as container:
            await migrate(container.pool)
            app.state.container = container
            log.info(
                "api ready",
                extra={"llm": container.brain.model_name, "voice": settings.voice_configured},
            )
            yield

    app = FastAPI(title="Dental Voice Receptionist", version=__version__, lifespan=lifespan)
    app.include_router(public)
    app.include_router(staff)

    @app.exception_handler(DomainError)
    async def domain_error(_: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse({"detail": exc.message, "code": exc.code}, status_code=409)

    @app.exception_handler(asyncpg.PostgresConnectionError)
    @app.exception_handler(asyncpg.InterfaceError)
    @app.exception_handler(OSError)
    async def database_down(_: Request, exc: Exception) -> JSONResponse:
        log.error("database unavailable", extra={"error": type(exc).__name__})
        return JSONResponse({"detail": "Service temporarily unavailable"}, status_code=503)

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], "object"]
    ) -> object:
        response = await call_next(request)  # type: ignore[misc]
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.get("/health", include_in_schema=False)
    async def health(request: Request) -> dict[str, str]:
        await request.app.state.container.pool.fetchval("SELECT 1")
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(WEB / "index.html")

    @app.get("/staff", include_in_schema=False)
    async def staff_page() -> FileResponse:
        return FileResponse(WEB / "staff.html")

    app.mount("/static", StaticFiles(directory=WEB / "static"), name="static")
    return app


app = create_app()
