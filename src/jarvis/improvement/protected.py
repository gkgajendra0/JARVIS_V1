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
    "tools/ci/owner_approval.py",
    ".github/",
    "src/jarvis/authority/",
    "policies/",
    "src/jarvis/model_routing/budget.py",
    "src/jarvis/model_routing/operational_budget.py",
    "src/jarvis/self_repair/",
    "src/jarvis/promotion/",
)

OWNER_APPROVAL_LABEL = "owner-approved-protected-change"


def protected_changes(paths: list[str] | tuple[str, ...]) -> list[str]:
    """The changed paths that fall under the protected core."""

    return [
        path
        for path in paths
        if any(path == p or path.startswith(p) for p in PROTECTED_PATHS if p)
    ]
