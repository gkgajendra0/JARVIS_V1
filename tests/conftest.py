"""Suite-wide test isolation."""

import os

import pytest


@pytest.fixture(autouse=True)
def _restore_process_environment():
    """Code under test may legitimately write os.environ (for example the
    production entrypoint's daily defaults); no test may leak that into the
    next one."""

    saved = dict(os.environ)
    yield
    if os.environ != saved:
        os.environ.clear()
        os.environ.update(saved)


@pytest.fixture(autouse=True)
def _no_version_watch_state(monkeypatch):
    """Supervisor tests start fake JARVIS processes; the version watch would
    record them in the real improvement folder. Tests of the watch build it
    directly with their own paths."""

    monkeypatch.setenv("JARVIS_VERSION_WATCH", "off")
