from __future__ import annotations

import subprocess
import sys

from jarvis.performance.cpu_threads import (
    CPU_THREAD_DEFAULTS,
    apply_cpu_thread_defaults,
)


def test_unset_or_blank_values_are_filled():
    env = {"KMP_BLOCKTIME": " "}
    assert apply_cpu_thread_defaults(env) == CPU_THREAD_DEFAULTS
    assert env == CPU_THREAD_DEFAULTS


def test_explicit_owner_value_wins():
    env = {"OMP_NUM_THREADS": "4"}
    applied = apply_cpu_thread_defaults(env)
    assert "OMP_NUM_THREADS" not in applied
    assert env["OMP_NUM_THREADS"] == "4"


def test_production_module_does_not_import_torch_before_main():
    # The OpenMP runtime reads the settings once, when PyTorch is first imported.
    code = (
        "import sys, jarvis.voice.production_runtime; "
        "raise SystemExit(int('torch' in sys.modules))"
    )
    result = subprocess.run([sys.executable, "-c", code], check=False, timeout=120)
    assert result.returncode == 0
