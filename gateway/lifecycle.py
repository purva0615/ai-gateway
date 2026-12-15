"""Best-effort bounded cleanup; startup and request failures still propagate."""
import asyncio
import logging

log = logging.getLogger('gateway')

async def close_resource(name, close, timeout=5.0):
    try:
        await asyncio.wait_for(close(), timeout=timeout)
    except Exception as exc:
        # Do not log exception messages: external connection details may be sensitive.
        log.warning('%s cleanup failed (%s)', name, type(exc).__name__)
        return False
    return True
