"""The private-data scan in front of the public repository and the coding model."""

from __future__ import annotations

from jarvis.improvement.privacy import PrivateDataScanner


def _kinds(text, terms=()):
    return sorted({f.kind for f in PrivateDataScanner(terms).scan(text, "t")})


def test_secrets_identifiers_and_owner_terms_are_found():
    assert _kinds("key = 'AIza" + "x" * 35 + "'") == ["Google API key"]
    assert _kinds("token ghp_" + "a" * 36) == ["GitHub token"]
    assert _kinds("-----BEGIN RSA PRIVATE KEY-----") == ["private key"]
    assert _kinds('password = "hunter2hunter2"') == ["password"]
    assert _kinds("mail ravi.k@gmail.com") == ["e-mail address"]
    assert _kinds("call 98765 43210 or +91 9876543210") == ["phone number"]
    assert _kinds(r"C:\Users\ravik\AppData\x") == ["personal folder path"]
    assert _kinds("ask Asha Verma about it", ["Asha Verma"]) == ["owner's private term"]


def test_ordinary_code_and_fictional_data_pass():
    clean = [
        'uuid.UUID("00000036-0000-0000-c000-000000000046")',
        'api_key="fictional-test-key-123"',
        "author = noreply@anthropic.com and a@example.com",
        r"C:\Users\<user>\AppData and C:\Users\x\AppData",
        "elapsed = 1234567890123",
        "Co-Authored-By: Claude <noreply@anthropic.com>",
    ]
    for line in clean:
        assert _kinds(line) == [], line


def test_diff_scan_reads_only_added_lines_and_names_the_file():
    patch = (
        "diff --git a/tests/t.py b/tests/t.py\n--- a/tests/t.py\n+++ b/tests/t.py\n"
        "@@ -1 +1,2 @@\n-old = 'Asha Verma'\n+new = 'Asha Verma'\n"
    )
    found = PrivateDataScanner(["Asha Verma"]).scan_diff(patch)
    assert [(f.where, f.kind) for f in found] == [
        ("tests/t.py", "owner's private term")
    ]
    assert all("Asha" not in f.sample[3:] for f in found)  # samples are redacted


def test_redact_keeps_the_brief_useful():
    text = "Asha Verma said open notepad; log at C:\\Users\\ravik\\x; mail a@gmail.com"
    out = PrivateDataScanner(["Asha Verma"]).redact(text)
    assert "Asha" not in out and "ravik" not in out and "gmail" not in out
    assert "open notepad" in out


def test_this_pc_terms(tmp_path, monkeypatch):
    (tmp_path / "private-terms.txt").write_text("# names\nAsha Verma\n\nXy\n")
    monkeypatch.setenv("USERNAME", "ravik")
    scanner = PrivateDataScanner.for_this_pc(tmp_path)
    assert _kinds_with(scanner, "hello ravik") == ["owner's private term"]
    assert _kinds_with(scanner, "Asha Verma") == ["owner's private term"]
    assert _kinds_with(scanner, "Xy") == []  # too short to be a term


def _kinds_with(scanner, text):
    return sorted({f.kind for f in scanner.scan(text, "t")})
