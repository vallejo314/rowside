"""Shared exception types for file workers and the worker supervisor.

Defines `WorkerTimeoutError`, `WorkerProcessError` (and its subclasses),
`SupervisorCapacityError`, and `UnknownSupervisorSessionError`. Kept separate
from Docker and HTTP execution modules so API routes, clients, and tests can
catch worker failures without importing runtime transports.
"""


class WorkerTimeoutError(TimeoutError):
    """Signal that worker startup or a request exceeded its deadline."""


class WorkerProcessError(RuntimeError):
    """Signal that the worker failed or returned an invalid response."""


class WorkerOutputTooLargeError(WorkerProcessError):
    """Signal that a worker response cannot fit within the byte limit."""


class InvalidSourceError(WorkerProcessError):
    """Signal that the worker could not open or parse the assigned file."""


class SupervisorCapacityError(RuntimeError):
    """Report that all supervised worker slots are occupied."""


class UnknownSupervisorSessionError(ValueError):
    """Report an unknown, expired, or stopped worker session."""


class SupervisorOpenRejectedError(WorkerProcessError):
    """Report a worker open that the supervisor explicitly declined."""


class SupervisorSourceRejectedError(SupervisorOpenRejectedError):
    """Report a file that its isolated worker could not read."""
