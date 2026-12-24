"""Authentication adapter for Nightingale (n9e).

Supports two seamless authentication modes so yxl-slim can run behind either:
  1. Nightingale Bearer JWT passthrough (zero Go modification required!):
     Validates `Authorization: Bearer <n9e_access_token>` against Nightingale's
     `/api/n9e/self/profile` + `/api/n9e/busi-groups` with a short TTL cache.
  2. HMAC-signed gateway headers (`X-N9E-User`, `X-N9E-User-Id`, `X-N9E-Busi-Groups`,
     `X-N9E-Is-Admin`, `X-N9E-Timestamp`, `X-N9E-Signature`).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Mapping


class AuthError(Exception):
    def __init__(self, message: str, status: int = 401):
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class UnifiedActor:
    user_id: int
    username: str
    is_admin: bool
    busi_group_ids: tuple[int, ...]
    auth_mode: str = "gateway"
    roles: tuple[str, ...] = ()

    def to_legacy_actor(self) -> dict:
        """Build a dict compatible with engine/logdata.py scope helpers."""
        return {
            "id": self.user_id,
            "username": self.username,
            "role": "admin" if self.is_admin else "member",
            "roles": list(self.roles),
            "scope": "all" if self.is_admin else "busi_group",
            "busi_group_ids": list(self.busi_group_ids),
            "auth_mode": self.auth_mode,
        }

    def sql_scope_clause(self, alias: str = "s") -> tuple[str, list]:
        if self.is_admin:
            return "1=1", []
        if not self.busi_group_ids:
            return "1=0", []
        placeholders = ",".join("?" for _ in self.busi_group_ids)
        return f"{alias}.busi_group_id IN ({placeholders})", list(self.busi_group_ids)


_TOKEN_CACHE_LOCK = threading.Lock()
_TOKEN_CACHE: dict[str, tuple[float, UnifiedActor]] = {}


def _canonical_payload(user_id: str, username: str, is_admin: str, groups: str, ts: str) -> bytes:
    return f"{user_id}|{username}|{is_admin}|{groups}|{ts}".encode("utf-8")


def sign_headers(
    user_id: int,
    username: str,
    is_admin: bool,
    busi_group_ids: list[int],
    secret: str,
    timestamp: int | None = None,
) -> dict[str, str]:
    ts = str(int(timestamp if timestamp is not None else time.time()))
    uid = str(user_id)
    adm = "1" if is_admin else "0"
    grps = ",".join(str(g) for g in busi_group_ids)
    sig = hmac.new(
        secret.encode("utf-8"),
        _canonical_payload(uid, username, adm, grps, ts),
        hashlib.sha256,
    ).hexdigest()
    return {
        "X-N9E-User-Id": uid,
        "X-N9E-User": username,
        "X-N9E-Is-Admin": adm,
        "X-N9E-Busi-Groups": grps,
        "X-N9E-Timestamp": ts,
        "X-N9E-Signature": sig,
    }


def _n9e_get_json(url: str, bearer: str, timeout: float = 4.0) -> dict:
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {bearer}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        # v0.4.2: 统一面向用户的鉴权错误文案为 ObsHub（观澜）
        if exc.code in (401, 403):
            raise AuthError("ObsHub 登录态已失效，请重新登录", 401) from exc
        raise AuthError(f"校验 ObsHub 登录态失败 (HTTP {exc.code})", 502) from exc
    except Exception as exc:
        raise AuthError(f"无法连接 ObsHub 认证服务: {exc}", 502) from exc


def _authenticate_n9e_bearer(token: str) -> UnifiedActor:
    base_url = os.environ.get("N9E_BASE_URL", "").rstrip("/")
    if not base_url:
        raise AuthError("未配置 N9E_BASE_URL，无法校验 ObsHub Bearer Token", 401)

    key = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = time.time()
    with _TOKEN_CACHE_LOCK:
        cached = _TOKEN_CACHE.get(key)
        if cached and cached[0] > now:
            return cached[1]

    prof = _n9e_get_json(f"{base_url}/api/n9e/self/profile", token)
    if prof.get("err"):
        raise AuthError(f"ObsHub 认证失败: {prof.get('err')}", 401)
    dat = prof.get("dat") or {}
    user_id = int(dat.get("id") or 0)
    username = str(dat.get("username") or "").strip()
    if not username or user_id <= 0:
        raise AuthError("无法识别 ObsHub 用户身份", 401)

    roles = [str(r).strip() for r in (dat.get("roles") or []) if str(r).strip()]
    is_admin = "Admin" in roles or username == "root"

    bg_ids: list[int] = []
    try:
        bg_resp = _n9e_get_json(f"{base_url}/api/n9e/busi-groups?limit=200", token)
        for item in bg_resp.get("dat") or []:
            if isinstance(item, dict) and item.get("id") is not None:
                bg_ids.append(int(item["id"]))
    except AuthError:
        pass

    actor = UnifiedActor(
        user_id=user_id,
        username=username,
        is_admin=is_admin,
        busi_group_ids=tuple(sorted(set(bg_ids))),
        auth_mode="n9e_jwt",
        roles=tuple(roles),
    )
    with _TOKEN_CACHE_LOCK:
        _TOKEN_CACHE[key] = (now + 30.0, actor)
    return actor


def authenticate_request(
    headers: Mapping[str, str],
    *,
    secret: str | None = None,
    max_skew_seconds: int = 300,
) -> UnifiedActor:
    norm = {k.lower(): v.strip() for k, v in headers.items()}

    # Mode 1: Nightingale Bearer JWT passthrough (from browser logged into Nightingale)
    auth_header = norm.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return _authenticate_n9e_bearer(token)

    # Mode 2: HMAC-signed gateway headers
    shared_secret = secret if secret is not None else os.environ.get("N9E_BRIDGE_SECRET", "")
    username = norm.get("x-n9e-user", "")
    uid_raw = norm.get("x-n9e-user-id", "")
    is_admin_raw = norm.get("x-n9e-is-admin", "0")
    groups_raw = norm.get("x-n9e-busi-groups", "")
    ts_raw = norm.get("x-n9e-timestamp", "")
    sig = norm.get("x-n9e-signature", "")

    if not username or not uid_raw:
        raise AuthError("请先登录 ObsHub（缺少 Authorization: Bearer Token 或 X-N9E-User 头）", 401)

    if shared_secret:
        if not ts_raw or not sig:
            raise AuthError("缺少网关签名或时间戳 (X-N9E-Signature / X-N9E-Timestamp)", 401)
        try:
            ts = int(ts_raw)
        except ValueError as exc:
            raise AuthError("无效的 X-N9E-Timestamp", 401) from exc
        if abs(int(time.time()) - ts) > max_skew_seconds:
            raise AuthError("网关身份签名已过期", 401)
        expected = hmac.new(
            shared_secret.encode("utf-8"),
            _canonical_payload(uid_raw, username, is_admin_raw, groups_raw, ts_raw),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, sig):
            raise AuthError("网关身份签名校验失败", 401)

    try:
        user_id = int(uid_raw)
    except ValueError as exc:
        raise AuthError("无效的 X-N9E-User-Id", 400) from exc

    group_ids: list[int] = []
    if groups_raw:
        for part in groups_raw.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                group_ids.append(int(part))
            except ValueError as exc:
                raise AuthError(f"无效的业务组 ID: {part}", 400) from exc

    return UnifiedActor(
        user_id=user_id,
        username=username,
        is_admin=is_admin_raw in {"1", "true", "True"},
        busi_group_ids=tuple(sorted(set(group_ids))),
        auth_mode="gateway_hmac",
    )
