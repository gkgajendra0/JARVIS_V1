"""Run one TV goal end-to-end from the command line.

For the owner / Codex to test live on the Windows PC after the camera, TV
address and Gemini key are set:

    python -m jarvis.tv "open Crunchyroll and play Dragon Ball Z"
    python -m jarvis.tv "turn the TV volume down"

It prints a JSON transcript of every step and the final status. It never gets
past a sign-in, payment or PIN screen; it stops and says so.
"""

from __future__ import annotations

import json
import sys

from jarvis.tv.config import load_tv_config
from jarvis.tv.models import TvAgentError
from jarvis.tv.session import open_session


def _ask(reason: str) -> bool:
    try:
        answer = input(f"Confirm paid action - {reason}? [y/N]: ")
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().casefold() in {"y", "yes"}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print('usage: python -m jarvis.tv "<what to do on the TV>"')
        return 2
    goal = " ".join(args).strip()
    config = load_tv_config()
    if not config.enabled:
        print(
            json.dumps(
                {
                    "ok": False,
                    "status": "disabled",
                    "message": "TV control is off (JARVIS_TV_CONTROL_ENABLED=0).",
                }
            )
        )
        return 2
    try:
        session = open_session(config, confirm=_ask)
    except TvAgentError as exc:
        print(json.dumps({"ok": False, "status": "error", "message": str(exc)}))
        return 2
    try:
        result = session.agent.run(goal)
    finally:
        session.close()
    print(json.dumps(result.as_dict(), indent=2))
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
