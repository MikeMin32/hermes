"""HTTP client for the VM Control Hermes proxy API.

The transport is injectable so tests never open a socket. The default transport
does not follow redirects, so the bearer token stays on the configured host.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from http.client import HTTPConnection, HTTPSConnection
from typing import Any
from urllib.parse import urlparse

Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]


class VmControlProxyError(Exception):
    """A failed call to VM Control. The message never includes the token."""

    def __init__(self, status: int | None) -> None:
        super().__init__("VM Control request failed")
        self.status = status


def urllib_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float = 20,
) -> tuple[int, bytes]:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise VmControlProxyError(None)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    connection_cls = HTTPSConnection if parsed.scheme == "https" else HTTPConnection
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    connection = connection_cls(parsed.hostname, port, timeout=timeout)
    try:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        payload = response.read()
        return response.status, payload
    finally:
        connection.close()


class VmControlProxyClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        transport: Transport | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._token = token
        self._transport = transport or urllib_transport

    async def list_proxies(self) -> list[dict[str, Any]]:
        status, payload = await self._send("GET", "/api/integrations/hermes/proxies", None)
        if status != 200:
            raise VmControlProxyError(status)
        parsed = _json_body(payload)
        if not isinstance(parsed, list) or any(not isinstance(item, dict) for item in parsed):
            raise VmControlProxyError(status)
        return parsed

    async def create_draft(self, proxy_id: str, name: str, renewal_date: str) -> None:
        expected = {"id": proxy_id, "reminderName": name, "renewalDate": renewal_date}
        status, payload = await self._send(
            "POST", "/api/integrations/hermes/proxies", json.dumps(expected).encode()
        )
        if status != 201:
            raise VmControlProxyError(status)
        saved = _json_body(payload)
        if (
            not isinstance(saved, dict)
            or saved.get("draft") is not True
            or any(saved.get(k) != v for k, v in expected.items())
        ):
            raise VmControlProxyError(status)

    async def patch_name(self, proxy_id: str, name: str) -> None:
        status, payload = await self._send(
            "PATCH", f"/api/integrations/hermes/proxies/{proxy_id}",
            json.dumps({"reminderName": name}).encode(),
        )
        if status != 200:
            raise VmControlProxyError(status)
        saved = _json_body(payload)
        if (
            not isinstance(saved, dict)
            or saved.get("id") != proxy_id
            or saved.get("reminderName") != name
        ):
            raise VmControlProxyError(status)

    async def patch_renewal(self, proxy_id: str, renewal_date: str | None) -> None:
        body = json.dumps({"renewalDate": renewal_date}).encode()
        status, payload = await self._send(
            "PATCH",
            f"/api/integrations/hermes/proxies/{proxy_id}",
            body,
        )
        if status != 200:
            raise VmControlProxyError(status)

        # A gateway may serve a login page with HTTP 200. Only accept the
        # VM Control response for this exact proxy and calendar date.
        saved = _json_body(payload)
        if (
            not isinstance(saved, dict)
            or saved.get("id") != proxy_id
            or "renewalDate" not in saved
            or saved["renewalDate"] != renewal_date
        ):
            raise VmControlProxyError(status)

    async def list_subscriptions(self) -> list[dict[str, Any]]:
        status, payload = await self._send(
            "GET", "/api/integrations/hermes/subscriptions", None
        )
        if status != 200:
            raise VmControlProxyError(status)
        parsed = _json_body(payload)
        if not isinstance(parsed, list) or any(not isinstance(item, dict) for item in parsed):
            raise VmControlProxyError(status)
        return parsed

    async def create_subscription(
        self, subscription_id: str, name: str, category: str, expiration_date: str | None
    ) -> dict[str, Any]:
        body = {
            "id": subscription_id,
            "displayName": name,
            "category": category,
            "expirationDate": expiration_date,
        }
        status, payload = await self._send(
            "POST", "/api/integrations/hermes/subscriptions", json.dumps(body).encode()
        )
        if status != 201:
            raise VmControlProxyError(status)
        saved = _json_body(payload)
        if not isinstance(saved, dict) or saved.get("id") != subscription_id:
            raise VmControlProxyError(status)
        if saved.get("displayName") != name or saved.get("expirationDate") != expiration_date:
            raise VmControlProxyError(status)
        return saved

    async def patch_subscription(
        self, subscription_id: str, fields: dict[str, Any]
    ) -> dict[str, Any]:
        status, payload = await self._send(
            "PATCH",
            f"/api/integrations/hermes/subscriptions/{subscription_id}",
            json.dumps(fields).encode(),
        )
        if status != 200:
            raise VmControlProxyError(status)
        saved = _json_body(payload)
        if not isinstance(saved, dict) or saved.get("id") != subscription_id:
            raise VmControlProxyError(status)
        for key, value in fields.items():
            if key == "updatedAt":
                continue
            if saved.get(key) != value:
                raise VmControlProxyError(status)
        return saved

    async def _send(
        self,
        method: str,
        path: str,
        body: bytes | None,
    ) -> tuple[int, bytes]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            return await asyncio.to_thread(
                self._transport, method, f"{self._base}{path}", headers, body
            )
        except VmControlProxyError:
            raise
        except Exception as exc:
            raise VmControlProxyError(None) from exc


def _json_body(payload: bytes) -> Any:
    try:
        return json.loads(payload.decode() or "null")
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise VmControlProxyError(None) from exc
