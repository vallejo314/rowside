"""Describe query failures shared by worker and HTTP transports."""


class InvalidSqlError(ValueError):
    """Report a non-SELECT statement or a query DuckDB cannot execute."""


class SqlSnapshotTooLargeError(ValueError):
    """Report a SELECT result too large for a cached grid preview."""


class UnknownSqlSnapshotError(LookupError):
    """Report a result ID that expired or was evicted."""


class RowBlockTooLargeError(ValueError):
    """Report result columns or serialized output exceeding the configured bounds."""
