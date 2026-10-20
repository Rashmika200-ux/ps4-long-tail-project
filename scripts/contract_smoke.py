"""Simulation-only smoke tests for the IncuBrix Appendix A contract."""
from __future__ import annotations

import argparse
import json
import time
import uuid
from pathlib import Path

import requests

CONNECTORS = ("discourse", "lemmy", "devto", "ghost", "signed_webhook")


def call(api: str, connector: str, method: str, payload: dict) -> dict:
    response = requests.post(
        f"{api}/connector/v1/{connector}/{method}",
        json=payload,
        timeout=10,
    )
    try:
        body = response.json()
    except ValueError:
        body = {"raw_response": response.text[:1000]}
    if response.status_code != 200:
        raise RuntimeError(
            f"{connector}/{method} returned HTTP {response.status_code}: {body}"
        )
    if not isinstance(body, dict):
        raise RuntimeError(f"{connector}/{method} did not return a JSON object")
    return body


def run_native(api: str, connector: str) -> dict:
    run_id = uuid.uuid4().hex
    destination = {
        "name": f"Local contract test {connector}",
        "url": f"https://example.invalid/contract-test/{connector}/{run_id}",
        "platform_key": connector,
        "self_promo_allowed": True,
        "link_policy": "allowed",
        "disclosure_required": False,
        "automation_allowed": True,
    }
    rendition = {
        "title": f"Contract smoke test {connector}",
        "text": f"Synthetic test content. Run ID: {run_id}",
        "content_type": "text",
        "rights_confirmed": True,
        "is_promotional": False,
        "ai_disclosure": True,
        "ai_generated": False,
    }
    payload = {
        "rendition": rendition,
        "destination": destination,
        "connection": {},
    }
    result = {
        "connector": connector,
        "simulation_only": True,
        "real_platform_contacted": False,
        "steps": [],
    }

    validation = call(api, connector, "validate", payload)
    if validation.get("ok") is not True or not isinstance(validation.get("violations"), list):
        raise RuntimeError(f"Unexpected validate result: {validation}")
    result["steps"].append({"method": "validate", "result": validation})

    published = call(
        api, connector, "publish",
        {**payload, "idempotency_key": f"smoke-{run_id}"},
    )
    required = {"platform_post_id", "live_url", "status"}
    if not required.issubset(published):
        raise RuntimeError(f"Publish response missing keys: {published}")
    post_id = published["platform_post_id"]
    result["steps"].append({"method": "publish", "result": published})

    status1 = call(
        api, connector, "get_status",
        {"platform_post_id": post_id, "connection": {}, "destination": destination},
    )
    if status1.get("status") != "published":
        raise RuntimeError(f"Unexpected status before delete: {status1}")
    result["steps"].append({"method": "get_status_before_delete", "result": status1})

    deleted = call(
        api, connector, "delete",
        {"platform_post_id": post_id, "connection": {}},
    )
    if deleted.get("deleted") is not True:
        raise RuntimeError(f"Unexpected delete result: {deleted}")
    result["steps"].append({"method": "delete", "result": deleted})

    status2 = call(
        api, connector, "get_status",
        {"platform_post_id": post_id, "connection": {}, "destination": destination},
    )
    if status2.get("status") != "deleted":
        raise RuntimeError(f"Delete not reflected in status: {status2}")
    result["steps"].append({"method": "get_status_after_delete", "result": status2})
    result["outcome"] = "passed_simulation_contract_smoke"
    return result


def run_assisted(api: str) -> dict:
    result = call(
        api, "assisted", "build_assist_pack",
        {
            "rendition": {
                "title": "Assisted contract smoke test",
                "text": "Synthetic content for a manual-posting workflow.",
            },
            "destination": {
                "name": "Manual test destination",
                "url": "https://example.invalid/manual-test",
                "automation_allowed": False,
            },
        },
    )
    required = {"files", "caption", "deep_link", "checklist"}
    if not required.issubset(result):
        raise RuntimeError(f"Assist pack response missing keys: {result}")
    return {
        "connector": "assisted",
        "simulation_only": True,
        "real_platform_contacted": False,
        "outcome": "passed_assist_pack_contract_smoke",
        "result": result,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--out", default="evidence/contract-smoke")
    args = parser.parse_args()
    api = args.api.rstrip("/")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    results = []
    for connector in CONNECTORS:
        try:
            record = run_native(api, connector)
        except Exception as exc:
            record = {
                "connector": connector,
                "simulation_only": True,
                "outcome": "failed",
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
        results.append(record)
        print(connector, record["outcome"])

    try:
        record = run_assisted(api)
    except Exception as exc:
        record = {
            "connector": "assisted",
            "simulation_only": True,
            "outcome": "failed",
            "error_type": type(exc).__name__,
            "error": str(exc),
        }
    results.append(record)
    print("assisted", record["outcome"])

    for record in results:
        name = record["connector"]
        (out / f"{name}.json").write_text(
            json.dumps(record, indent=2), encoding="utf-8"
        )

    summary = {
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "simulation_only": True,
        "real_platform_contacted": False,
        "certification_claimed": False,
        "passed": sum(str(r.get("outcome", "")).startswith("passed_") for r in results),
        "total": len(results),
        "results": results,
    }
    (out / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    print(f"Summary: {out / 'summary.json'}")
    print(f"Passed: {summary['passed']}/{summary['total']} (simulation-only)")
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
