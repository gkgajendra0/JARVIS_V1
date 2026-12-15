"""Explicit owner reconciliation of an uncertain paid Hands reservation (lab only).

A paid request whose outcome is genuinely unknown (timeout, dropped connection,
an undocumented status) leaves its reservation ``uncertain`` and blocks further
paid admission until the owner reconciles it from the provider's own record.

Without ``--reservation`` this only LISTS uncertain reservations of the budget.
With it, ONE reservation is settled from the evidence you supply:

* ``--basis provider_usage_record`` with the token counts from the provider's
  usage record, or
* ``--basis provider_confirmed_unbilled_http_status`` with zero tokens, when the
  provider's record shows the request failed with HTTP 400/500 (documented as
  not charged: ai.google.dev/gemini-api/docs/billing).

Nothing is erased: the reservation and the evidence stay in the audit table.
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict, replace


def main(argv: list[str] | None = None, *, config=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--budget-id", default=None)
    parser.add_argument("--reservation", default=None)
    parser.add_argument("--basis", default=None)
    parser.add_argument("--note", default="")
    parser.add_argument("--input-tokens", type=int, default=None)
    parser.add_argument("--output-tokens", type=int, default=None)
    args = parser.parse_args(argv)
    if config is None:
        raise SystemExit("run through practical_acceptance_lab.py --paid-reconcile")

    from jarvis.model_routing.budget import PaidBudgetGovernor, read_paid_budget_status
    from jarvis.model_routing.runtime import build_production_routing_runtime

    routing = build_production_routing_runtime(config)
    try:
        budget_id = args.budget_id or config.gemini_fallback.budget_id
        status = read_paid_budget_status(routing.store, budget_id)
        if status is None:
            print(f"No paid budget {budget_id} in this lab store.")
            return 2
        governor = PaidBudgetGovernor(
            routing.store,
            config=replace(
                config.gemini_fallback,
                budget_id=budget_id,
                ceiling_inr_minor=status.ceiling_inr_minor,
            ),
            clock=time.time,
        )
        print("Budget before:", json.dumps(asdict(status), default=str))
        uncertain = governor.uncertain_reservations()
        print(
            json.dumps(
                {"budget_id": budget_id, "uncertain": uncertain}, indent=2, default=str
            )
        )
        if args.reservation is None:
            print("Listing only: nothing changed.")
            return 0
        if args.input_tokens is None or args.output_tokens is None:
            raise SystemExit("--input-tokens and --output-tokens are required")
        if min(args.input_tokens, args.output_tokens) < 0:
            raise SystemExit("token counts cannot be negative")
        if args.basis == "provider_confirmed_unbilled_http_status" and (
            args.input_tokens or args.output_tokens
        ):
            raise SystemExit("an unbilled HTTP 400/500 is settled with zero tokens")
        governor.reconcile_uncertain(
            reservation_id=args.reservation,
            usage={
                "input_tokens": args.input_tokens,
                "output_tokens": args.output_tokens,
            },
            evidence={"basis": args.basis, "note": args.note},
        )
        after = read_paid_budget_status(routing.store, budget_id)
        print("Budget after:", json.dumps(asdict(after), default=str))
        return 0
    finally:
        import asyncio

        asyncio.run(routing.aclose())
