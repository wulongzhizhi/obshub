"""Optional signatures for two custom bot webhook protocols."""
import base64
import hmac
import os
import stat
import time
from urllib.parse import quote, unquote_plus, urlsplit, urlunsplit

KEY_FILES = {"dingtalk":"RD_DINGTALK_SIGN_SECRET_FILE", "feishu":"RD_FEISHU_SIGN_SECRET_FILE"}


def signing_key(kind):
    setting = KEY_FILES.get(kind)
    if not setting or setting not in os.environ:
        return None
    try:
        fd = os.open(os.environ[setting], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 16384:
                raise ValueError()
            value = stream.read(16385).rstrip(b"\r\n")
            if not value or len(value) > 16384 or any(c < 33 or c > 126 for c in value):
                raise ValueError()
        return value
    except (OSError, ValueError):
        raise ValueError("bot_signing_secret_unavailable") from None


def sign(kind, url, body):
    key = signing_key(kind)
    if key is None:
        return url, body
    now = time.time_ns()
    timestamp = str(now // (1_000_000 if kind == "dingtalk" else 1_000_000_000))
    material = timestamp.encode("ascii") + b"\n" + key
    if kind == "feishu":
        mac = base64.b64encode(hmac.digest(material, b"", "sha256")).decode("ascii")
        return url, {**body, "timestamp":timestamp, "sign":mac}
    mac = base64.b64encode(hmac.digest(key, material, "sha256")).decode("ascii")
    parts = urlsplit(url)
    # Retain the webhook's opaque access token and any other caller-supplied encoding verbatim.
    query = [pair for pair in parts.query.split("&")
             if pair and unquote_plus(pair.partition("=")[0]) not in {"timestamp", "sign"}]
    query.extend(["timestamp="+timestamp, "sign="+quote(mac, safe="")])
    return urlunsplit(parts._replace(query="&".join(query))), body
