"""FastAPI service for the PS4 starter. Local simulation only until adapters are certified."""
from __future__ import annotations
import hashlib
import json
import logging
import time
from contextlib import asynccontextmanager
from typing import Any
from fastapi import BackgroundTasks, FastAPI, File, Header, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from . import artifacts, store
from .connectors import CORE_CONNECTORS, SHARED_ERRORS, ConnectorError, DEFAULT_MANIFESTS, invoke, manifest_for
from .security import sha256_fingerprint, verify_webhook
from .settings import SIMULATION_MODE

logging.basicConfig(level=logging.INFO, format='{"timestamp":"%(asctime)s","level":"%(levelname)s","message":"%(message)s"}')
logger = logging.getLogger("incubrix_ps4")
@asynccontextmanager
async def lifespan(_app: FastAPI):
    store.init_db()
    yield


app = FastAPI(title="IncuBrix PS4 Long-Tail Distribution", version="0.1.0", openapi_url="/openapi.json", lifespan=lifespan)


class PublishRequest(BaseModel):
    connector_key: str
    rendition: dict[str, Any]
    destination: dict[str, Any]
    connection: dict[str, Any] = Field(default_factory=dict)


class DestinationRequest(BaseModel):
    name: str
    url: str
    platform_key: str
    surface: str = ""
    category: str = ""
    audience_tags: list[str] = Field(default_factory=list)
    language: str = "en"
    geo: str = ""
    est_audience: int | None = None
    rules_url: str = ""
    frequency_cap: int | None = Field(default=None, ge=0)
    frequency_window_seconds: int = Field(default=604800, ge=1)
    self_promo_allowed: bool = True
    link_policy: str = "allowed"
    canonical_url: str = ""
    disclosure_required: bool = False
    automation_allowed: bool = True
    connector_key: str
    relevance_score: int = Field(default=3, ge=1, le=5)
    relevance_reason: str = "Not yet evaluated"
    level: str = "L0"
    last_certified_at: str | None = None



class ArtifactURLRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    filename: str | None = Field(default=None, max_length=180)



def _json_error(code: str, message: str, retryable: bool = False, details: Any = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "retryable": retryable, "details": details or {}}}


@app.middleware("http")
async def correlation_and_timing(request: Request, call_next):
    correlation_id = request.headers.get("X-Correlation-Id", "") or sha256_fingerprint(f"{time.time_ns()}:{request.url.path}")[:16]
    start = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Correlation-Id"] = correlation_id
    elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
    logger.info(json.dumps({"event":"http_request","method":request.method,"path":request.url.path,"status_code":response.status_code,"duration_ms":elapsed_ms,"correlation_id":correlation_id}))
    return response


@app.get("/health")
def health() -> dict[str, str]:
    return {"status":"ok"}


@app.get("/ready")
def ready() -> dict[str, Any]:
    store.init_db()
    return {"status":"ready","simulation_mode":SIMULATION_MODE}


@app.get("/api/v1/connectors")
def connectors() -> dict[str, Any]:
    return {"simulation_mode":SIMULATION_MODE,"connectors":[{"key":k,"manifest":v,"certification_status":"SIMULATION_ONLY_NOT_CERTIFIED"} for k,v in DEFAULT_MANIFESTS.items()]}


@app.get("/api/v1/errors")
def errors() -> dict[str, Any]:
    return {**SHARED_ERRORS,
        "DEST_RULE_SELF_PROMO_BLOCKED":{"retryable":False,"meaning":"Destination does not allow self-promotion."},
        "DEST_RULE_AI_DISCLOSURE_REQUIRED":{"retryable":False,"meaning":"AI-content disclosure is required."},
        "DEST_RULE_LINK_POLICY":{"retryable":False,"meaning":"Destination link policy was violated."},
        "IDEMPOTENCY_KEY_REQUIRED":{"retryable":False,"meaning":"Every publish request requires an idempotency key."},
        "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST":{"retryable":False,"meaning":"The same key was reused for a different request."},
        "METHOD_NOT_SUPPORTED":{"retryable":False,"meaning":"The requested connector method is unsupported."}} 


@app.post("/connector/v1/{connector_key}/{method}")
def connector_method(connector_key: str, method: str, payload: dict[str, Any]):
    try:
        return invoke(connector_key, method, payload)
    except ConnectorError as exc:
        if exc.code == "PLATFORM_RATE_LIMIT":
            status_code = 429
        elif exc.code == "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST":
            status_code = 409
        elif exc.code in {"DEST_SPEC_VIOLATION", "DEST_RULE_FREQUENCY_CAP", "DEST_RULE_SELF_PROMO_BLOCKED",
                          "DEST_RULE_AI_DISCLOSURE_REQUIRED", "DEST_RULE_LINK_POLICY", "CONTENT_RIGHTS_NOT_CONFIRMED",
                          "AUTOMATION_NOT_ALLOWED"}:
            status_code = 422
        else:
            status_code = 400
        return JSONResponse(status_code=status_code, content=_json_error(exc.code, str(exc), exc.retryable, exc.details))


