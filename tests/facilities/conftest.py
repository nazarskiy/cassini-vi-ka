"""Block the network for every test in tests/facilities (OverpassClient gets an injected transport)."""

import socket

import pytest


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*args, **kwargs):
        raise RuntimeError("network access is blocked in tests/facilities")

    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    try:
        import httpx

        monkeypatch.setattr(httpx.Client, "send", _blocked)
        monkeypatch.setattr(httpx.AsyncClient, "send", _blocked)
    except ImportError:  # pragma: no cover
        pass
