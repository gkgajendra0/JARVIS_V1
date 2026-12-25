"""The protected core: paths the self-improvement loop may never change alone.

A change to any of these needs the owner's explicit approval: the owner adds
the label ``owner-approved-protected-change`` to the pull request; the
``protected-paths`` check (tools/ci/check_protected_paths.py) fails without it.
No agent or automation adds that label. Kept free of imports so CI can read it
without installing JARVIS.

Why a label and not GitHub code-owner review: pull requests are opened from
the owner's own account, and GitHub does not let an author approve their own
pull request, so a code-owner rule would block every change here for good.
"""

PROTECTED_PATHS = (
    "evals/",
    "src/jarvis/improvement/scoreboard.py",
    "src/jarvis/improvement/proposal.py",
    "src/jarvis/improvement/protected.py",
    "tools/ci/check_protected_paths.py",
    ".github/",
    "src/jarvis/authority/",
    "policies/",
    "src/jarvis/model_routing/budget.py",
    "src/jarvis/model_routing/operational_budget.py",
    "src/jarvis/self_repair/",
    "src/jarvis/promotion/",
    # Desktop execution, confirmation and outcome verification (review
    # 25 Dec): what decides whether a step runs, needs the owner's yes, and
    # whether a task is really done.
    "src/jarvis/operator/",
    "src/jarvis/capabilities/desktop_interact.py",
    "src/jarvis/voice/desktop_tool.py",
    "src/jarvis/voice/hands_transaction.py",
    "src/jarvis/computer/desktop_engine.py",
    "src/jarvis/computer/hcu_engine.py",
    # The self-improvement machinery itself (review 25 Dec, second round):
    # builder, sandbox, privacy scan, notices, watch and the trusted checks,
    # the sandbox image, the activation script and the release controls.
    "src/jarvis/improvement/",
    "tools/builder/",
    "tools/ci/",
    "tools/windows/Register-JarvisImprovementBuilder.ps1",
    "src/jarvis/dev_supervisor.py",
    "src/jarvis/dev_control.py",
)

OWNER_APPROVAL_LABEL = "owner-approved-protected-change"


def protected_changes(paths: list[str] | tuple[str, ...]) -> list[str]:
    """The changed paths that fall under the protected core."""

    def norm(path: str) -> str:
        # Windows checkouts are case-insensitive: "Evals/x" lands in evals/.
        path = path.replace("\\", "/")
        while path.startswith("./"):  # a "./" prefix, not the characters
            path = path[2:]
        return path.lstrip("/").casefold()

    return [
        path
        for path in paths
        if any(
            norm(path) == norm(p) or norm(path).startswith(norm(p))
            for p in PROTECTED_PATHS
            if p
        )
    ]
