# Technical Report (draft template)

## Status
Starter scaffold only. Not a completed assessment submission. Measurements have not been collected yet.

## Architecture choices
- FastAPI for the HTTP service and OpenAPI generation.
- Streamlit for a lightweight demo dashboard.
- SQLite for local development; target assessment environment requires Docker Compose and S3-compatible storage (MinIO).
- Simulation-first connector interface to develop/test safely without publishing to real communities.

## What works
Fill this section only after running and recording actual tests. Include evidence links or file paths.

## What does not work / limitations
- Real platform adapters and provider authentication are not yet implemented; all registry entries remain simulation-only and uncertified.
- Mock publishing is not certification evidence.
- Rolling-window frequency caps are implemented against SQLite simulated-post history; concurrency/race behaviour and real-provider history are not yet verified.
- 429 reset-time retry/backoff and timeout-after-provider-success recovery are not yet complete.
- Docker Compose, local Lemmy/Ghost, MinIO-backed file upload/output and full output-manifest integration are not yet implemented.
- Webhook replay protection and production secret management are not yet complete.

## Metrics
Do not invent measurements. Record date, command, inputs, results, logs and failed runs.

## Next steps
Implement all required must-haves before claiming Core. Then evaluate Advanced and Outstanding items.
