"""Signing key for the login tokens."""

import logging
import os
import secrets

from dotenv import load_dotenv

# The key is read at import time, before main.py loads the .env file.
load_dotenv()

logger = logging.getLogger(__name__)

MIN_KEY_LENGTH = 32


def load_jwt_secret_key() -> str:
    """Read JWT_SECRET_KEY, or fall back to a random key that lasts until the next restart.

    The repo is public, so there is no default value: whoever knows the key can log in as anyone.
    Without the variable the app still works, but every restart logs everybody out.
    """
    key = os.getenv("JWT_SECRET_KEY", "").strip()
    if len(key) >= MIN_KEY_LENGTH:
        return key
    logger.warning(
        "JWT_SECRET_KEY is missing or shorter than %s characters: using a temporary key, "
        "sessions will not survive a restart",
        MIN_KEY_LENGTH,
    )
    return secrets.token_hex(32)
