"""Bound asynchronous test gates and release their tasks on failure."""

import asyncio


async def wait_for_task_event[Result](task: asyncio.Task[Result], event: asyncio.Event) -> None:
    """Propagate task failure if the readiness event cannot arrive."""
    waiter = asyncio.create_task(event.wait())
    try:
        async with asyncio.timeout(40):
            await asyncio.wait((task, waiter), return_when=asyncio.FIRST_COMPLETED)
            if not event.is_set():
                await task
                raise AssertionError("Task completed before signaling readiness")
    finally:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


async def finish_test_task[Result](task: asyncio.Task[Result], release: asyncio.Event) -> None:
    """Release an injected gate and await the test task's cancellation cleanup."""
    release.set()
    if not task.done():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)
