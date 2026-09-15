import socket

from app.telegram_session import IPv4AiohttpSession


def test_ipv4_session_sets_connector_family() -> None:
    session = IPv4AiohttpSession()
    assert session._connector_init["family"] == socket.AF_INET
