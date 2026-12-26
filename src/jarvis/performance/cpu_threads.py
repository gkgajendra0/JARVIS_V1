"""Stop idle OpenMP worker threads from busy-waiting between camera frames.

PyTorch's CPU operations use an OpenMP pool whose workers keep spinning for a while
after each parallel region. Person detection prepares a frame every 100 ms, so the
workers never went to sleep. Measured on the owner PC (26 Dec 2026, i5-10400F, same
camera workload): JARVIS idled at a median 54% of the whole CPU, and at 16% with
these three values. The calculations are the same; only the thread count and the
waiting behaviour change.
"""

from __future__ import annotations

import os
from collections.abc import MutableMapping

CPU_THREAD_DEFAULTS = {
    "OMP_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "KMP_BLOCKTIME": "0",
}


def apply_cpu_thread_defaults(
    environ: MutableMapping[str, str] | None = None,
) -> dict[str, str]:
    """Fill unset thread settings; a value the owner set explicitly wins.

    Must run before PyTorch is first imported: the OpenMP runtime reads these once.
    """

    env = os.environ if environ is None else environ
    applied = {
        name: value
        for name, value in CPU_THREAD_DEFAULTS.items()
        if not str(env.get(name, "")).strip()
    }
    env.update(applied)
    return applied
