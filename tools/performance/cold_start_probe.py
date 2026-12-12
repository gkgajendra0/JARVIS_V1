"""Reproducible cold-start probe: each sample runs in a fresh Python process.

Measures, with and without the startup prewarm:

* ``contextual_grounding`` - AppEntityResolver for "Okay. Close it." with the real
  recent turns from the 2026-12-12 Windows log (contains "jardín"), the request
  that stalled 8.2 s on the acceptance PC.
* ``first_authorization`` - the first ROUTINE capability authorization through the
  real CapabilityAuthorityBroker: real OPA binary, real Step-3 policy, real SQLite
  audit store (in a temporary directory), fake Windows session evidence.

Usage: python cold_start_probe.py --samples 5 [--json out.json]
Requires JARVIS_OPA_PATH (or the managed OPA) for the authorization probe.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"

_GROUNDING = """
import sys, time, json
sys.path.insert(0, {src!r})
t0 = time.perf_counter()
from jarvis.hands.app_catalog import InstalledApp, AppCatalogError
from jarvis.hands.entities import AppEntityResolver
apps = tuple(InstalledApp(display_name=n, app_id=f"id{{i}}") for i, n in
             enumerate(["Calculator", "Notepad", "Paint", "Microsoft Edge"]))
class Cat:
    def entries(self): return apps
    def resolve(self, q):
        for a in apps:
            if a.display_name.casefold() == q.casefold(): return a
        raise AppCatalogError(q)
prewarm_ms = 0.0
if {prewarm}:
    from jarvis.voice.runtime_prewarm import warm_romanizer
    p0 = time.perf_counter(); warm_romanizer(); prewarm_ms = (time.perf_counter() - p0) * 1000
recent = ("Jarvis stop. Open calculator.", "Jarvis, what is the capital of Japan?",
          "jardín", "Jalves, open Notepad.")
t1 = time.perf_counter()
try:
    AppEntityResolver(Cat()).resolve("Calculator", latest_user_text="Okay. Close it.",
        recent_user_texts=recent, evidence="Close it")
except Exception:
    pass
print(json.dumps({{"request_ms": (time.perf_counter() - t1) * 1000, "prewarm_ms": prewarm_ms}}))
"""

_AUTHORITY = """
import sys, time, json, types
sys.path.insert(0, {src!r})
from jarvis.authority.session import AuthoritySession
from jarvis.authority.types import ActionAttributes
from jarvis.capabilities.authority_bridge import CapabilityAuthorityBroker
from jarvis.capabilities.execution import PreparedCapability
from jarvis.capabilities.models import CapabilityRequest
from jarvis.performance import stages
broker = CapabilityAuthorityBroker(session_provider=types.SimpleNamespace(
    current_session=lambda: AuthoritySession(session_id="wts:1", windows_session_id=1,
        windows_user_sid_hash=None, active_unlocked=True, generation=0,
        created_at_monotonic=1.0)))
request = CapabilityRequest(session_id="probe", capability_key="system:audio",
    operation="set_master_volume", parameters={{"percent": 30}})
prepared = PreparedCapability(request=request, target={{"device": "default"}},
    parameters={{"percent": 30}}, material_summary="Set volume", attributes=ActionAttributes(),
    execution_payload={{}})
prewarm_ms = 0.0
if {prewarm}:
    p0 = time.perf_counter(); broker.prewarm(); prewarm_ms = (time.perf_counter() - p0) * 1000
timer = stages.StageTimer("probe")
t1 = time.perf_counter()
with stages.bound(timer):
    authorized = broker.authorize(prepared)
    broker.consume(authorized)
first_ms = (time.perf_counter() - t1) * 1000
t2 = time.perf_counter()
warm_timer = stages.StageTimer("probe")
with stages.bound(warm_timer):
    broker.consume(broker.authorize(prepared))
second_ms = (time.perf_counter() - t2) * 1000
broker.close()
print(json.dumps({{"request_ms": first_ms, "prewarm_ms": prewarm_ms, "warm_ms": second_ms,
                  "stages": timer.stages, "warm_stages": warm_timer.stages}}))
"""


def _sample(template: str, prewarm: bool, env: dict[str, str]) -> dict:
    code = textwrap.dedent(template).format(src=str(SRC), prewarm=prewarm)
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    if out.returncode != 0:
        return {
            "error": out.stderr.strip().splitlines()[-1] if out.stderr else "failed"
        }
    return json.loads(out.stdout.strip().splitlines()[-1])


def _pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--json", type=Path, default=None)
    args = parser.parse_args()
    results: dict[str, dict] = {}
    with tempfile.TemporaryDirectory() as tmp:
        env = {
            **os.environ,
            "JARVIS_AUTHORITY_AUDIT_DB": str(Path(tmp) / "audit.sqlite3"),
        }
        for name, template in (
            ("contextual_grounding", _GROUNDING),
            ("first_authorization", _AUTHORITY),
        ):
            for prewarm in (False, True):
                samples = [_sample(template, prewarm, env) for _ in range(args.samples)]
                ok = [item for item in samples if "error" not in item]
                key = f"{name}:{'prewarmed' if prewarm else 'cold'}"
                values = [item["request_ms"] for item in ok]
                results[key] = {
                    "n": len(ok),
                    "errors": [item["error"] for item in samples if "error" in item],
                    "p50_ms": _pct(values, 0.5) if values else None,
                    "p95_ms": _pct(values, 0.95) if values else None,
                    "prewarm_p50_ms": _pct([i["prewarm_ms"] for i in ok], 0.5)
                    if ok
                    else None,
                    "samples": ok,
                }
                print(
                    f"{key:42} n={len(ok)} p50={results[key]['p50_ms']} "
                    f"p95={results[key]['p95_ms']} prewarm_p50={results[key]['prewarm_p50_ms']}"
                )
    if args.json:
        args.json.write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