def _run_publish_job(job_id: str, payload: dict[str, Any], idempotency_key: str) -> None:
    store.update_job(job_id, "running", 10)
    started = time.perf_counter()
    try:
        result = invoke(payload["connector_key"], "publish", {
            "rendition":payload["rendition"], "destination":payload["destination"],
            "connection":payload.get("connection", {}), "idempotency_key":idempotency_key
        })
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        manifest = {"connector_key":payload["connector_key"],"simulation":True,"models":[],"providers":[payload["connector_key"]],
                    "settings":{"simulation_mode":SIMULATION_MODE},"seed":None,"timings_ms":{"publish":elapsed_ms},
                    "cost_estimate_usd":0.0,"warnings":["SIMULATION_ONLY: no external platform was contacted; this is not certification evidence."],
                    "rights":{"media_rights_confirmed_by_user":bool(payload["rendition"].get("rights_confirmed",False)),"ai_generated_media":bool(payload["rendition"].get("ai_generated",False))},
                    "content_sha256":sha256_fingerprint(json.dumps(payload["rendition"],sort_keys=True))}
        result["manifest"] = manifest
        store.update_job(job_id, "succeeded", 100, result=result)
    except ConnectorError as exc:
        store.update_job(job_id, "failed", 100, error={"code":exc.code,"message":str(exc),"retryable":exc.retryable,"details":exc.details or {}})
    except Exception as exc:  # Keep failure visible in job state; do not leak secrets.
        logger.exception("job_failed job_id=%s", job_id)
        store.update_job(job_id, "failed", 100, error={"code":"PLATFORM_UNAVAILABLE","message":"Job failed unexpectedly; inspect local logs.","retryable":True,"details":{"exception_type":type(exc).__name__}})


