"""Shared reader-password validator for local StarRocks setup and host configuration.

Kept dependency-free so both host setup scripts and the Compose sidecar can
import `validate_reader_password` without installing Rowside.
"""

import re


def validate_reader_password(password: str) -> None:
    """Raise `ValueError` unless `password` has at least 16 ASCII letters, digits, underscores, or hyphens."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,}", password):
        raise ValueError("The StarRocks reader password must use at least 16 letters, digits, underscores, or hyphens")
