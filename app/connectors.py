"""Connector contract and simulation implementations.

Real platform adapters are intentionally not marked certified until they pass the required
publish -> verify live URL -> status -> delete run on permitted test instances.
"""
from __future__ import annotations
import hashlib
import json
import os
from typing import Any
from . import store
from .security import sign_webhook
from .settings import SIMULATION_MODE

CORE_CONNECTORS = ["discourse", "lemmy", "devto", "ghost", "signed_webhook", "assisted"]

DEFAULT_MANIFESTS: dict[str, dict[str, Any]] = {
    "discourse": {"key":"discourse","version":"0.1.0","tier":"native","auth":"api_key","instance_param":"base_url","surfaces":[{"key":"topic","content_types":["text","image","video_link"],"spec":{"title_max_chars":255,"body_max_chars":32000,"links_allowed":True}}],"rate_limits":{"per_connection":{"requests":60,"per_seconds":60}},"capabilities":["publish","status","delete"],"error_map":{"429":"PLATFORM_RATE_LIMIT","422":"PLATFORM_CONTENT_REJECTED","401":"CONNECTION_AUTH_EXPIRED"}},
    "lemmy": {"key":"lemmy","version":"0.1.0","tier":"native","auth":"bot_token","instance_param":"base_url","surfaces":[{"key":"post","content_types":["text","image","video_link"],"spec":{"title_max_chars":200,"body_max_chars":10000,"links_allowed":True}}],"rate_limits":{"per_connection":{"requests":30,"per_seconds":60}},"capabilities":["publish","status","delete"],"error_map":{"429":"PLATFORM_RATE_LIMIT","401":"CONNECTION_AUTH_EXPIRED"}},
    "devto": {"key":"devto","version":"0.1.0","tier":"native","auth":"api_key","instance_param":"base_url","surfaces":[{"key":"article","content_types":["text","image"],"spec":{"title_max_chars":120,"body_max_chars":100000,"links_allowed":True}}],"rate_limits":{"per_connection":{"requests":10,"per_seconds":60}},"capabilities":["publish","status","delete"],"error_map":{"429":"PLATFORM_RATE_LIMIT","401":"CONNECTION_AUTH_EXPIRED"}},
    "ghost": {"key":"ghost","version":"0.1.0","tier":"native","auth":"api_key","instance_param":"base_url","surfaces":[{"key":"post","content_types":["text","image"],"spec":{"title_max_chars":300,"body_max_chars":100000,"links_allowed":True}}],"rate_limits":{"per_connection":{"requests":30,"per_seconds":60}},"capabilities":["publish","status","delete"],"error_map":{"429":"PLATFORM_RATE_LIMIT","401":"CONNECTION_AUTH_EXPIRED"}},
    "signed_webhook": {"key":"signed_webhook","version":"0.1.0","tier":"protocol","auth":"api_key","instance_param":"base_url","surfaces":[{"key":"webhook","content_types":["text","image","video_link"],"spec":{"title_max_chars":500,"body_max_chars":100000,"links_allowed":True}}],"rate_limits":{"per_connection":{"requests":60,"per_seconds":60}},"capabilities":["publish","status","delete"],"error_map":{"429":"PLATFORM_RATE_LIMIT","401":"CONNECTION_AUTH_EXPIRED"}},
    "assisted": {"key":"assisted","version":"0.1.0","tier":"assisted","auth":"none","instance_param":"base_url","surfaces":[{"key":"manual_pack","content_types":["text","image","video_link"],"spec":{"title_max_chars":500,"body_max_chars":100000,"links_allowed":True}}],"rate_limits":{"per_connection":{"requests":999999,"per_seconds":60}},"capabilities":["build_assist_pack"],"error_map":{}},
}

