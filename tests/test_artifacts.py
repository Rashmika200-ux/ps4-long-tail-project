from fastapi.testclient import TestClient
from app import artifacts
from app.main import app


def fake_saved(content, filename, content_type, idempotency_key, request_sha256):
    return {
        "artifact_id": "test-artifact",
        "filename": filename,
        "content_type": content_type,
        "size_bytes": len(content),
        "download_url": "http://localhost:8333/test-link",
        "download_expires_seconds": 3600,
        "manifest": {"kind": "artifact", "request_sha256": request_sha256},
    }


def test_upload_requires_idempotency_key():
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/artifacts/upload",
            files={"file": ("hello.txt", b"hello", "text/plain")},
        )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"


def test_upload_returns_manifest_and_download_link(monkeypatch):
    monkeypatch.setattr(artifacts, "get_existing_artifact", lambda *args, **kwargs: None)
    monkeypatch.setattr(artifacts, "store_bytes", fake_saved)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/artifacts/upload",
            headers={"Idempotency-Key": "test-upload-1"},
            files={"file": ("hello.txt", b"hello", "text/plain")},
        )
    assert response.status_code == 201
    assert response.json()["filename"] == "hello.txt"
    assert response.json()["download_url"].startswith("http")
    assert response.json()["manifest"]["kind"] == "artifact"


def test_from_url_returns_saved_artifact(monkeypatch):
    monkeypatch.setattr(artifacts, "get_existing_artifact", lambda *args, **kwargs: None)
    monkeypatch.setattr(artifacts, "fetch_url_content",
                        lambda url, filename=None: (b"from url", filename or "page.txt", "text/plain"))
    monkeypatch.setattr(artifacts, "store_bytes", fake_saved)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/artifacts/from-url",
            headers={"Idempotency-Key": "test-url-1"},
            json={"url": "https://example.com/page.txt"},
        )
    assert response.status_code == 201
    assert response.json()["filename"] == "page.txt"
    assert response.json()["manifest"]["kind"] == "artifact"


def test_from_url_rejects_non_http_scheme(monkeypatch):
    monkeypatch.setattr(artifacts, "get_existing_artifact", lambda *args, **kwargs: None)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/artifacts/from-url",
            headers={"Idempotency-Key": "test-url-bad"},
            json={"url": "ftp://example.com/file.txt"},
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "ARTIFACT_INPUT_INVALID"
