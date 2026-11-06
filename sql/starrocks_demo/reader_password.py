"""Validate reader passwords for local StarRocks setup and configuration."""

import re


def validate_reader_password(password: str) -> None:
    """Require at least 16 ASCII letters, digits, underscores, or hyphens."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,}", password):
        raise ValueError("The StarRocks reader password must use at least 16 letters, digits, underscores, or hyphens")
