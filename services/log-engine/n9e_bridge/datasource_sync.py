"""Automatic ES Index Pattern synchronization from yxl-slim to Nightingale.

When a LogStore is created or updated in yxl-slim, this hook registers the
corresponding Elasticsearch index pattern in Nightingale so that:
- Nightingale's native Log Explorer (/log/explorer) can query it immediately
- Nightingale's Alert Engine can create log alert rules against it directly
- Access stays aligned with the store's Nightingale BusiGroup
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass


@dataclass(frozen=True)
class SyncResult:
    ok: bool
    status_code: int
    detail: str


class NightingaleSyncClient:
    def __init__(
        self,
        base_url: str | None = None,
        service_user: str | None = None,
        service_pass: str | None = None,
        es_datasource_id: int | None = None,
        timeout: float = 5.0,
    ):
        self.base_url = (base_url or os.environ.get("N9E_BASE_URL", "")).rstrip("/")
        self.service_user = service_user or os.environ.get("N9E_SERVICE_USER", "")
        self.service_pass = service_pass or os.environ.get("N9E_SERVICE_PASS", "")
        raw_ds = es_datasource_id if es_datasource_id is not None else os.environ.get("N9E_ES_DATASOURCE_ID", "0")
        self.es_datasource_id = int(raw_ds or 0)
        self.timeout = timeout

    @property
    def enabled(self) -> bool:
        return bool(self.base_url and self.es_datasource_id > 0)

    def _auth_header(self) -> dict[str, str]:
        if not self.service_user:
            return {}
        token = base64.b64encode(f"{self.service_user}:{self.service_pass}".encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {token}"}

    def sync_index_pattern(
        self,
        *,
        store_name: str,
        index_pattern: str,
        busi_group_id: int,
        time_field: str = "ts",
    ) -> SyncResult:
        """Create or update an ES Index Pattern in Nightingale for a yxl LogStore."""
        if not self.enabled:
            return SyncResult(ok=True, status_code=0, detail="N9E_BASE_URL 或 N9E_ES_DATASOURCE_ID 未配置，跳过同步")

        payload = {
            "datasource_id": self.es_datasource_id,
            "name": f"yxl-{store_name}",
            "time_field": time_field,
            "allow_hide_system_indices": 0,
            "fields_format": "",
            "create_by": "yxl-slim",
            "note": f"Synced from yxl-slim store={store_name}, busi_group_id={busi_group_id}",
            "pattern": index_pattern,
        }
        url = f"{self.base_url}/v1/n9e/es-index-pattern"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", **self._auth_header()},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                return SyncResult(ok=200 <= resp.status < 300, status_code=resp.status, detail=body[:300])
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            return SyncResult(ok=False, status_code=exc.code, detail=detail)
        except Exception as exc:
            return SyncResult(ok=False, status_code=503, detail=str(exc))
