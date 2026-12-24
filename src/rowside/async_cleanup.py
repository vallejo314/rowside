"""Async helper (`complete_cleanup`) for letting cleanup tasks finish if the caller is cancelled.

Shutdown paths and shared-view publishing and updates use this so cancelling a
request doesn't leave a database write or close call half-finished.
"""

import asyncio


async def complete_cleanup[Result](task: asyncio.Task[Result]) -> Result:
    """Wait for `task` to finish before raising caller cancellation.

    A single `asyncio.shield` call stops waiting on the first cancellation even
    though the task keeps running. This loop keeps awaiting `task` until it
    finishes, then re-raises the first `CancelledError` from the caller. If
    `task` itself fails or is cancelled, that error wins over the caller's
    cancellation.

    Returns:
        The result of `task` if it succeeds and the caller wasn't cancelled.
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
