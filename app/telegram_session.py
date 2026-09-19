import socket

from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer


class IPv4AiohttpSession(AiohttpSession):
    """Force Telegram API requests over IPv4 on hosts without IPv6 routing."""

    def __init__(
        self,
        proxy: str | None = None,
        api_base_url: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        kwargs = {}
        if api_base_url:
            kwargs["api"] = TelegramAPIServer.from_base(api_base_url, is_local=True)
        super().__init__(proxy=proxy, timeout=timeout, **kwargs)
        self._connector_init["family"] = socket.AF_INET
