# IncuBrix PS4: Long-Tail Distribution Network (starter)

> **Status:** early development scaffold. It is simulation-first and is **not certified** against real platform instances. Do not represent mock results as real posts or certification evidence.

## What is included

- FastAPI backend with connector routes at `/connector/v1/{connector_key}/{method}`.
- Six simulation adapters: `discourse`, `lemmy`, `devto`, `ghost`, `signed_webhook`, `assisted`.
- Streamlit dashboard for service status, simulation, and destination configuration.
- SQLite persistence for jobs, simulated posts, and destination catalogue rows.
- Rule checks for content limits, separate post-vs-destination self-promotion policy, link policies, AI disclosure, disabled connectors, automation permission, media-rights confirmation, and rolling-window frequency caps based on locally stored simulated posts.
- Idempotency-Key handling for asynchronous publish jobs, with rejection when one key is reused for a different request.
- Simulated post idempotency that returns the prior post for the same key/input and rejects changed input under that key.
- Rolling-window frequency-cap counting for active simulated posts; this is not yet certified against real platform activity or concurrency races.
- Required content/media rights confirmation before automatic simulated publishing; manual-only destinations are redirected to the assisted pack flow.
- SHA-256 content fingerprint and security helpers for HMAC-SHA-256 and optional AES-256-GCM.
- Starter tests, manifests, and a batch runner.

## Requirements

- Python 3.11+
- VS Code
- Git

Docker Compose, MinIO-backed file inputs/outputs, local Lemmy/Ghost instances, real external platform adapters, provider-side API rate-limit/reset handling, durable queue semantics and the full Certification Harness are **not yet implemented**. These are required next steps from the assessment brief. The current simulated frequency counter is serial-testable but has not been proven safe under concurrent publish races.

## Local setup (Windows PowerShell)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

If PowerShell blocks activation, run this once for the current terminal:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

## Run the API

From the project root, with the virtual environment activated:

```powershell
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs`, `http://127.0.0.1:8000/health`, and `http://127.0.0.1:8000/ready`.

## Run the dashboard

Open a second terminal in VS Code, activate the same `.venv`, then run:

```powershell
streamlit run dashboard/streamlit_app.py
```

The dashboard opens at `http://localhost:8501`.

## Run tests

```powershell
pytest -q
```

The tests use the local service code and do not require real platform credentials.

## Connector contract

Each contract method is called with `POST /connector/v1/{connector_key}/{method}` and a JSON body.

- `validate`: `{ "rendition": {}, "destination": {}, "connection": {} }`
- `publish`: the same plus `idempotency_key`
- `get_status`: `platform_post_id`, `connection`, optional `destination`
- `delete`: `platform_post_id`, `connection`
- `fetch_metrics`: `platform_post_id`, `connection`, optional `since` (simulated only)
- `refresh_auth`: `connection` (simulated only)
- `build_assist_pack`: `rendition`, `destination`

The exact runtime contract and returned keys must be checked against Appendix A as implementation continues. In particular, this scaffold is not yet ready for IncuBrix's hidden contract tests.

## Security status

- Keep `.env` private and never commit it.
- The included webhook verification endpoint checks `X-IncuBrix-Signature` in `sha256=<hex>` form against the raw request body.
- `encrypt_secret` uses AES-256-GCM when `APP_ENCRYPTION_KEY` is configured with a URL-safe base64-encoded 32-byte key. This starter does not yet persist real provider credentials.
- SHA-256 is used for content fingerprints, not encryption.
- Security functionality requires additional tests, key management, replay protection and secret-redaction review before production use.

## Required next milestones from the assessment

1. Exact connector contract and all shared error mappings.
2. Full certification flow (publish, confirm live URL, status, delete) with stored evidence.
3. Real Lemmy and Ghost local test instances and other mock servers under Docker Compose.
4. Persistent frequency-cap enforcement and full link/AI-disclosure policies before each publish.
5. Retry/reset-time handling for 429, expired authentication, rejection and timeout-after-publish cases.
6. S3-compatible MinIO output storage, file input/output, complete output manifest, batch-runner evidence, and OpenAPI 3.1.
7. Advanced and Outstanding items only after every must-have passes.

## Project honesty

Only report metrics produced by actual runs. Mark a connector certified only after the required end-to-end certification passes on an owned local/test instance or agreed sandbox, including cleanup.
