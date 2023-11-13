"""Entry point: python -m server."""

from __future__ import annotations

import uvicorn

from server.config import Settings
from server.env import load_dotenv
from server.logging_setup import configure_logging
from server.main import create_app


def main() -> None:
    load_dotenv()
    settings = Settings.from_env()
    configure_logging(settings.log_level, settings.log_format)
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        access_log=False,
    )


if __name__ == "__main__":
    main()
