"""Minimal .env loader used by the module entry point.

The relay deliberately avoids a python-dotenv dependency: the format we need is
small, and keeping the parser here makes its behaviour (no overrides, no
interpolation, quoted values) explicit and testable.
"""

from __future__ import annotations

import logging
import os
from collections.abc import MutableMapping
from pathlib import Path

logger = logging.getLogger("scratchpad.env")


def parse_env(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            raise ValueError(f"invalid .env line {lineno}: missing '='")
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or not key.replace("_", "").isalnum():
            raise ValueError(f"invalid .env line {lineno}: bad key {key!r}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        else:
            value = value.split(" #", 1)[0].strip()
        values[key] = value
    return values


def load_dotenv(path: str | Path = ".env", environ: MutableMapping[str, str] | None = None) -> int:
    """Load KEY=VALUE pairs that are not already present in the environment."""

    target = Path(path)
    if not target.is_file():
        return 0
    env = os.environ if environ is None else environ
    loaded = 0
    try:
        values = parse_env(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("dotenv.load_failed", extra={"path": str(target), "error": str(exc)})
        return 0
    for key, value in values.items():
        if key not in env:
            env[key] = value
            loaded += 1
    return loaded