SHARED_ERRORS = {
    "DEST_SPEC_VIOLATION": {"retryable":False,"meaning":"Content breaks destination format limits."},
    "DEST_RULE_FREQUENCY_CAP": {"retryable":True,"meaning":"Frequency cap reached; reschedule after the cap window."},
    "CONNECTION_AUTH_EXPIRED": {"retryable":False,"meaning":"Reconnect the destination account."},
    "PLATFORM_RATE_LIMIT": {"retryable":True,"meaning":"Back off using the platform reset time."},
    "PLATFORM_QUOTA_EXHAUSTED": {"retryable":True,"meaning":"Reschedule for the next quota window."},
    "PLATFORM_CONTENT_REJECTED": {"retryable":False,"meaning":"Review the platform rejection."},
    "PLATFORM_UNAVAILABLE": {"retryable":True,"meaning":"Retry and stop after five consecutive failures."},
    "CONNECTOR_DISABLED": {"retryable":False,"meaning":"Connector kill switch is on."},
}


def _validate(rendition: dict[str, Any], destination: dict[str, Any], connection: dict[str, Any]) -> dict[str, Any]:
    violations: list[dict[str, str]] = []
    platform_key = str(destination.get("platform_key", destination.get("connector_key", "discourse"))).lower()
    manifest = DEFAULT_MANIFESTS.get(platform_key, DEFAULT_MANIFESTS.get(str(destination.get("connector_key", "discourse")), DEFAULT_MANIFESTS["discourse"]))
    surface_key = destination.get("surface") or manifest["surfaces"][0]["key"]
    surface = next((s for s in manifest["surfaces"] if s["key"] == surface_key), manifest["surfaces"][0])
    spec = surface["spec"]
    title = str(rendition.get("title", ""))
    body = str(rendition.get("text", rendition.get("body", "")))
    if len(title) > spec.get("title_max_chars", 100000):
        violations.append({"code":"DEST_SPEC_VIOLATION","field":"title","reason":f"Title length {len(title)} exceeds limit {spec['title_max_chars']}"})
    if len(body) > spec.get("body_max_chars", 1000000):
        violations.append({"code":"DEST_SPEC_VIOLATION","field":"text","reason":f"Body length {len(body)} exceeds limit {spec['body_max_chars']}"})
    content_type = rendition.get("content_type", "text")
    if content_type not in surface.get("content_types", ["text"]):
        violations.append({"code":"DEST_SPEC_VIOLATION","field":"content_type","reason":f"Content type {content_type!r} is unsupported"})
    has_link = bool(rendition.get("url")) or "http://" in body or "https://" in body
    if has_link and not spec.get("links_allowed", True):
        violations.append({"code":"DEST_SPEC_VIOLATION","field":"url","reason":"Links are not allowed at this destination"})

    # Per-destination rules are intentionally checked before every simulated publish.
    if destination.get("self_promo_allowed") is False and rendition.get("is_promotional"):
        violations.append({"code":"DEST_RULE_SELF_PROMO_BLOCKED","field":"is_promotional","reason":"Destination does not allow self-promotion"})
    if destination.get("disclosure_required") and not rendition.get("ai_disclosure"):
        violations.append({"code":"DEST_RULE_AI_DISCLOSURE_REQUIRED","field":"ai_disclosure","reason":"Destination requires AI-content disclosure"})
    if destination.get("link_policy") == "no_links" and has_link:
        violations.append({"code":"DEST_RULE_LINK_POLICY","field":"url","reason":"Destination policy prohibits links"})
    if destination.get("connector_disabled"):
        violations.append({"code":"CONNECTOR_DISABLED","field":"connector_key","reason":"Destination connector is disabled"})
    # MVP frequency cap uses the caller-provided signal; persistent event-window counting is a next implementation step.
    if destination.get("frequency_cap_reached"):
        violations.append({"code":"DEST_RULE_FREQUENCY_CAP","field":"frequency_cap","reason":"Frequency cap reached; reschedule after its window"})
    return {"ok": not violations, "violations": violations}


