import ipaddress
import socket
from urllib.parse import urlsplit


class UnsafeUrlError(ValueError):
    pass


def validate_public_url(url: str, *, allow_private: bool = False) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        raise UnsafeUrlError("Разрешены только http/https ссылки.")
    if parsed.username or parsed.password:
        raise UnsafeUrlError("Ссылки с логином или паролем не принимаю.")
    host = parsed.hostname
    if not host:
        raise UnsafeUrlError("В ссылке нет корректного домена.")
    if allow_private:
        return url

    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, parsed.port or 443)}
    except socket.gaierror as exc:
        raise UnsafeUrlError("Не смогла проверить адрес сайта.") from exc

    for raw_address in addresses:
        ip = ipaddress.ip_address(raw_address)
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise UnsafeUrlError("Эта ссылка ведет во внутреннюю сеть или на локальный адрес.")
    return url
