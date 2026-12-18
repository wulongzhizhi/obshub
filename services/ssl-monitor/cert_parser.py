"""X.509 SSL certificate parser (PEM/CRT import) and remote TLS prober."""

from __future__ import annotations

import socket
import ssl
from datetime import datetime, timezone
from typing import Any

from cryptography import x509
from cryptography.x509.oid import ExtensionOID, NameOID


def _extract_attr(name: x509.Name, oid: x509.ObjectIdentifier) -> str:
    attrs = name.get_attributes_for_oid(oid)
    return str(attrs[0].value) if attrs else ""


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_status(days_left: int, warn_days: int = 30) -> str:
    if days_left < 0:
        return "expired"
    if days_left <= warn_days:
        return "expiring_soon"
    return "normal"


def parse_x509_cert(cert: x509.Certificate) -> dict[str, Any]:
    subject_cn = _extract_attr(cert.subject, NameOID.COMMON_NAME)
    issuer_cn = _extract_attr(cert.issuer, NameOID.COMMON_NAME) or _extract_attr(cert.issuer, NameOID.ORGANIZATION_NAME)

    sans: list[str] = []
    try:
        ext = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME)
        sans = [str(v) for v in ext.value.get_values_for_type(x509.DNSName)]
    except x509.ExtensionNotFound:
        pass

    not_before = _to_utc(getattr(cert, "not_valid_before_utc", cert.not_valid_before))
    not_after = _to_utc(getattr(cert, "not_valid_after_utc", cert.not_valid_after))
    now = datetime.now(timezone.utc)
    days_left = int((not_after - now).total_seconds() // 86400)

    primary_domain = subject_cn or (sans[0] if sans else "unknown")
    return {
        "domain": primary_domain,
        "san_list": sans,
        "issuer": issuer_cn or "Unknown Issuer",
        "serial_number": format(cert.serial_number, "x"),
        "valid_from": not_before.isoformat(),
        "valid_to": not_after.isoformat(),
        "days_left": days_left,
        "status": compute_status(days_left),
    }


def parse_pem_bytes(pem_data: bytes | str) -> dict[str, Any]:
    """Parse the leaf certificate from a PEM/CRT payload (fullchain supported)."""
    raw = pem_data.encode("utf-8") if isinstance(pem_data, str) else pem_data
    marker = b"-----BEGIN CERTIFICATE-----"
    idx = raw.find(marker)
    if idx < 0:
        raise ValueError("未检测到有效的 PEM 证书内容（缺少 -----BEGIN CERTIFICATE-----）")
    cert = x509.load_pem_x509_certificate(raw[idx:])
    return parse_x509_cert(cert)


def probe_remote_tls(hostname: str, port: int = 443, sni_name: str | None = None, timeout: float = 6.0) -> dict[str, Any]:
    """Connect to a remote TLS endpoint and parse its leaf X.509 certificate."""
    host = hostname.strip()
    if not host:
        raise ValueError("hostname 不能为空")
    sni = (sni_name or host).strip()

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    with socket.create_connection((host, int(port)), timeout=timeout) as sock:
        with ctx.wrap_socket(sock, server_hostname=sni) as tls_sock:
            der_bytes = tls_sock.getpeercert(binary_form=True)
            if not der_bytes:
                raise ValueError("远端未返回 TLS 证书")
            cert = x509.load_der_x509_certificate(der_bytes)
            info = parse_x509_cert(cert)
            info["domain"] = host
            info["port"] = int(port)
            info["sni_name"] = sni
            return info
