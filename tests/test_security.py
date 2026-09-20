import socket

import pytest

from app.security import UnsafeUrlError, validate_public_url


def test_validate_public_url_rejects_localhost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(socket.AF_INET, None, None, None, ("127.0.0.1", 80))])

    with pytest.raises(UnsafeUrlError, match="внутреннюю сеть"):
        validate_public_url("http://localhost/admin")


def test_validate_public_url_rejects_private_lan(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(socket.AF_INET, None, None, None, ("192.168.1.1", 80))])

    with pytest.raises(UnsafeUrlError, match="внутреннюю сеть"):
        validate_public_url("http://example.test/file.mp3")


def test_validate_public_url_accepts_public_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(socket.AF_INET, None, None, None, ("93.184.216.34", 443))])

    assert validate_public_url("https://example.com/video") == "https://example.com/video"


def test_validate_public_url_rejects_credentials() -> None:
    with pytest.raises(UnsafeUrlError, match="логином"):
        validate_public_url("https://user:pass@example.com/file")


def test_validate_public_url_can_allow_private_for_local_testing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(socket.AF_INET, None, None, None, ("127.0.0.1", 80))])

    assert validate_public_url("http://127.0.0.1:8000/file", allow_private=True) == "http://127.0.0.1:8000/file"