def invoke(connector_key: str, method: str, payload: dict[str, Any]) -> dict[str, Any]:
    key = connector_key.lower()
    if key not in DEFAULT_MANIFESTS:
        raise ConnectorError("CONNECTOR_DISABLED", f"Unknown connector: {connector_key}", retryable=False)
    if method not in {"validate", "publish", "get_status", "delete", "fetch_metrics", "refresh_auth", "build_assist_pack"}:
        raise ConnectorError("METHOD_NOT_SUPPORTED", f"Unsupported method: {method}", retryable=False)
    if key == "assisted" and method not in {"validate", "build_assist_pack"}:
        raise ConnectorError("METHOD_NOT_SUPPORTED", "The assisted connector generates a ready-to-post pack; it does not auto-publish.", retryable=False)
    rendition = payload.get("rendition") or {}
    destination = payload.get("destination") or {}
    connection = payload.get("connection") or {}
    if method == "validate":
        return _validate(rendition, destination, connection)
    if method == "publish":
        if key == "assisted":
            raise ConnectorError("METHOD_NOT_SUPPORTED", "Use build_assist_pack for assisted destinations.", retryable=False)
        if not SIMULATION_MODE:
            raise ConnectorError("PLATFORM_UNAVAILABLE", "Real provider adapter is not enabled in this starter build.", retryable=True)
        validation = _validate(rendition, destination, connection)
        if not validation["ok"]:
            raise ConnectorError(validation["violations"][0]["code"], "Rendition blocked by validation or destination rules.", retryable=False, details=validation["violations"])
        idem = str(payload.get("idempotency_key", "")).strip()
        if not idem:
            raise ConnectorError("IDEMPOTENCY_KEY_REQUIRED", "publish requires idempotency_key", retryable=False)
        post = store.create_post(key, idem, {"rendition":rendition,"destination":destination,"fingerprint":hashlib.sha256(json.dumps(rendition,sort_keys=True).encode()).hexdigest()})
        base_url = str(destination.get("url", "http://mock.local")).rstrip("/")
        return {"platform_post_id":post["platform_post_id"],"live_url":f"{base_url}/mock-posts/{post['platform_post_id']}","status":post["status"],"simulation":True}
    if method == "get_status":
        post = store.get_post(str(payload.get("platform_post_id", "")))
        if not post:
            raise ConnectorError("PLATFORM_CONTENT_REJECTED", "Unknown simulated post id", retryable=False)
        base_url = str(destination.get("url", "http://mock.local")).rstrip("/")
        return {"status":post["status"],"live_url":f"{base_url}/mock-posts/{post['platform_post_id']}","simulation":True}
    if method == "delete":
        post_id = str(payload.get("platform_post_id", ""))
        if not store.set_post_status(post_id, "deleted"):
            raise ConnectorError("PLATFORM_CONTENT_REJECTED", "Unknown simulated post id", retryable=False)
        return {"deleted":True,"simulation":True}
    if method == "fetch_metrics":
        return {"views":0,"likes":0,"comments":0,"shares":0,"saves":0,"watch_time_s":0,"clicks":0,"simulation":True}
    if method == "refresh_auth":
        from datetime import datetime, timedelta, timezone
        return {"expires_at":(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat(),"simulation":True}
    if method == "build_assist_pack":
        url = str(destination.get("url", ""))
        return {"files":[],"caption":str(rendition.get("text", rendition.get("body", ""))),"deep_link":url,
                "checklist":["Confirm destination rules","Review links and media rights","Add AI disclosure if required","Publish manually","Record final URL"],"simulation":True}
    raise ConnectorError("METHOD_NOT_SUPPORTED", f"Unsupported method: {method}", retryable=False)


class ConnectorError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False, details: Any = None):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.details = details


def manifest_for(connector_key: str) -> dict[str, Any]:
    if connector_key not in DEFAULT_MANIFESTS:
        raise KeyError(connector_key)
    return DEFAULT_MANIFESTS[connector_key]
