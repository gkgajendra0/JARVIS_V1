"""Explicit pytest plugin: reject external sockets during offline qualification.

Run with PYTHONPATH=src;tests and pytest -p offline_network_guard. MockTransport
and local test servers remain usable; no provider connection is permitted.
"""

import socket

_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex
_resolve = socket.getaddrinfo


def _local(address):
    host = address[0] if isinstance(address, tuple) else address
    return host in ("localhost", "127.0.0.1", "::1")


def pytest_configure(config):
    def connect(sock, address):
        if not _local(address):
            raise RuntimeError("offline qualification blocks external sockets")
        return _connect(sock, address)

    def connect_ex(sock, address):
        if not _local(address):
            raise RuntimeError("offline qualification blocks external sockets")
        return _connect_ex(sock, address)

    def resolve(host, *args, **kwargs):
        if host not in (None, "localhost", "127.0.0.1", "::1"):
            raise RuntimeError("offline qualification blocks external DNS")
        return _resolve(host, *args, **kwargs)

    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    socket.getaddrinfo = resolve


def pytest_unconfigure(config):
    socket.socket.connect = _connect
    socket.socket.connect_ex = _connect_ex
    socket.getaddrinfo = _resolve
