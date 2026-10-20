import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests

API = "http://127.0.0.1:8000"
PROVIDERS = {
    "discourse": "http://mock-discourse:8080",
    "devto": "http://mock-devto:8080",
    "signed_webhook": "http://mock-signed-webhook:8080",
}

def call(connector, method, payload):
    return requests.post(
        f"{API}/connector/v1/{connector}/{method}",
        json=payload,
        timeout=12,
    )

def run(connector, provider):
    run_id = uuid.uuid4().hex
    key = f"timeout-test-{connector}-{run_id}"

    destination = {
        "name": f"Timeout recovery test {connector}",
        "url": f"https://example.invalid/{connector}/{run_id}",
        "platform_key": connector,
        "self_promo_allowed": True,
        "link_policy": "allowed",
        "disclosure_required": False,
        "automation_allowed": True,
    }
    rendition = {
        "title": f"Timeout recovery test {connector}",
        "text": f"Synthetic local test {run_id}",
        "content_type": "text",
        "rights_confirmed": True,
        "is_promotional": False,
        "ai_disclosure": True,
        "ai_generated": False,
    }
    request = {
        "rendition": rendition,
        "destination": destination,
        "connection": {},
        "idempotency_key": key,
    }

    stats_url = provider + "/stats"
    before = requests.get(stats_url, timeout=5).json()

    # First provider request creates a post, then intentionally drops its response.
    first = call(connector, "publish", request)
    first_body = first.json()
    error = (first_body.get("error") or {}).get("code")
    after_drop = requests.get(stats_url, timeout=5).json()

    assert first.status_code >= 400, (
        f"Expected injected lost response; got HTTP {first.status_code}"
    )
    assert error == "PLATFORM_UNAVAILABLE", (
        f"Expected PLATFORM_UNAVAILABLE, received {first_body}"
    )
    assert after_drop["posts_created"] == before["posts_created"] + 1, (
        "The provider should have created exactly one post before losing its response."
    )

    # Retry the SAME request with the SAME key.
    retry = call(connector, "publish", request)
    retry_body = retry.json()
    assert retry.status_code == 200, (
        f"Retry failed: HTTP {retry.status_code}: {retry_body}"
    )
    post_id = retry_body.get("platform_post_id")
    assert post_id, f"Retry did not return a post ID: {retry_body}"

    # Another same-key retry must resolve to the same persisted result.
    retry_again = call(connector, "publish", request)
    again_body = retry_again.json()
    final_stats = requests.get(stats_url, timeout=5).json()

    assert retry_again.status_code == 200, again_body
    assert again_body.get("platform_post_id") == post_id, (
        "Repeated retry returned a different post ID."
    )
    assert final_stats["posts_created"] == before["posts_created"] + 1, (
        "DUPLICATE DETECTED: provider created more than one post."
    )

    # Clean up the synthetic post and verify deletion.
    deleted = call(connector, "delete", {
        "platform_post_id": post_id,
        "connection": {},
    })
    assert deleted.status_code == 200 and deleted.json().get("deleted") is True, (
        f"Cleanup failed: {deleted.status_code} {deleted.text[:300]}"
    )

    return {
        "connector": connector,
        "simulation_only": True,
        "first_request_http_status": first.status_code,
        "first_error": error,
        "retry_http_status": retry.status_code,
        "retry_post_id": post_id,
        "same_id_on_retry": again_body.get("platform_post_id") == post_id,
        "posts_created_before": before["posts_created"],
        "posts_created_after_retries": final_stats["posts_created"],
        "duplicate_posts": 0,
        "cleanup_confirmed": True,
        "passed": True,
    }

def main():
    records = []
    for connector, provider in PROVIDERS.items():
        record = run(connector, provider)
        records.append(record)
        print(
            connector,
            "PASS" if record["passed"] else "FAIL",
            "duplicates =", record["duplicate_posts"],
            "cleanup =", record["cleanup_confirmed"],
        )

    output = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "simulation_only": True,
        "certification_claimed": False,
        "passed": len(records),
        "total": len(PROVIDERS),
        "results": records,
    }

    out_dir = Path("evidence/mock-timeout-retry")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(
        json.dumps(output, indent=2), encoding="utf-8"
    )
    print("Evidence:", out_dir / "summary.json")
    print(f"Timeout recovery: {len(records)}/{len(PROVIDERS)} passed")

if __name__ == "__main__":
    main()
