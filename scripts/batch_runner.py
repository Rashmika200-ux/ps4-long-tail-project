"""Batch runner: send JSON publication cases to a running API and record all outcomes.

Usage: python scripts/batch_runner.py tests/cases.json --out batch-results
"""
from __future__ import annotations
import argparse
import json
import os
import pathlib
import uuid
import requests


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("input", help="JSON file containing a list of publish request payloads")
    parser.add_argument("--out", default="batch-results", help="Output directory")
    parser.add_argument("--api", default=os.getenv("API_BASE_URL", "http://127.0.0.1:8000"))
    args = parser.parse_args()
    cases = json.loads(pathlib.Path(args.input).read_text(encoding="utf-8"))
    output = pathlib.Path(args.out)
    output.mkdir(parents=True, exist_ok=True)
    summary = []
    for index, payload in enumerate(cases, start=1):
        item_id = f"case-{index:04d}"
        try:
            response = requests.post(f"{args.api.rstrip('/')}/api/v1/publish", json=payload,
                                     headers={"Idempotency-Key":f"batch-{uuid.uuid4().hex}"}, timeout=30)
            result = {"case_id":item_id,"http_status":response.status_code,"response":response.json()}
            if response.status_code == 202 and result["response"].get("status_url"):
                job_response = requests.get(f"{args.api.rstrip('/')}{result['response']['status_url']}", timeout=30)
                result["job_result"] = job_response.json()
        except Exception as exc:
            result = {"case_id":item_id,"error_type":type(exc).__name__,"error":str(exc)}
        (output / f"{item_id}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        summary.append(result)
    (output / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"Processed {len(cases)} cases. Results: {output.resolve()}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
