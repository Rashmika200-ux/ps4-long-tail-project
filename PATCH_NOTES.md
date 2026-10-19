# PS4 Core Patch 01

This patch improves the simulation-first scaffold. It is not a completed assessment submission and does not certify any destination.

## Changes in this patch

- Enforces media-rights confirmation before automatic simulated publishing.
- Rejects automatic posting to destinations marked manual-only.
- Keeps the post's promotional flag separate from the destination's self-promotion policy.
- Enforces `allowed`, `no_links`, and `canonical_only` link policies.
- Counts recent, non-deleted simulated posts against a configured rolling-window frequency cap.
- Makes direct connector publish idempotency reject reuse of a key with different content or destination.
- Keeps connector method result keys aligned with Appendix A result shapes for simulated methods.
- Replaces FastAPI's deprecated `on_event` startup registration with lifespan initialization.
- Adds regression tests for rights, frequency caps, changed idempotency payloads, manual-only destinations, AI disclosure, and link restrictions.
- Updates the Streamlit form so post properties and destination rules are configured separately, and briefly polls job status.
- Updates README/REPORT/SOURCES notes to describe the current state accurately.

## Verification

The patch was syntax-checked and `pytest -q` completed with **12 passed** in the patch author's local test environment. Re-run tests on the candidate's Windows environment after applying it. This is not evidence of platform connector certification or of all Integration Standard checks passing.

## Still incomplete

- Real adapters/authentication and full publish -> verify -> status -> delete certification on permitted local test instances or agreed sandboxes.
- `docker compose up` environment with local Lemmy and Ghost, mock provider servers, and MinIO wired into actual file input/output routes.
- Provider-specific 429 reset-time backoff, expired-token handling, 5-failure circuit/stop behaviour, timeout-after-provider-success recovery.
- Race-safe frequency-cap reservation, durable/background job processing, output file storage/download endpoints, complete certification pack and hidden-test evidence.
- Full OpenAPI 3.1 export must be regenerated and checked against the live service.

Do not mark any connector certified based on local simulation-only results.
