"""Create the welcome room so a fresh clone has somewhere to type.

The room starts with an empty compacted snapshot, which is a valid document:
clients decode zero frames and get an empty editor.
"""

from __future__ import annotations

import asyncio

from server.config import Settings
from server.db import create_engine, create_schema, dispose
from server.env import load_dotenv
from server.logging_setup import configure_logging, get_logger
from server.protocol import encode_snapshot_payload
from server.repository import Repository

WELCOME_ROOM = "welcome"
WELCOME_TITLE = "Welcome to the Scratchpad"


async def seed(settings: Settings) -> bool:
    engine = create_engine(settings)
    await create_schema(engine)
    repository = Repository(engine, max_snapshot_bytes=settings.max_snapshot_bytes)
    try:
        await repository.ensure_room(WELCOME_ROOM, WELCOME_TITLE)
        if await repository.latest_snapshot(WELCOME_ROOM) is not None:
            return False
        await repository.create_snapshot(
            WELCOME_ROOM,
            encode_snapshot_payload([]),
            update_count=0,
            seq_high=0,
            label="initial empty document",
        )
        return True
    finally:
        await dispose(engine)


def main() -> None:
    load_dotenv()
    settings = Settings.from_env()
    configure_logging(settings.log_level, settings.log_format)
    created = asyncio.run(seed(settings))
    get_logger("seed").info(
        "seed.complete", extra={"room": WELCOME_ROOM, "created": created}
    )


if __name__ == "__main__":
    main()
