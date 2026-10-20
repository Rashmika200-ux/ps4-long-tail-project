"""Explicitly local mock-provider adapter. Never calls real platform URLs."""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any

import requests

from . import store
from .settings import MOCK_PROVIDER_MODE

_PROVIDER_ENVS = {
    "discourse": ("MOCK_DISCOURSE_URL", "http://mock-discourse:8080"),
    "devto": ("MOCK_DEVTO_URL", "http://mock-devto:8080"),
    "signed_webhook": (
        "MOCK_SIGNED_WEBHOOK_URL",
        "http://mock-signed-webhook:8080",
    ),
}


class MockProviderError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.details = details or {}


def enabled_for(connector_key: str) -> bool:
    return MOCK_PROVIDER_MODE and connector_key in _PROVIDER_ENVS


def provider_url(connector_key: str) -> str:
    if connector_key not in _PROVIDER_ENVS:
        raise MockProviderError(
            "CONNECTOR_DISABLED", "No local mock is configured for this connector."
        )
    env_name, default_url = _PROVIDER_ENVS[connector_key]
    value = os.getenv(env_name, default_url).strip().rstrip("/")
    if not value.startswith("http://") or not value.split("/")[2].split(":")[0].startswith("mock-"):
        raise MockProviderError(
            "CONNECTOR_DISABLED",
            "Mock adapter URL must use an internal mock service hostname.",
        )
    return value


def request_fingerprint(
    rendition: dict[str, Any], destination: dict[str, Any]
) -> str:
    canonical = json.dumps(
        {"rendition": rendition, "destination": destination},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _request(
    method: str,
    url: str,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    accepted: tuple[int, ...] = (200,),
) -> dict[str, Any]:
    try:
        response = requests.request(
            method, url, json=body, headers=headers or {}, timeout=8
        )
    except requests.RequestException as exc:
        raise MockProviderError(
            "PLATFORM_UNAVAILABLE",
            "Local mock provider could not be reached.",
            retryable=True,
            details={"exception_type": type(exc).__name__},
        ) from exc

    try:
        data = response.json()
    except ValueError:
        data = {}

    if response.status_code not in accepted:
        status = response.status_code
        if status in (401, 403):
            code, retryable = "CONNECTION_AUTH_EXPIRED", False
        elif status == 429:
            code, retryable = "PLATFORM_RATE_LIMIT", True
        elif status in (400, 409, 422):
            code, retryable = "PLATFORM_CONTENT_REJECTED", False
        elif status == 404:
            code, retryable = "PLATFORM_CONTENT_REJECTED", False
        else:
            code, retryable = "PLATFORM_UNAVAILABLE", True

        details = {"http_status": status}
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            details["retry_after"] = retry_after
        raise MockProviderError(
            code, f"Mock provider returned HTTP {status}.", retryable, details
        )

    if not isinstance(data, dict):
        raise MockProviderError(
            "PLATFORM_UNAVAILABLE", "Mock provider returned a non-object JSON response.",
            retryable=True,
        )
    return data


def publish(
    connector_key: str,
    idempotency_key: str,
    rendition: dict[str, Any],
    destination: dict[str, Any],
) -> dict[str, Any]:
    fingerprint = request_fingerprint(rendition, destination)
    existing = store.get_mock_provider_post_by_key(idempotency_key)
    if existing:
        if existing["request_hash"] != fingerprint:
            raise MockProviderError(
                "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST",
                "The idempotency key was reused with a different request.",
            )
        return existing["response"]

    base = provider_url(connector_key)
    data = _request(
        "POST",
        f"{base}/posts",
        {"rendition": rendition, "destination": destination},
        {"Idempotency-Key": idempotency_key},
        accepted=(200, 201),
    )
    required = {"platform_post_id", "live_url", "status"}
    if not required.issubset(data):
        raise MockProviderError(
            "PLATFORM_UNAVAILABLE",
            "Mock provider response is missing required publication fields.",
            retryable=True,
            details={"missing_fields": sorted(required - set(data))},
        )

    normalized = {
        "platform_post_id": str(data["platform_post_id"]),
        "live_url": str(data["live_url"]),
        "status": str(data["status"]),
    }
    try:
        store.save_mock_provider_post(
            connector_key=connector_key,
            idempotency_key=idempotency_key,
            request_hash=fingerprint,
            provider_url=base,
            response=normalized,
        )
    except ValueError as exc:
        raise MockProviderError(
            "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST", str(exc)
        ) from exc
    return normalized


def get_status(record: dict[str, Any]) -> dict[str, Any]:
    post_id = record["platform_post_id"]
    data = _request(
        "GET", f"{record['provider_url']}/posts/{post_id}"
    )
    status = str(data.get("status", ""))
    live_url = str(data.get("live_url", record["response"].get("live_url", "")))
    store.update_mock_provider_post_status(post_id, status)
    return {"status": status, "live_url": live_url}


def delete(record: dict[str, Any]) -> dict[str, Any]:
    post_id = record["platform_post_id"]
    data = _request(
        "DELETE", f"{record['provider_url']}/posts/{post_id}"
    )
    if data.get("deleted") is not True:
        raise MockProviderError(
            "PLATFORM_UNAVAILABLE",
            "Mock provider did not confirm deletion.",
            retryable=True,
        )
    store.update_mock_provider_post_status(post_id, "deleted")
    return {"deleted": True}
