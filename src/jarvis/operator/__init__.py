"""The JARVIS operator: one background agent that carries out a PC goal.

Owner decision 24 Dec 2026, after the operator bench (tools/operator_bench):
the voice model no longer drives every click. It hands the whole goal to the
operator, which works in the background (look, decide, act, check) while the
owner keeps talking; the owner's words steer or stop it. Every step still runs
through the governed ``desktop_interact`` capability (Authority, permits,
audit, the spoken yes for consequential steps). The operator only decides.
"""
