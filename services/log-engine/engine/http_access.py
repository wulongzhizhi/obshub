"""Validate the authority and browser Origin of a direct HTTP request."""

from http.client import HTTPMessage
from ipaddress import IPv4Address, IPv6Address
import re


Authority = tuple[str, int]
HTTP_PORT = 80
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
NUMERIC_HOST = re.compile(r"[0-9.]+")


def _parse_authority(value: str) -> Authority | None:
    if not value.isascii():
        return None
    if value.startswith("["):
        literal, closing_bracket, suffix = value[1:].partition("]")
        if not closing_bracket or (suffix and not suffix.startswith(":")) or "%" in literal:
            return None
        try:
            host = str(IPv6Address(literal))
        except ValueError:
            return None
        port = suffix[1:] if suffix else None
    else:
        name, separator, suffix = value.partition(":")
        host = name.lower()
        if NUMERIC_HOST.fullmatch(host):
            try:
                host = str(IPv4Address(host))
            except ValueError:
                return None
        else:
            domain = host.removesuffix(".")
            if len(domain) > 253 or not all(DNS_LABEL.fullmatch(label) for label in domain.split(".")):
                return None
        port = suffix if separator else None

    if port is None:
        return host, HTTP_PORT
    digits = port.lstrip("0")
    if not port.isdecimal() or len(digits) > 5:
        return None
    number = int(digits or "0")
    return (host, number) if number <= 65535 else None


def request_authority(headers: HTTPMessage, *, allow_nonlocal: bool) -> Authority | None:
    """Return the normalized host and effective port of one allowed Host field."""
    values = headers.get_all("Host", ())
    if len(values) != 1:
        return None
    authority = _parse_authority(values[0].strip(" \t"))
    if authority is None or (not allow_nonlocal and authority[0] not in LOCAL_HOSTS):
        return None
    return authority


def same_origin(headers: HTTPMessage, authority: Authority) -> bool:
    """Accept clients without Origin and browsers with a matching HTTP origin."""
    values = headers.get_all("Origin", ())
    if not values:
        return True
    if len(values) != 1:
        return False
    scheme, separator, value = values[0].strip(" \t").partition("://")
    return bool(separator and scheme.lower() == "http" and _parse_authority(value) == authority)
