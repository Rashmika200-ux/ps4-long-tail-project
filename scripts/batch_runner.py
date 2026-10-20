"""Repeatable API batch runner with terminal job-status polling."""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import time
import uuid

import requests


def load_cases(path: pathlib.Path) -> list[dict]:
    files = sorted(path.rglob("*.json")) if path.is_dir() else [path]
    cases = []
    for file in files:
        data = json.loads(file.read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                raise ValueError(f"Each case must be a JSON object: {file}")
            cases.append({"source": str(file), "payload": item})
    if not cases:
        raise ValueError(f"No JSON test cases found at {path}")
    return cases


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="JSON file or folder containing JSON test cases")
    parser.add_argument("--out", default="batch-results")
    parser.add_argument("--api", default=os.getenv("API_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--poll-interval", type=float, default=0.5)
    parser.add_argument("--job-timeout", type=float, default=60)
    args = parser.parse_args()

    if args.poll_interval <= 0 or args.job_timeout <= 0:
        parser.error("--poll-interval and --job-timeout must be positive")

    cases = load_cases(pathlib.Path(args.input))
    output = pathlib.Path(args.out)
    output.mkdir(parents=True, exist_ok=True)
    api = args.api.rstrip("/")
    summary = []

    for index, case in enumerate(cases, start=1):
        case_id = f"case-{index:04d}"
        record = {"case_id": case_id, "source": case["source"],
                  "input": case["payload"]}
        try:
            response = requests.post(
                f"{api}/api/v1/publish",
                json=case["payload"],
                headers={"Idempotency-Key": f"batch-{uuid.uuid4().hex}"},
                timeout=20,
            )
            record["http_status"] = response.status_code
            try:
                body = response.json()
            except ValueError:
                body = {"raw_response": response.text[:2000]}
            record["response"] = body

            if response.status_code == 202 and isinstance(body, dict) and body.get("status_url"):
                path = body["status_url"]
                status_url = path if path.startswith(("http://", "https://")) else f"{api}/{path.lstrip('/')}"
                deadline = time.monotonic() + args.job_timeout
                while True:
                    try:
                        job_response = requests.get(status_url, timeout=10)
                        job_body = job_response.json()
                        record["job_http_status"] = job_response.status_code
                        record["job_result"] = job_body
                    except (requests.RequestException, ValueError) as exc:
                        record["job_poll_error"] = type(exc).__name__
                        break

                    if job_response.status_code != 200:
                        record["job_poll_error"] = "status endpoint returned non-200"
                        break
                    state = str(job_body.get("status", "")).lower()
                    if state in {"succeeded", "failed"}:
                        break
                    if time.monotonic() >= deadline:
                        record["job_poll_timeout"] = True
                        break
                    time.sleep(args.poll_interval)

        except (requests.RequestException, ValueError) as exc:
            record["error_type"] = type(exc).__name__
            record["error"] = str(exc)

        record["outcome"] = (
            "succeeded"
            if record.get("job_result", {}).get("status") == "succeeded"
            else "failed_or_incomplete"
        )
        (output / f"{case_id}.json").write_text(
            json.dumps(record, indent=2), encoding="utf-8"
        )
        summary.append(record)

    (output / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    passed = sum(x["outcome"] == "succeeded" for x in summary)
    print(f"Cases: {len(summary)} | succeeded: {passed} | failed/incomplete: {len(summary)-passed}")
    print(f"Results: {output.resolve()}")
    return 0 if passed == len(summary) else 1


if __name__ == "__main__":
    raise SystemExit(main())
