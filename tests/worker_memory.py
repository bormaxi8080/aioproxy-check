"""Offline memory check for three workers consuming a lazy product."""

import asyncio
import tracemalloc


async def check_worker_peak(start):
    """Run start(checkpoint) until three distinct workers are parked."""
    workers = set()
    parked = asyncio.Event()

    async def checkpoint():
        workers.add(asyncio.current_task())
        await parked.wait()

    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        task = asyncio.create_task(start(checkpoint))
        try:
            # The fixture uses no asynchronous I/O before the checkpoint.
            # Bound scheduler turns for deadlocks, independent of elapsed time.
            for _ in range(100):
                await asyncio.sleep(0)
                if task.done():
                    task.result()  # Surface the original setup error.
                    raise AssertionError("Runner exited before the memory check")
                if len(workers) >= 3:
                    break
            if len(workers) != 3:
                raise AssertionError(f"Expected 3 parked workers, got {len(workers)}")
            _, peak = tracemalloc.get_traced_memory()
            if peak >= 5_000_000:
                raise AssertionError(f"Peak {peak} bytes must be below 5,000,000")
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    finally:
        if not tracing:
            tracemalloc.stop()
