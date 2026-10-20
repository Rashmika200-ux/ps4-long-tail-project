"""Secure artifact upload, public-URL fetch, and S3-compatible storage."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import mimetypes
import os
import re
import socket
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import requests

MAX_ARTIFACT_BYTES = int(os.getenv("MAX_ARTIFACT_BYTES", str(10 * 1024 * 1024)))
DOWNLOAD_URL_TTL = int(os.getenv("DOWNLOAD_URL_TTL_SECONDS", "3600"))


class ArtifactInputError(ValueError):
    """Input was invalid, unsafe, or too large."""


class ArtifactFetchError(RuntimeError):
    """A remote URL could not be safely fetched."""


class ArtifactStorageError(RuntimeError):
    """The configured S3-compatible store failed."""


class ArtifactIdempotencyConflict(RuntimeError):
    """An idempotency key was reused with a different request."""


def request_fingerprint(value: dict) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def clean_filename(value: str | None) -> str:
    name = Path(value or "artifact.bin").name
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
    return (name or "artifact.bin")[:120]


def _settings() -> dict[str, str]:
    return {
        "endpoint": os.getenv("S3_ENDPOINT_URL", "http://object-store:8333").rstrip("/"),
        "public_endpoint": os.getenv("S3_PUBLIC_ENDPOINT", "http://localhost:8333").rstrip("/"),
        "bucket": os.getenv("S3_BUCKET", "incubrix-artifacts"),
        "region": os.getenv("S3_REGION", "us-east-1"),
        "access_key": os.getenv("AWS_ACCESS_KEY_ID", "localaccess"),
        "secret_key": os.getenv("AWS_SECRET_ACCESS_KEY", "local-storage-secret"),
    }


def _s3_client(endpoint_url: str):
    # Lazy import keeps unit tests usable without an installed S3 SDK.
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:
        raise ArtifactStorageError(
            "S3 SDK is missing. Rebuild the API image with the declared requirements."
        ) from exc

    cfg = _settings()
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        region_name=cfg["region"],
        aws_access_key_id=cfg["access_key"],
        aws_secret_access_key=cfg["secret_key"],
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def _missing_object(exc: Exception) -> bool:
    response = getattr(exc, "response", {}) or {}
    code = str((response.get("Error", {}) or {}).get("Code", ""))
    status = str((response.get("ResponseMetadata", {}) or {}).get("HTTPStatusCode", ""))
    return code in {"404", "NoSuchKey", "NotFound", "NoSuchBucket"} or status == "404"


def _ensure_bucket(client, bucket: str) -> None:
    try:
        client.head_bucket(Bucket=bucket)
        return
    except Exception as exc:
        if not _missing_object(exc):
            raise ArtifactStorageError("Could not inspect the configured artifact bucket.") from exc

    try:
        client.create_bucket(Bucket=bucket)
        client.head_bucket(Bucket=bucket)
    except Exception as exc:
        # A concurrent first request may have created the bucket already.
        try:
            client.head_bucket(Bucket=bucket)
        except Exception:
            raise ArtifactStorageError("Could not create or access the artifact bucket.") from exc


def _object_key(idempotency_key: str) -> str:
    digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
    return f"artifacts/idempotency/{digest}"


def _format_artifact(
    key: str,
    filename: str,
    content_type: str,
    size_bytes: int,
    request_sha256: str,
    elapsed_ms: float = 0.0,
) -> dict:
    cfg = _settings()
    try:
        public_client = _s3_client(cfg["public_endpoint"])
        download_url = public_client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": cfg["bucket"],
                "Key": key,
                "ResponseContentType": content_type,
                "ResponseContentDisposition": f'attachment; filename="{filename}"',
            },
            ExpiresIn=DOWNLOAD_URL_TTL,
        )
    except Exception as exc:
        if isinstance(exc, ArtifactStorageError):
            raise
        raise ArtifactStorageError("Could not generate an artifact download link.") from exc

    artifact_id = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    return {
        "artifact_id": artifact_id,
        "filename": filename,
        "content_type": content_type,
        "size_bytes": size_bytes,
        "bucket": cfg["bucket"],
        "object_key": key,
        "download_url": download_url,
        "download_expires_seconds": DOWNLOAD_URL_TTL,
        "manifest": {
            "kind": "artifact",
            "models": [],
            "providers": ["S3-compatible object store"],
            "provider_versions": {"object_store": "not reported by endpoint"},
            "settings": {
                "bucket": cfg["bucket"],
                "region": cfg["region"],
                "max_artifact_bytes": MAX_ARTIFACT_BYTES,
            },
            "seed": None,
            "timings_ms": {"storage_upload": round(elapsed_ms, 2)},
            "cost_estimate_usd": 0.0,
            "warnings": [
                "Infrastructure and storage operating costs are not included in the estimate.",
                "The source media's licence and rights must be confirmed by the submitter.",
                "The public download URL is signed and expires automatically.",
            ],
            "rights": {
                "licence": "not_verified_by_service",
                "media_rights_confirmed_by_user": None,
                "ai_generated_media": None,
            },
            "request_sha256": request_sha256,
        },
    }


def get_existing_artifact(idempotency_key: str, request_sha256: str) -> dict | None:
    """Return a saved artifact for an identical key/request, without repeating storage work."""
    cfg = _settings()
    key = _object_key(idempotency_key)
    client = _s3_client(cfg["endpoint"])
    _ensure_bucket(client, cfg["bucket"])

    try:
        head = client.head_object(Bucket=cfg["bucket"], Key=key)
    except Exception as exc:
        if _missing_object(exc):
            return None
        raise ArtifactStorageError("Could not check artifact idempotency state.") from exc

    metadata = head.get("Metadata", {}) or {}
    if metadata.get("request_sha256") != request_sha256:
        raise ArtifactIdempotencyConflict(
            "This Idempotency-Key was already used with a different request."
        )

    filename = clean_filename(metadata.get("filename", "artifact.bin"))
    content_type = head.get("ContentType", "application/octet-stream")
    return _format_artifact(
        key=key,
        filename=filename,
        content_type=content_type,
        size_bytes=int(head.get("ContentLength", 0)),
        request_sha256=request_sha256,
    )


def store_bytes(
    content: bytes,
    filename: str,
    content_type: str,
    idempotency_key: str,
    request_sha256: str,
) -> dict:
    if not content:
        raise ArtifactInputError("The supplied file is empty.")
    if len(content) > MAX_ARTIFACT_BYTES:
        raise ArtifactInputError(f"File exceeds the {MAX_ARTIFACT_BYTES}-byte upload limit.")

    filename = clean_filename(filename)
    content_type = (content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream")[:200]
    existing = get_existing_artifact(idempotency_key, request_sha256)
    if existing:
        return existing

    cfg = _settings()
    key = _object_key(idempotency_key)
    started = time.perf_counter()
    client = _s3_client(cfg["endpoint"])
    try:
        _ensure_bucket(client, cfg["bucket"])
        client.put_object(
            Bucket=cfg["bucket"],
            Key=key,
            Body=content,
            ContentType=content_type,
            Metadata={
                "filename": filename,
                "request_sha256": request_sha256,
                "content_sha256": hashlib.sha256(content).hexdigest(),
            },
        )
    except Exception as exc:
        if isinstance(exc, ArtifactStorageError):
            raise
        raise ArtifactStorageError("Could not save the artifact to S3-compatible storage.") from exc

    elapsed_ms = (time.perf_counter() - started) * 1000
    return _format_artifact(
        key=key,
        filename=filename,
        content_type=content_type,
        size_bytes=len(content),
        request_sha256=request_sha256,
        elapsed_ms=elapsed_ms,
    )


def _validate_public_url(url: str):
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ArtifactInputError("The supplied URL is malformed.") from exc

    if parsed.scheme not in {"http", "https"} or not hostname or parsed.username or parsed.password:
        raise ArtifactInputError("URL input must be an HTTP(S) URL without embedded credentials.")

    if hostname.lower() in {"localhost", "localhost.localdomain"}:
        raise ArtifactInputError("Localhost and private-network URLs are not allowed.")

    try:
        addresses = socket.getaddrinfo(hostname, port or (443 if parsed.scheme == "https" else 80),
                                       type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ArtifactFetchError("The supplied URL's host could not be resolved.") from exc

    if not addresses:
        raise ArtifactFetchError("The supplied URL's host did not resolve.")

    for item in addresses:
        try:
            address = ipaddress.ip_address(item[4][0])
        except ValueError as exc:
            raise ArtifactFetchError("The URL resolved to an invalid network address.") from exc
        if not address.is_global:
            raise ArtifactInputError("URLs resolving to private, local, or reserved addresses are not allowed.")

    return parsed


def fetch_url_content(url: str, requested_filename: str | None = None) -> tuple[bytes, str, str]:
    """Fetch a public HTTP(S) URL without following redirects; cap size and timeout."""
    parsed = _validate_public_url(url)
    timeout = int(os.getenv("ARTIFACT_URL_TIMEOUT_SECONDS", "20"))

    try:
        with requests.get(
            url,
            stream=True,
            allow_redirects=False,
            timeout=(5, timeout),
            headers={"User-Agent": "IncuBrix-Assessment-Artifact-Fetch/1.0"},
        ) as response:
            if 300 <= response.status_code < 400:
                raise ArtifactFetchError("Redirects are not followed; submit the final public URL.")
            if not 200 <= response.status_code < 300:
                raise ArtifactFetchError(f"URL fetch returned HTTP {response.status_code}.")

            declared = response.headers.get("Content-Length")
            if declared:
                try:
                    if int(declared) > MAX_ARTIFACT_BYTES:
                        raise ArtifactInputError(
                            f"Remote file exceeds the {MAX_ARTIFACT_BYTES}-byte upload limit."
                        )
                except ValueError:
                    pass

            chunks = []
            total = 0
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_ARTIFACT_BYTES:
                    raise ArtifactInputError(
                        f"Remote file exceeds the {MAX_ARTIFACT_BYTES}-byte upload limit."
                    )
                chunks.append(chunk)

            filename = clean_filename(
                requested_filename or Path(parsed.path).name or "download.bin"
            )
            content_type = response.headers.get("Content-Type", "").split(";")[0].strip()
            content_type = content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
            return b"".join(chunks), filename, content_type
    except (ArtifactInputError, ArtifactFetchError):
        raise
    except requests.RequestException as exc:
        raise ArtifactFetchError("Could not fetch the supplied public URL.") from exc
