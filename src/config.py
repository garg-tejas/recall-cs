"""Central configuration: loads the repository's .env and reads settings from the environment."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")


def env_int(name: str, default: int, *, minimum: int = 1) -> int:
    """An integer setting; unset or malformed values give the default."""
    try:
        return max(minimum, int(os.getenv(name, "")))
    except ValueError:
        return default
