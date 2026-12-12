"""Keep an executing atomic desktop worker inside its caller's transaction."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, TypeVar

_T = TypeVar("_T")


async def run_atomic_worker(
    function: Callable[..., _T], *args: Any, **kwargs: Any
) -> _T:
    """Cancellation prevents further actions but cannot abandon a running thread."""
    worker = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        # The caller owns the execution lock until this worker settles. A second
        # cancellation must not release that lock while native work is in flight.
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
