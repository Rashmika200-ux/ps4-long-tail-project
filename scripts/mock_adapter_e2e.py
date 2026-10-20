"""API-level workflow tests for explicitly configured local mock providers."""
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests

API = os.getenv("API_BASE_URL", "http://localhost:8000").rstrip("/")
PROVIDERS = ("discourse", "devto", "signed_webhook")
OUT = Path("evidence/mock-adapter-e2e")


def call(connector, method, payload):
    return requests.post(
        f"{API}/connector/v1/{connector}/{method}",
        json=payload,
        timeout=10,
    )


def run(connector):
    run_id = uuid.uuid4().hex
    destination = {
        "name": f"Local test {connector}",
        "url": f"https://example.invalid/{connector}/{run_id}",
        "platform_key": connector,
        "self_promo_allowed": True,
        "link_policy": "allowed",
        "disclosure_required": False,
        "automation_allowed": True,
    }
    rendition = {
        "title": f"Mock workflow {connector}",
        "text": f"Synthetic test only; run {run_id}",
        "content_type": "text",
        "rights_confirmed": True,
        "is_promotional": False,
        "ai_disclosure": True,
        "ai_generated": False,
    }
    base = {"rendition": rendition, "destination": destination, "connection": {}}
    key = f"api-e2e-{connector}-{run_id}"
    result = {
        "connector": connector,
        "simulation_only": True,
        "real_platform_contacted": False,
        "checks": {},
    }

    r = call(connector, "validate", base)
    body = r.json()
    result["checks"]["validate"] = {
        "passed": r.status_code == 200 and body.get("ok") is True,
        "http_status": r.status_code,
        "response": body,
    }
    if not result["checks"]["validate"]["passed"]:
        return result

    request = {**base, "idempotency_key": key}
    r1 = call(connector, "publish", request)
    first = r1.json()
    r2 = call(connector, "publish", request)
    retry = r2.json()
    result["checks"]["publish"] = {
        "passed": r1.status_code == 200 and all(
            k in first for k in ("platform_post_id", "live_url", "status")
        ),
        "http_status": r1.status_code,
        "response": first,
    }
    result["checks"]["same_key_retry"] = {
        "passed": r2.status_code == 200 and
        first.get("platform_post_id") == retry.get("platform_post_id"),
        "http_status": r2.status_code,
        "response": retry,
    }

    changed = {**request, "rendition": {**rendition, "text": "Changed content"}}
    r3 = call(connector, "publish", changed)
    try:
        conflict = r3.json()
    except ValueError:
        conflict = {"body": r3.text[:500]}
    result["checks"]["changed_payload_rejected"] = {
        "passed": r3.status_code == 409,
        "http_status": r3.status_code,
        "response": conflict,
    }

    post_id = first.get("platform_post_id")
    if not post_id:
        result["outcome"] = "failed"
        return result

    r4 = call(connector, "get_status", {
        "platform_post_id": post_id, "connection": {}, "destination": destination
    })
    before = r4.json()
    result["checks"]["status_before_delete"] = {
        "passed": r4.status_code == 200 and before.get("status") == "published",
        "http_status": r4.status_code,
        "response": before,
    }

    r5 = call(connector, "delete", {
        "platform_post_id": post_id, "connection": {}
    })
    deleted = r5.json()
    result["checks"]["delete"] = {
        "passed": r5.status_code == 200 and deleted.get("deleted") is True,
        "http_status": r5.status_code,
        "response": deleted,
    }

    r6 = call(connector, "get_status", {
        "platform_post_id": post_id, "connection": {}, "destination": destination
    })
    after = r6.json()
    result["checks"]["status_after_delete"] = {
        "passed": r6.status_code == 200 and after.get("status") == "deleted",
        "http_status": r6.status_code,
        "response": after,
    }

    result["outcome"] = (
        "passed_simulation_integration"
        if all(c["passed"] for c in result["checks"].values())
        else "failed"
    )
    return result


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    results = []
    for connector in PROVIDERS:
        try:
            record = run(connector)
        except Exception as exc:
            record = {
                "connector": connector,
                "simulation_only": True,
                "outcome": "failed",
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
        results.append(record)
        print(connector, record.get("outcome", "failed"))

    summary = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "simulation_only": True,
        "certification_claimed": False,
        "passed": sum(r.get("outcome") == "passed_simulation_integration" for r in results),
        "total": len(results),
        "results": results,
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    for record in results:
        (OUT / f"{record['connector']}.json").write_text(
            json.dumps(record, indent=2), encoding="utf-8"
        )
    print(f"Summary saved to {OUT / 'summary.json'}")
    print(f"Simulation integration: {summary['passed']}/{summary['total']}")
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
