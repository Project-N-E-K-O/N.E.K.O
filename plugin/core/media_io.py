"""File operations shared by video upload senders and receivers."""
import asyncio


async def _run_file_operation(operation, *args):
    # Cancellation cannot interrupt a running worker. Keep the files and gate
    # slot until it exits, without blocking the event loop on a file lock.
    worker = asyncio.get_running_loop().run_in_executor(None, operation, *args)
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not worker.cancelled():
            worker.exception()
        raise
