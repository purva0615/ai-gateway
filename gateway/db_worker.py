"""Bounded synchronous database execution for async request orchestration.

A callable must own its session and transaction from start to finish. Never
pass a live Session or a lazily loaded ORM instance across the thread boundary.
The limit applies to this worker group, not FastAPI sync endpoints or the
report scheduler; the existing SQLAlchemy pool remains the global DB limit.
"""
import asyncio
from functools import partial
import anyio


class DBWorker:
    def __init__(self, limit=3):
        self.limiter = anyio.CapacityLimiter(limit)

    async def __call__(self, fn, *args, **kwargs):
        # Starlette can cancel an entire stream via an AnyIO cancellation scope.
        # Do not abandon a transaction, or release its admission lock early.
        with anyio.CancelScope(shield=True):
            task = asyncio.create_task(anyio.to_thread.run_sync(
                partial(fn, *args, **kwargs), limiter=self.limiter))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                # Native Task.cancel() bypasses AnyIO's scope shielding. Drain
                # the child before propagating cancellation to the caller.
                while not task.done():
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                if not task.cancelled():
                    task.exception()  # observe worker failure without masking cancellation
                raise
