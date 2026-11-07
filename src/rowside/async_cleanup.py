"""Wait for owned cleanup without abandoning it when its caller is cancelled."""

import asyncio


async def complete_cleanup(task: asyncio.Task[None]) -> None:
    """Wait for owned cleanup, then propagate caller cancellation or cleanup failure."""
    interrupted: asyncio.CancelledError | None = None
    while True:
        try:
            await asyncio.shield(task)
            break
        except asyncio.CancelledError as error:
            if task.cancelled():
                raise
            if interrupted is None:
                interrupted = error
    if interrupted is not None:
        raise interrupted
