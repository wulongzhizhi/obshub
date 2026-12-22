"""X.509 SSL certificate parser (PEM/CRT import) and remote TLS prober."""

from __future__ import annotations

import ipaddress
import socket
import ssl
from datetime import datetime, timezone
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes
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


def _match_dns_pattern(hostname: str, pattern: str) -> bool:
    h = hostname.strip().lower().rstrip(".")
    p = pattern.strip().lower().rstrip(".")
    if not h or not p:
        return False
    if h == p:
        return True
    if p.startswith("*."):
        suffix = p[2:]
        if "." in h and h.endswith("." + suffix):
            prefix = h[: -(len(suffix) + 1)]
            return bool(prefix) and "." not in prefix
    return False


def check_san_match(hostname: str, san_list: list[str], subject_cn: str = "") -> bool:
    """Return True if hostname matches any SAN entry (or subject CN when SAN is empty)."""
    target = (hostname or "").strip().lower()
    if not target:
        return True
    candidates = san_list if san_list else ([subject_cn] if subject_cn else [])
    return any(_match_dns_pattern(target, item) for item in candidates)


def parse_x509_cert(cert: x509.Certificate) -> dict[str, Any]:
    subject_cn = _extract_attr(cert.subject, NameOID.COMMON_NAME)
    issuer_cn = _extract_attr(cert.issuer, NameOID.COMMON_NAME) or _extract_attr(cert.issuer, NameOID.ORGANIZATION_NAME)

    sans: list[str] = []
    try:
        ext = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME)
        sans = [str(v) for v in ext.value.get_values_for_type(x509.DNSName)]
        ip_sans = [str(v) for v in ext.value.get_values_for_type(x509.IPAddress)]
        sans.extend(ip_sans)
    except x509.ExtensionNotFound:
        pass

    not_before = _to_utc(cert.not_valid_before_utc if hasattr(cert, "not_valid_before_utc") else cert.not_valid_before)
    not_after = _to_utc(cert.not_valid_after_utc if hasattr(cert, "not_valid_after_utc") else cert.not_valid_after)
    now = datetime.now(timezone.utc)
    total_sec = (not_after - now).total_seconds()
    days_left = int(total_sec // 86400)
    hours_left = int(total_sec // 3600)

    fp_raw = cert.fingerprint(hashes.SHA256()).hex().upper()
    fp_colon = ":".join(fp_raw[i : i + 2] for i in range(0, len(fp_raw), 2))

    primary_domain = subject_cn or (sans[0] if sans else "unknown")
    return {
        "domain": primary_domain,
        "subject_cn": subject_cn,
        "san_list": sans,
        "issuer": issuer_cn or "Unknown Issuer",
        "serial_number": format(cert.serial_number, "x"),
        "fingerprint_sha256": fp_colon,
        "valid_from": not_before.isoformat(),
        "valid_to": not_after.isoformat(),
        "days_left": days_left,
        "hours_left": hours_left,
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


def probe_remote_tls(hostname: str, port: int = 443, sni_name: str | None = None, timeout: float = 5.0) -> dict[str, Any]:
    """Connect to a remote TLS endpoint and parse its leaf X.509 certificate."""
    host = hostname.strip()
    if not host:
        raise ValueError("hostname 不能为空")
    sni = (sni_name or host).strip()

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    try:
        ipaddress.ip_address(sni)
        server_hostname = None
    except ValueError:
        server_hostname = sni

    with socket.create_connection((host, int(port)), timeout=timeout) as sock:
        with ctx.wrap_socket(sock, server_hostname=server_hostname) as tls_sock:
            der_bytes = tls_sock.getpeercert(binary_form=True)
            if not der_bytes:
                raise ValueError("远端未返回 TLS 证书")
            cert = x509.load_der_x509_certificate(der_bytes)
            info = parse_x509_cert(cert)
            info["domain"] = host
            info["port"] = int(port)
            info["sni_name"] = sni
            info["san_match"] = check_san_match(sni, info["san_list"], info.get("subject_cn", ""))
            return info
