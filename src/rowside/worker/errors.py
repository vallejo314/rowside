"""Describe worker failures without importing execution implementations."""


class WorkerTimeoutError(TimeoutError):
    """Signal that worker startup or a request exceeded its deadline."""


class WorkerProcessError(RuntimeError):
    """Signal that the worker failed or returned an invalid response."""


class WorkerOutputTooLargeError(WorkerProcessError):
    """Signal that a worker response cannot fit within the byte limit."""


class InvalidSourceError(WorkerProcessError):
    """Signal that DuckDB could not read the assigned file format."""


class SupervisorCapacityError(RuntimeError):
    """Report that all supervised worker slots are occupied."""


class UnknownSupervisorSessionError(ValueError):
    """Report an unknown, expired, or stopped worker session."""


class SupervisorOpenRejectedError(WorkerProcessError):
    """Report a worker open that the supervisor explicitly declined."""


class SupervisorSourceRejectedError(SupervisorOpenRejectedError):
    """Report a file that its isolated worker could not read."""
