import socket

from aiogram.client.session.aiohttp import AiohttpSession


class IPv4AiohttpSession(AiohttpSession):
    """Force Telegram API requests over IPv4 on hosts without IPv6 routing."""

    def __init__(self, proxy: str | None = None) -> None:
        super().__init__(proxy=proxy)
        self._connector_init["family"] = socket.AF_INET