@app.post("/api/v1/publish", status_code=202)
def submit_publish(body: PublishRequest, background_tasks: BackgroundTasks, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    if not idempotency_key or not idempotency_key.strip():
        return JSONResponse(status_code=400, content=_json_error("IDEMPOTENCY_KEY_REQUIRED", "Provide an Idempotency-Key header."))
    payload = body.model_dump()
    request_hash = sha256_fingerprint(json.dumps(payload, sort_keys=True))
    try:
        job, is_new = store.create_job(idempotency_key.strip(), payload, request_hash)
    except ValueError:
        return JSONResponse(status_code=409, content=_json_error("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST", "This idempotency key was already used with a different request."))
    if is_new:
        background_tasks.add_task(_run_publish_job, job["job_id"], payload, idempotency_key.strip())
    return JSONResponse(status_code=202, content={"job_id":job["job_id"],"status":job["status"],"progress":job["progress"],"created":is_new,"status_url":f"/api/v1/jobs/{job['job_id']}"})


@app.get("/api/v1/jobs/{job_id}")
def job_status(job_id: str):
    job = store.get_job(job_id)
    if not job:
        return JSONResponse(status_code=404, content=_json_error("JOB_NOT_FOUND", "No job exists with that ID."))
    return {"job_id":job["job_id"],"status":job["status"],"progress":job["progress"],"result":job["result"],"error":job["error"],"created_at":job["created_at"],"updated_at":job["updated_at"]}



@app.post("/api/v1/artifacts/upload", status_code=201)
async def artifact_upload(
    file: UploadFile = File(...),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    if not idempotency_key or not idempotency_key.strip():
        return JSONResponse(status_code=400, content=_json_error(
            "IDEMPOTENCY_KEY_REQUIRED", "Provide an Idempotency-Key header."
        ))
    try:
        content = await file.read(artifacts.MAX_ARTIFACT_BYTES + 1)
        if not content:
            return JSONResponse(status_code=400, content=_json_error(
                "EMPTY_ARTIFACT", "The uploaded file is empty."
            ))
        if len(content) > artifacts.MAX_ARTIFACT_BYTES:
            return JSONResponse(status_code=413, content=_json_error(
                "ARTIFACT_TOO_LARGE",
                f"File exceeds the {artifacts.MAX_ARTIFACT_BYTES}-byte upload limit.",
                details={"max_bytes": artifacts.MAX_ARTIFACT_BYTES},
            ))

        filename = artifacts.clean_filename(file.filename)
        content_type = file.content_type or "application/octet-stream"
        request_sha256 = artifacts.request_fingerprint({
            "operation": "upload",
            "filename": filename,
            "content_type": content_type,
            "content_sha256": hashlib.sha256(content).hexdigest(),
        })
        saved = artifacts.get_existing_artifact(idempotency_key.strip(), request_sha256)
        if saved:
            return JSONResponse(status_code=200, content=saved)

        saved = artifacts.store_bytes(
            content, filename, content_type, idempotency_key.strip(), request_sha256
        )
        return JSONResponse(status_code=201, content=saved)
    except artifacts.ArtifactIdempotencyConflict as exc:
        return JSONResponse(status_code=409, content=_json_error(
            "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST", str(exc)
        ))
    except artifacts.ArtifactInputError as exc:
        return JSONResponse(status_code=422, content=_json_error("ARTIFACT_INPUT_INVALID", str(exc)))
    except artifacts.ArtifactStorageError:
        logger.exception("artifact_upload_storage_failed")
        return JSONResponse(status_code=503, content=_json_error(
            "ARTIFACT_STORAGE_UNAVAILABLE",
            "Artifact storage is unavailable; no secrets or provider details were returned.",
            retryable=True,
        ))
    finally:
        await file.close()


@app.post("/api/v1/artifacts/from-url", status_code=201)
def artifact_from_url(
    body: ArtifactURLRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    if not idempotency_key or not idempotency_key.strip():
        return JSONResponse(status_code=400, content=_json_error(
            "IDEMPOTENCY_KEY_REQUIRED", "Provide an Idempotency-Key header."
        ))

    request_sha256 = artifacts.request_fingerprint({
        "operation": "from_url", "url": body.url, "filename": body.filename
    })
    try:
        saved = artifacts.get_existing_artifact(idempotency_key.strip(), request_sha256)
        if saved:
            return JSONResponse(status_code=200, content=saved)

        content, filename, content_type = artifacts.fetch_url_content(body.url, body.filename)
        saved = artifacts.store_bytes(
            content, filename, content_type, idempotency_key.strip(), request_sha256
        )
        return JSONResponse(status_code=201, content=saved)
    except artifacts.ArtifactIdempotencyConflict as exc:
        return JSONResponse(status_code=409, content=_json_error(
            "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST", str(exc)
        ))
    except artifacts.ArtifactInputError as exc:
        return JSONResponse(status_code=422, content=_json_error("ARTIFACT_INPUT_INVALID", str(exc)))
    except artifacts.ArtifactFetchError as exc:
        return JSONResponse(status_code=502, content=_json_error(
            "ARTIFACT_URL_FETCH_FAILED", str(exc), retryable=True
        ))
    except artifacts.ArtifactStorageError:
        logger.exception("artifact_url_storage_failed")
        return JSONResponse(status_code=503, content=_json_error(
            "ARTIFACT_STORAGE_UNAVAILABLE",
            "Artifact storage is unavailable; no secrets or provider details were returned.",
            retryable=True,
        ))


@app.get("/api/v1/catalogue")
def catalogue_list():
    return {"items":store.list_destinations(),"count":len(store.list_destinations())}


@app.post("/api/v1/catalogue")
def catalogue_upsert(body: DestinationRequest):
    url = body.url.strip()
    if not url.startswith(("https://", "http://")):
        return JSONResponse(status_code=422, content=_json_error("INVALID_DESTINATION_URL", "Destination URL must begin with http:// or https://."))
    record = store.upsert_destination(body.model_dump())
    return {"item":record,"created_or_updated":True}


@app.post("/api/v1/rules/check")
def check_rules(payload: dict[str, Any]):
    try:
        return invoke(str(payload.get("connector_key", "discourse")), "validate", {
            "rendition": payload.get("rendition", {}),
            "destination": payload.get("destination", {}),
            "connection": payload.get("connection", {}),
        })
    except ConnectorError as exc:
        return JSONResponse(status_code=400, content=_json_error(exc.code, str(exc), exc.retryable, exc.details))


@app.post("/api/v1/security/webhook/verify")
async def webhook_verify(request: Request, x_incubrix_signature: str | None = Header(default=None, alias="X-IncuBrix-Signature")):
    body = await request.body()
    if not x_incubrix_signature:
        return JSONResponse(status_code=401, content=_json_error("WEBHOOK_SIGNATURE_MISSING", "X-IncuBrix-Signature is required."))
    try:
        valid = verify_webhook(body, x_incubrix_signature)
    except ValueError:
        return JSONResponse(status_code=503, content=_json_error("WEBHOOK_SECRET_NOT_CONFIGURED", "Webhook verification secret is not configured."))
    if not valid:
        return JSONResponse(status_code=401, content=_json_error("WEBHOOK_SIGNATURE_INVALID", "Signature did not match the request body."))
    return {"valid":True}
