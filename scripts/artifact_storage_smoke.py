from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import requests

BASE_URL = os.getenv("INCUBRIX_API_URL", "http://127.0.0.1:8000")
OUT = Path("evidence/artifact-storage/smoke_summary.json")
content = (
    b"IncuBrix artifact storage integration smoke test.\n"
    b"Upload, download, checksum, and idempotency verification.\n"
)
key = f"artifact-smoke-{uuid4().hex}"
digest = hashlib.sha256(content).hexdigest()
result = {
    "generated_at_utc": datetime.now(timezone.utc).isoformat(),
    "test_scope": "local_s3_compatible_storage_integration",
    "platform_certification_claimed": False,
    "source_sha256": digest,
    "checks": {},
}

def check(name, passed, **details):
    result["checks"][name] = {"passed": bool(passed), **details}
    print(("PASS" if passed else "FAIL") + ": " + name, details)
    if not passed:
        raise RuntimeError("Check failed: " + name)

try:
    upload = requests.post(
        f"{BASE_URL}/api/v1/artifacts/upload",
        headers={"Idempotency-Key": key},
        files={"file": ("assessment-smoke.txt", content, "text/plain")},
        timeout=25,
    )
    check(
        "initial_upload",
        upload.status_code == 201,
        http_status=upload.status_code,
    )
    first = upload.json()
    check(
        "response_contains_download_and_manifest",
        bool(first.get("download_url")) and isinstance(first.get("manifest"), dict),
        artifact_id=first.get("artifact_id"),
        manifest_present=isinstance(first.get("manifest"), dict),
    )

    download = requests.get(first["download_url"], timeout=20)
    check(
        "download_signed_url",
        download.status_code == 200 and download.content == content,
        http_status=download.status_code,
        downloaded_bytes=len(download.content),
        checksum_matches=hashlib.sha256(download.content).hexdigest() == digest,
    )

    retry = requests.post(
        f"{BASE_URL}/api/v1/artifacts/upload",
        headers={"Idempotency-Key": key},
        files={"file": ("assessment-smoke.txt", content, "text/plain")},
        timeout=25,
    )
    retry_body = retry.json() if retry.headers.get("content-type", "").startswith("application/json") else {}
    check(
        "same_request_is_idempotent",
        retry.status_code in (200, 201)
        and retry_body.get("artifact_id") == first.get("artifact_id")
        and retry_body.get("object_key") == first.get("object_key"),
        http_status=retry.status_code,
        same_artifact=retry_body.get("artifact_id") == first.get("artifact_id"),
        same_object=retry_body.get("object_key") == first.get("object_key"),
    )

    changed_content = content + b"changed"
    changed = requests.post(
        f"{BASE_URL}/api/v1/artifacts/upload",
        headers={"Idempotency-Key": key},
        files={"file": ("assessment-smoke.txt", changed_content, "text/plain")},
        timeout=25,
    )
    changed_body = changed.json() if changed.headers.get("content-type", "").startswith("application/json") else {}
    check(
        "changed_request_with_same_key_rejected",
        changed.status_code == 409
        and changed_body.get("error", {}).get("code")
        == "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST",
        http_status=changed.status_code,
        error_code=changed_body.get("error", {}).get("code"),
    )

    result["passed"] = sum(x["passed"] for x in result["checks"].values())
    result["total"] = len(result["checks"])
    result["all_passed"] = result["passed"] == result["total"]
    result["artifact_id"] = first.get("artifact_id")
    result["object_key"] = first.get("object_key")
    result["downloaded_sha256"] = hashlib.sha256(download.content).hexdigest()
    result["notes"] = [
        "Local storage integration evidence, not external platform connector certification.",
        "Signed URL and credentials intentionally omitted from evidence.",
    ]
except Exception as exc:
    result["failure"] = f"{type(exc).__name__}: {str(exc)[:240]}"
    result["all_passed"] = False
finally:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print("Evidence:", OUT)

if not result.get("all_passed", False):
    sys.exit(1)
