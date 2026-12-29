"""Maintenance commands: receptionist setup | embed | purge | chat."""

import argparse
import asyncio
from pathlib import Path

from receptionist.config import get_settings
from receptionist.container import build_container
from receptionist.db import migrate
from receptionist.logging_setup import setup_logging
from receptionist.seed import seed_appointments, seed_clinic


async def _setup(with_samples: bool) -> None:
    settings = get_settings()
    async with build_container(settings) as c:
        await migrate(c.pool)
        await seed_clinic(c.pool, Path(settings.data_dir))
        if with_samples:
            await seed_appointments(c.pool, Path(settings.data_dir), c.availability, c.appointments)
        embedded = await c.knowledge.embed_all()
    print(f"Database ready. FAQ phrasings embedded: {embedded}.")


async def _embed() -> None:
    async with build_container(get_settings()) as c:
        print(f"Embedded {await c.knowledge.embed_all()} phrasings.")


async def _purge(days: int) -> None:
    async with build_container(get_settings()) as c:
        print(f"Deleted {await c.conversations.purge(days)} conversations older than {days} days.")


async def _chat() -> None:
    async with build_container(get_settings()) as c:
        conversation_id = await c.conversations.create("text")
        print(f"[{c.brain.model_name}] Çıxmaq üçün boş sətir göndərin.")
        while text := (await asyncio.to_thread(input, "Siz: ")).strip():
            async for sentence in c.brain.respond(conversation_id, text):
                print("Köməkçi:", sentence)


def main() -> None:
    parser = argparse.ArgumentParser(prog="receptionist", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("setup", help="create tables and load the synthetic data")
    setup.add_argument(
        "--no-samples", action="store_true", help="do not create sample appointments"
    )
    commands.add_parser("embed", help="compute missing FAQ embeddings")
    purge = commands.add_parser("purge", help="delete old conversations")
    purge.add_argument("--days", type=int, required=True)
    commands.add_parser("chat", help="talk to the assistant in the terminal")
    args = parser.parse_args()

    setup_logging(get_settings().log_level, as_json=False)
    match args.command:
        case "setup":
            asyncio.run(_setup(not args.no_samples))
        case "embed":
            asyncio.run(_embed())
        case "purge":
            asyncio.run(_purge(args.days))
        case "chat":
            asyncio.run(_chat())


if __name__ == "__main__":
    main()
