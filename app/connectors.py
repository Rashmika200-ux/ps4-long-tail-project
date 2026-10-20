"""Contract-shaped simulation connector dispatcher for the IncuBrix PS4 scaffold.

No real platform calls are made by this module. A connector remains uncertified until
its publish -> verify -> status -> delete flow has passed on an owned test instance or
an explicitly agreed sandbox and the evidence has been recorded.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from . import store
from . import mock_provider_adapter
from .settings import SIMULATION_MODE

CORE_CONNECTORS = ["discourse", "lemmy", "devto", "ghost", "signed_webhook", "assisted"]

DEFAULT_MANIFESTS: dict[str, dict[str, Any]] = {
    "discourse": {
        "key": "discourse", "version": "0.1.0", "tier": "native", "auth": "api_key",
        "instance_param": "base_url",
        "surfaces": [{"key": "topic", "content_types": ["text", "image", "video_link"],
                      "spec": {"title_max_chars": 255, "body_max_chars": 32000, "links_allowed": True}}],
        "rate_limits": {"per_connection": {"requests": 60, "per_seconds": 60}},
        "capabilities": ["publish", "status", "delete"],
        "error_map": {"429": "PLATFORM_RATE_LIMIT", "422": "PLATFORM_CONTENT_REJECTED", "401": "CONNECTION_AUTH_EXPIRED"},
    },
    "lemmy": {
        "key": "lemmy", "version": "0.1.0", "tier": "native", "auth": "bot_token",
        "instance_param": "base_url",
        "surfaces": [{"key": "post", "content_types": ["text", "image", "video_link"],
                      "spec": {"title_max_chars": 200, "body_max_chars": 10000, "links_allowed": True}}],
        "rate_limits": {"per_connection": {"requests": 30, "per_seconds": 60}},
        "capabilities": ["publish", "status", "delete"],
        "error_map": {"429": "PLATFORM_RATE_LIMIT", "401": "CONNECTION_AUTH_EXPIRED"},
    },
    "devto": {
        "key": "devto", "version": "0.1.0", "tier": "native", "auth": "api_key",
        "instance_param": "base_url",
        "surfaces": [{"key": "article", "content_types": ["text", "image"],
                      "spec": {"title_max_chars": 120, "body_max_chars": 100000, "links_allowed": True}}],
        "rate_limits": {"per_connection": {"requests": 10, "per_seconds": 60}},
        "capabilities": ["publish", "status", "delete"],
        "error_map": {"429": "PLATFORM_RATE_LIMIT", "401": "CONNECTION_AUTH_EXPIRED"},
    },
    "ghost": {
        "key": "ghost", "version": "0.1.0", "tier": "native", "auth": "api_key",
        "instance_param": "base_url",
        "surfaces": [{"key": "post", "content_types": ["text", "image"],
                      "spec": {"title_max_chars": 300, "body_max_chars": 100000, "links_allowed": True}}],
        "rate_limits": {"per_connection": {"requests": 30, "per_seconds": 60}},
        "capabilities": ["publish", "status", "delete"],
        "error_map": {"429": "PLATFORM_RATE_LIMIT", "401": "CONNECTION_AUTH_EXPIRED"},
    },
    "signed_webhook": {
        "key": "signed_webhook", "version": "0.1.0", "tier": "protocol", "auth": "api_key",
        "instance_param": "base_url",
        "surfaces": [{"key": "webhook", "content_types": ["text", "image", "video_link"],
                      "spec": {"title_max_chars": 500, "body_max_chars": 100000, "links_allowed": True}}],
        "rate_limits": {"per_connection": {"requests": 60, "per_seconds": 60}},
        "capabilities": ["publish", "status", "delete"],
        "error_map": {"429": "PLATFORM_RATE_LIMIT", "401": "CONNECTION_AUTH_EXPIRED"},
    },
    "assisted": {
        "key": "assisted", "version": "0.1.0", "tier": "assisted", "auth": "none",
        "instance_param": "base_url",
        "surfaces": [{"key": "manual_pack", "content_types": ["text", "image", "video_link"],
                      "spec": {"title_max_chars": 500, "body_max_chars": 100000, "links_allowed": True}}],
        "rate_limits": {"per_connection": {"requests": 1, "per_seconds": 60}},
        "capabilities": ["build_assist_pack"], "error_map": {},
    },
}

SHARED_ERRORS = {
    "DEST_SPEC_VIOLATION": {"retryable": False, "meaning": "Content breaks destination format limits."},
    "DEST_RULE_FREQUENCY_CAP": {"retryable": True, "meaning": "Frequency cap reached; reschedule after the cap window."},
    "CONNECTION_AUTH_EXPIRED": {"retryable": False, "meaning": "Reconnect the destination account."},
    "PLATFORM_RATE_LIMIT": {"retryable": True, "meaning": "Back off using the platform reset time."},
    "PLATFORM_QUOTA_EXHAUSTED": {"retryable": True, "meaning": "Reschedule for the next quota window."},
    "PLATFORM_CONTENT_REJECTED": {"retryable": False, "meaning": "Review the platform rejection."},
    "PLATFORM_UNAVAILABLE": {"retryable": True, "meaning": "Retry and stop after five consecutive failures."},
    "CONNECTOR_DISABLED": {"retryable": False, "meaning": "Connector kill switch is on."},
    "DEST_RULE_SELF_PROMO_BLOCKED": {"retryable": False, "meaning": "Destination does not allow self-promotion."},
    "DEST_RULE_AI_DISCLOSURE_REQUIRED": {"retryable": False, "meaning": "AI-content disclosure is required."},
    "DEST_RULE_LINK_POLICY": {"retryable": False, "meaning": "Destination link policy was violated."},
    "CONTENT_RIGHTS_NOT_CONFIRMED": {"retryable": False, "meaning": "Confirm that you have permission to use the submitted content and media."},
    "AUTOMATION_NOT_ALLOWED": {"retryable": False, "meaning": "This destination requires manual submission; use the assisted connector."},
    "IDEMPOTENCY_KEY_REQUIRED": {"retryable": False, "meaning": "Every publish request requires an idempotency key."},
    "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST": {"retryable": False, "meaning": "The same key was reused with a different request."},
    "METHOD_NOT_SUPPORTED": {"retryable": False, "meaning": "The requested connector method is unsupported."},
}

_URL_RE = re.compile(r"https?://[^\s<>\]\[()]+", re.IGNORECASE)


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _normalise_url(value: str) -> str:
    return str(value).strip().rstrip("/").lower()


def _validate(rendition: dict[str, Any], destination: dict[str, Any], connection: dict[str, Any],
              connector_key: str | None = None) -> dict[str, Any]:
    """Validate formatting and stored destination rules without making a platform call."""
    violations: list[dict[str, str]] = []
    platform_key = str(destination.get("platform_key") or destination.get("connector_key") or connector_key or "discourse").lower()
    manifest = DEFAULT_MANIFESTS.get(platform_key) or DEFAULT_MANIFESTS.get(connector_key or "discourse", DEFAULT_MANIFESTS["discourse"])
    surface_key = destination.get("surface") or manifest["surfaces"][0]["key"]
    surface = next((item for item in manifest["surfaces"] if item["key"] == surface_key), manifest["surfaces"][0])
    spec = surface["spec"]
    title = str(rendition.get("title", ""))
    body = str(rendition.get("text", rendition.get("body", "")))

    if not title.strip():
        violations.append({"code": "DEST_SPEC_VIOLATION", "field": "title", "reason": "Title must not be empty."})
    if len(title) > spec.get("title_max_chars", 100000):
        violations.append({"code": "DEST_SPEC_VIOLATION", "field": "title", "reason": f"Title length {len(title)} exceeds limit {spec['title_max_chars']}"})
    if len(body) > spec.get("body_max_chars", 1000000):
        violations.append({"code": "DEST_SPEC_VIOLATION", "field": "text", "reason": f"Body length {len(body)} exceeds limit {spec['body_max_chars']}"})

    content_type = rendition.get("content_type", "text")
    if content_type not in surface.get("content_types", ["text"]):
        violations.append({"code": "DEST_SPEC_VIOLATION", "field": "content_type", "reason": f"Content type {content_type!r} is unsupported"})

    body_urls = _URL_RE.findall(body)
    explicit_url = str(rendition.get("url", "")).strip()
    all_urls = body_urls + ([explicit_url] if explicit_url else [])
    has_link = bool(all_urls)
    link_policy = str(destination.get("link_policy", "allowed")).lower()
    if has_link and not spec.get("links_allowed", True):
        violations.append({"code": "DEST_SPEC_VIOLATION", "field": "url", "reason": "Links are not allowed by the destination format."})
    if link_policy == "no_links" and has_link:
        violations.append({"code": "DEST_RULE_LINK_POLICY", "field": "url", "reason": "Destination policy prohibits links."})
    elif link_policy == "canonical_only" and has_link:
        canonical = _normalise_url(str(destination.get("canonical_url", "")))
        if not canonical or any(_normalise_url(url.rstrip(".,;")) != canonical for url in all_urls):
            violations.append({"code": "DEST_RULE_LINK_POLICY", "field": "url", "reason": "Only the configured canonical URL is permitted."})
    elif link_policy not in {"allowed", "no_links", "canonical_only"}:
        violations.append({"code": "DEST_RULE_LINK_POLICY", "field": "link_policy", "reason": f"Unknown link policy: {link_policy}"})

    if destination.get("self_promo_allowed") is False and bool(rendition.get("is_promotional")):
        violations.append({"code": "DEST_RULE_SELF_PROMO_BLOCKED", "field": "is_promotional", "reason": "Destination does not allow self-promotion."})
    if destination.get("disclosure_required") and not bool(rendition.get("ai_disclosure")):
        violations.append({"code": "DEST_RULE_AI_DISCLOSURE_REQUIRED", "field": "ai_disclosure", "reason": "Destination requires AI-content disclosure."})
    if destination.get("connector_disabled"):
        violations.append({"code": "CONNECTOR_DISABLED", "field": "connector_key", "reason": "Destination connector is disabled."})

    cap_raw = destination.get("frequency_cap")
    destination_url = str(destination.get("url", "")).strip()
    if cap_raw is not None and destination_url:
        try:
            cap = int(cap_raw)
            window_seconds = max(1, int(destination.get("frequency_window_seconds", 7 * 24 * 60 * 60)))
        except (TypeError, ValueError):
            violations.append({"code": "DEST_RULE_FREQUENCY_CAP", "field": "frequency_cap", "reason": "Frequency cap and window must be valid integers."})
        else:
            if cap < 0:
                violations.append({"code": "DEST_RULE_FREQUENCY_CAP", "field": "frequency_cap", "reason": "Frequency cap cannot be negative."})
            else:
                cutoff = (datetime.now(timezone.utc) - timedelta(seconds=window_seconds)).isoformat()
                count = store.count_recent_posts(destination_url, platform_key, cutoff)
                if count >= cap:
                    violations.append({"code": "DEST_RULE_FREQUENCY_CAP", "field": "frequency_cap",
                                       "reason": f"The destination has {count} published post(s) in this window; cap is {cap}.",
                                       "count": str(count), "cap": str(cap)})
    return {"ok": not violations, "violations": violations}


def invoke(connector_key: str, method: str, payload: dict[str, Any]) -> dict[str, Any]:
    key = str(connector_key).lower()
    if key not in DEFAULT_MANIFESTS:
        raise ConnectorError("CONNECTOR_DISABLED", f"Unknown connector: {connector_key}", retryable=False)
    supported = {"validate", "publish", "get_status", "delete", "fetch_metrics", "refresh_auth", "build_assist_pack"}
    if method not in supported:
        raise ConnectorError("METHOD_NOT_SUPPORTED", f"Unsupported method: {method}", retryable=False)
    if key == "assisted" and method not in {"validate", "build_assist_pack"}:
        raise ConnectorError("METHOD_NOT_SUPPORTED", "Assisted connector builds a ready-to-post pack; it does not auto-publish.", retryable=False)

    rendition = payload.get("rendition") or {}
    destination = payload.get("destination") or {}
    connection = payload.get("connection") or {}

    if method == "validate":
        return _validate(rendition, destination, connection, key)

    if method == "publish":
        if key == "assisted":
            raise ConnectorError("METHOD_NOT_SUPPORTED", "Use build_assist_pack for assisted destinations.", retryable=False)
        if not SIMULATION_MODE:
            raise ConnectorError("PLATFORM_UNAVAILABLE", "Real provider adapters are not enabled in this build.", retryable=True)
        idem = str(payload.get("idempotency_key", "")).strip()
        if not idem:
            raise ConnectorError("IDEMPOTENCY_KEY_REQUIRED", "publish requires idempotency_key", retryable=False)

        post_payload = {"rendition": rendition, "destination": destination,
                        "fingerprint": hashlib.sha256(_canonical_json(rendition).encode("utf-8")).hexdigest()}
        existing = store.get_post_by_idempotency_key(idem)
        if existing:
            if _canonical_json(existing["post"]) != _canonical_json(post_payload):
                raise ConnectorError("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST",
                                     "The same idempotency key was reused with different content or destination.", retryable=False)
            return {"platform_post_id": existing["platform_post_id"], "live_url": _mock_live_url(destination, existing["platform_post_id"]), "status": existing["status"]}

        if rendition.get("rights_confirmed") is not True:
            raise ConnectorError("CONTENT_RIGHTS_NOT_CONFIRMED", "Confirm ownership or permission for the content and media before publishing.", retryable=False)
        if destination.get("automation_allowed") is False:
            raise ConnectorError("AUTOMATION_NOT_ALLOWED", "This destination requires manual submission; use the assisted connector.", retryable=False)
        validation = _validate(rendition, destination, connection, key)
        if not validation["ok"]:
            first = validation["violations"][0]
            raise ConnectorError(first["code"], "Rendition blocked by destination validation or policy.", retryable=False,
                                 details={"violations": validation["violations"]})
        if mock_provider_adapter.enabled_for(key):
            try:
                return mock_provider_adapter.publish(key, idem, rendition, destination)
            except mock_provider_adapter.MockProviderError as exc:
                raise ConnectorError(
                    exc.code, str(exc), retryable=exc.retryable, details=exc.details
                ) from exc

        try:
            post = store.create_post(key, idem, post_payload)
        except ValueError as exc:
            raise ConnectorError("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST", str(exc), retryable=False) from exc
        return {"platform_post_id": post["platform_post_id"], "live_url": _mock_live_url(destination, post["platform_post_id"]), "status": post["status"]}

    if method == "get_status":
        post_id = str(payload.get("platform_post_id", ""))
        provider_record = store.get_mock_provider_post_by_id(post_id)
        if provider_record:
            try:
                return mock_provider_adapter.get_status(provider_record)
            except mock_provider_adapter.MockProviderError as exc:
                raise ConnectorError(
                    exc.code, str(exc), retryable=exc.retryable, details=exc.details
                ) from exc
        post = store.get_post(post_id)
        if not post:
            raise ConnectorError("PLATFORM_CONTENT_REJECTED", "Unknown simulated post id", retryable=False)
        return {"status": post["status"], "live_url": _mock_live_url(destination, post["platform_post_id"])}

    if method == "delete":
        post_id = str(payload.get("platform_post_id", ""))
        provider_record = store.get_mock_provider_post_by_id(post_id)
        if provider_record:
            try:
                return mock_provider_adapter.delete(provider_record)
            except mock_provider_adapter.MockProviderError as exc:
                raise ConnectorError(
                    exc.code, str(exc), retryable=exc.retryable, details=exc.details
                ) from exc
        if not store.set_post_status(post_id, "deleted"):
            raise ConnectorError("PLATFORM_CONTENT_REJECTED", "Unknown simulated post id", retryable=False)
        return {"deleted": True}

    if method == "fetch_metrics":
        return {"views": 0, "likes": 0, "comments": 0, "shares": 0, "saves": 0, "watch_time_s": 0, "clicks": 0}

    if method == "refresh_auth":
        return {"expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}

    if method == "build_assist_pack":
        return {"files": [], "caption": str(rendition.get("text", rendition.get("body", ""))),
                "deep_link": str(destination.get("url", "")),
                "checklist": ["Confirm destination rules", "Confirm content and media rights", "Review links and media rights",
                              "Add AI disclosure if required", "Publish manually", "Record final URL"]}

    raise ConnectorError("METHOD_NOT_SUPPORTED", f"Unsupported method: {method}", retryable=False)


def _mock_live_url(destination: dict[str, Any], post_id: str) -> str:
    base_url = str(destination.get("url", "http://mock.local")).rstrip("/")
    return f"{base_url}/mock-posts/{post_id}"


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
