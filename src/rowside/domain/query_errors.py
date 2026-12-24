"""Shared query and snapshot error classes for worker and HTTP transports.

Defines `InvalidSqlError`, `SqlSnapshotTooLargeError`,
`UnknownSqlSnapshotError`, and `RowBlockTooLargeError`.
"""


class InvalidSqlError(ValueError):
    """Report an invalid, policy-rejected, or unexecutable SQL query."""


class SqlSnapshotTooLargeError(ValueError):
    """Report a SELECT result too large for a cached grid preview."""


class UnknownSqlSnapshotError(LookupError):
    """Report a result ID that expired or was evicted."""


class RowBlockTooLargeError(ValueError):
    """Report result columns or serialized output exceeding the configured bounds."""
