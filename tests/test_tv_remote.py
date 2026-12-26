from __future__ import annotations

import pytest

from jarvis.tv.remote import ALLOWED_KEY_CODES, TvRemote, resolve_key
from jarvis.vidaa.manual import VidaaManualError


class FakeClient:
    def __init__(self, *, apps=None, send_result=True, launch_result=True):
        self._apps = (
            apps
            if apps is not None
            else [
                {"name": "Crunchyroll", "appId": "cr1", "url": "u"},
                {"name": "Netflix", "appId": "nf1"},
            ]
        )
        self._send_result = send_result
        self._launch_result = launch_result
        self.connected = False
        self.sent: list[str] = []
        self.launched: list = []

    def connect(self, timeout: float = 10.0) -> bool:
        self.connected = True
        return True

    def send_key(self, code):
        self.sent.append(code)
        return self._send_result

    def get_apps(self):
        return self._apps

    def launch_app(self, payload):
        self.launched.append(payload)
        return self._launch_result

    def disconnect(self):
        self.connected = False


def test_resolve_key_accepts_friendly_and_code():
    assert resolve_key("down") == "KEY_DOWN"
    assert resolve_key("volume-up") == "KEY_VOLUME_UP"
    assert resolve_key("KEY_OK") == "KEY_OK"
    assert resolve_key("ok") in ALLOWED_KEY_CODES


def test_resolve_key_rejects_unknown():
    with pytest.raises(VidaaManualError):
        resolve_key("power")
    with pytest.raises(VidaaManualError):
        resolve_key("KEY_DELETE_ACCOUNT")


def test_send_key_maps_and_forwards():
    client = FakeClient()
    remote = TvRemote(client)
    assert remote.send_key("down") is True
    assert client.sent == ["KEY_DOWN"]


def test_send_key_rejects_disallowed_before_touching_client():
    client = FakeClient()
    remote = TvRemote(client)
    with pytest.raises(VidaaManualError):
        remote.send_key("power")
    assert client.sent == []


def test_launch_app_matches_case_insensitively_and_sends_descriptor():
    client = FakeClient()
    remote = TvRemote(client)
    assert remote.launch_app("crunchyroll") is True
    assert client.launched and client.launched[0]["name"] == "Crunchyroll"


def test_launch_app_unknown_raises():
    client = FakeClient()
    remote = TvRemote(client)
    with pytest.raises(VidaaManualError):
        remote.launch_app("Hulu")


def test_connect_failure_raises():
    class Dead(FakeClient):
        def connect(self, timeout: float = 10.0) -> bool:
            return False

    remote = TvRemote(Dead())
    with pytest.raises(VidaaManualError):
        remote.connect()
