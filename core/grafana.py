"""Read-only Grafana proxy client for Prometheus (PromQL), Loki (LogQL), and alert rules."""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any

from . import secrets, shield


class GrafanaClient:
    """Strictly read-only Grafana client (requires a Viewer service-account token)."""

    def __init__(self, base_url: str, token: str, *, loki_uid: str = "", prom_uid: str = "") -> None:
        if not base_url.startswith(("https://", "http://")):
            raise ValueError(f"Invalid Grafana URL: {base_url!r}")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.loki_uid = loki_uid
        self.prom_uid = prom_uid

    def _get(self, path: str, params: dict[str, Any] | None = None, *, timeout: int = 30) -> Any:
        url = f"{self.base_url}{path}"
        if params:
            url += f"?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/json",
                "User-Agent": "iris-agent/0.1",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            raise RuntimeError(f"Grafana GET {path} failed: {secrets.redact(str(exc))[:200]}") from exc

    def list_datasources(self) -> list[dict[str, Any]]:
        raw = self._get("/api/datasources") or []
        return [{"uid": d.get("uid"), "name": d.get("name"), "type": d.get("type")} for d in raw]

    def list_dashboards(self, *, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"type": "dash-db", "limit": min(limit, 50)}
        if query:
            params["query"] = query
        raw = self._get("/api/search", params) or []
        return [{"uid": d.get("uid"), "title": d.get("title"), "url": d.get("url")} for d in raw]

    def alert_rules(self) -> list[dict[str, Any]]:
        raw = self._get("/api/v1/provisioning/alert-rules") or []
        return [
            {"uid": r.get("uid"), "title": r.get("title"), "folder": r.get("folderUID")}
            for r in raw[:50]
        ]

    def prom_query(self, query: str, *, datasource_uid: str = "") -> dict[str, Any]:
        uid = datasource_uid or self.prom_uid
        if not uid:
            raise ValueError("Prometheus datasource UID is required")
        return self._get(f"/api/datasources/proxy/uid/{uid}/api/v1/query", {"query": query})

    def loki_query(
        self,
        logql: str,
        *,
        limit: int = 50,
        start_ns: str = "",
        end_ns: str = "",
        datasource_uid: str = "",
    ) -> list[str]:
        uid = datasource_uid or self.loki_uid
        if not uid:
            raise ValueError("Loki datasource UID is required")
        params: dict[str, Any] = {"query": logql, "limit": min(limit, 200)}
        if start_ns:
            params["start"] = start_ns
        if end_ns:
            params["end"] = end_ns
        data = self._get(f"/api/datasources/proxy/uid/{uid}/loki/api/v1/query_range", params)
        lines: list[str] = []
        for stream in (data.get("data") or {}).get("result") or []:
            for _, line in stream.get("values") or []:
                lines.append(shield.mask_pii(secrets.redact(str(line)))[:400])
        return lines[:limit]
