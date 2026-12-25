"""Nothing private leaves the PC: scan everything bound for the public repo or
the external coding model.

The repository is PUBLIC. Before the builder pushes anything, every published
text is scanned: each added line of the complete diff (code, tests, fixtures),
the commit message, the pull request title and body and the agent's summary.
The same scan cleans the brief before it is given to the coding model, so only
what the fix needs leaves the PC.

What counts as private:
- secrets: API keys and tokens of the usual providers, private keys, JWTs,
  passwords in assignments;
- personal identifiers: e-mail addresses (except reserved example domains and
  known no-reply addresses), phone numbers, personal Windows/Unix home paths;
- the owner's own terms: a local list (``private-terms.txt`` in the builder
  folder, never committed: names of family and contacts, places, accounts),
  plus this PC's user name, computer name and the owner's git e-mail.

Run on the host by trusted code; the candidate change is only read as text.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

_SECRETS = (
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("Anthropic key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{32,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    (
        "GitHub token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})"),
    ),
    ("AWS key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abpors]-[A-Za-z0-9\-]{10,}")),
    (
        "JWT",
        re.compile(
            r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"
        ),
    ),
    (
        "password",
        re.compile(
            r"(?i)\b(?:password|passwd|pwd|secret|api_key|apikey|token)\b\s*[:=]\s*"
            r"['\"][^'\"\s]{8,}['\"]"
        ),
    ),
)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@([A-Za-z0-9\-]+\.)+[A-Za-z]{2,}\b")
_SAFE_EMAIL_DOMAINS = (
    "example.com",
    "example.org",
    "example.net",
    "example.test",
    "test",
    "invalid",
    "localhost",
    "anthropic.com",
    "users.noreply.github.com",
)
# A mobile number (India: 6-9 then nine digits) or an international number;
# never inside identifiers, UUIDs or longer digit runs.
_PHONE = re.compile(
    r"(?<![\w\-.])(?:"
    r"(?:\+91[\s\-]?)?[6-9]\d{4}[\s\-]?\d{5}"
    r"|\+\d{1,3}[\s\-]?\d{2,4}[\s\-]?\d{3,4}[\s\-]?\d{3,4}"
    r")(?![\w\-.])"
)
_FAKE_MARKERS = re.compile(
    r"(?i)fake|test|example|dummy|synthetic|fictional|placeholder|not-a|sample|xxxx|redacted|changeme"
)
_HOME_PATH = re.compile(r"(?i)(?:[a-z]:\\users\\|/home/|/users/)([^\\/\s'\"`]+)")
_GENERIC_HOMES = {
    "<user>",
    "user",
    "username",
    "public",
    "default",
    "runner",
    "you",
    "me",
    "claude",
}


@dataclass(frozen=True, slots=True)
class Finding:
    where: str
    kind: str
    sample: str  # redacted: never the full value


def _redact(value: str) -> str:
    value = value.strip()
    return value[:3] + "…" if len(value) > 3 else "…"


def _email_ok(address: str) -> bool:
    domain = address.rsplit("@", 1)[-1].casefold()
    return any(domain == d or domain.endswith("." + d) for d in _SAFE_EMAIL_DOMAINS)


def _phone_like(value: str) -> bool:
    digits = re.sub(r"\D", "", value)
    if len(digits) < 10:
        return False
    # Counters, timestamps and version numbers rarely start with a mobile
    # prefix; a run of one digit is test noise.
    return len(set(digits)) > 2


class PrivateDataScanner:
    def __init__(self, terms: Iterable[str] = ()) -> None:
        cleaned = sorted(
            {t.strip() for t in terms if t and len(t.strip()) >= 3},
            key=len,
            reverse=True,
        )
        self._terms = cleaned
        self._term_re = (
            re.compile(
                r"(?i)(?<![\w])("
                + "|".join(re.escape(t) for t in cleaned)
                + r")(?![\w])"
            )
            if cleaned
            else None
        )

    @classmethod
    def for_this_pc(
        cls, folder: Path, *, repo: Path | None = None
    ) -> PrivateDataScanner:
        """The owner's local list plus this PC's own identifiers."""

        terms: list[str] = []
        listed = folder / "private-terms.txt"
        try:
            for line in listed.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    terms.append(line)
        except OSError:
            pass
        for name in ("USERNAME", "USER", "COMPUTERNAME"):
            value = os.environ.get(name, "")
            if value and value.casefold() not in _GENERIC_HOMES:
                terms.append(value)
        if repo is not None:
            try:
                email = subprocess.run(
                    ["git", "config", "user.email"],
                    cwd=repo,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                ).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                email = ""
            if email and not _email_ok(email):
                terms.append(email)
        return cls(terms)

    def scan(self, text: str, where: str) -> list[Finding]:
        found: list[Finding] = []
        for kind, pattern in _SECRETS:
            for match in pattern.finditer(text):
                if kind == "password" and _FAKE_MARKERS.search(match.group(0)):
                    continue
                found.append(Finding(where, kind, _redact(match.group(0))))
        for match in _EMAIL.finditer(text):
            if not _email_ok(match.group(0)):
                found.append(Finding(where, "e-mail address", _redact(match.group(0))))
        for match in _PHONE.finditer(text):
            if _phone_like(match.group(0)):
                found.append(Finding(where, "phone number", _redact(match.group(0))))
        for match in _HOME_PATH.finditer(text):
            if (
                match.group(1).casefold() not in _GENERIC_HOMES
                and len(match.group(1)) > 1
            ):
                found.append(
                    Finding(where, "personal folder path", _redact(match.group(0)))
                )
        if self._term_re is not None:
            for match in self._term_re.finditer(text):
                found.append(
                    Finding(where, "owner's private term", _redact(match.group(0)))
                )
        return found

    def scan_diff(self, patch: str) -> list[Finding]:
        """Every added line of a unified diff, with the file it lands in."""

        found: list[Finding] = []
        current = "diff"
        for line in patch.splitlines():
            if line.startswith("+++ "):
                current = line[4:].removeprefix("b/").strip()
                found.extend(self.scan(current, "file name"))
            elif line.startswith("+") and not line.startswith("+++"):
                found.extend(self.scan(line[1:], current))
        return found

    def redact(self, text: str) -> str:
        """The text with every finding replaced, for input to the coding model."""

        def blank(pattern: re.Pattern[str], label: str, keep=None) -> None:
            nonlocal text

            def sub(match: re.Match[str]) -> str:
                return match.group(0) if keep and keep(match) else f"<{label}>"

            text = pattern.sub(sub, text)

        for kind, pattern in _SECRETS:
            blank(pattern, kind)
        blank(_EMAIL, "email", keep=lambda m: _email_ok(m.group(0)))
        blank(_PHONE, "phone", keep=lambda m: not _phone_like(m.group(0)))
        blank(
            _HOME_PATH,
            "path",
            keep=lambda m: (
                m.group(1).casefold() in _GENERIC_HOMES or len(m.group(1)) <= 1
            ),
        )
        if self._term_re is not None:
            blank(self._term_re, "private")
        return text
