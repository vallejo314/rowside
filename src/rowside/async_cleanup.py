"""Finish owned work before propagating caller cancellation."""

import asyncio


async def complete_cleanup[Result](task: asyncio.Task[Result]) -> Result:
    """Wait for owned work, then propagate caller cancellation or task failure.

    Task failures take precedence over cancellation of the waiting caller.

    Returns:
        The task's result when it succeeds and the caller was not cancelled.
    """
    interrupted: asyncio.CancelledError | None = None
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError as error:
            if task.cancelled():
                raise
            if interrupted is None:
                interrupted = error
    if interrupted is not None:
        raise interrupted
    return result
