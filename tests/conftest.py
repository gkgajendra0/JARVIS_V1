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
