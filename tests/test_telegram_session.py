import socket

from app.telegram_session import IPv4AiohttpSession


def test_ipv4_session_sets_connector_family() -> None:
    session = IPv4AiohttpSession()
    assert session._connector_init["family"] == socket.AF_INET
    assert session.api is not None


def test_ipv4_session_accepts_proxy() -> None:
    session = IPv4AiohttpSession(proxy="http://127.0.0.1:10810")

    assert session._connector_init["family"] == socket.AF_INET


def test_ipv4_session_accepts_local_api_base_url() -> None:
    session = IPv4AiohttpSession(api_base_url="http://127.0.0.1:8081", timeout=240)

    assert session.api.is_local is True
    assert session.api.base == "http://127.0.0.1:8081/bot{token}/{method}"
    assert session.timeout == 240
