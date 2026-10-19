from fastapi.testclient import TestClient
from app.main import app
from app import store

client = TestClient(app)
store.init_db()


def test_health_and_registry():
    assert client.get('/health').json()['status'] == 'ok'
    registry = client.get('/api/v1/connectors').json()
    assert {x['key'] for x in registry['connectors']} == {'discourse','lemmy','devto','ghost','signed_webhook','assisted'}
    assert all(x['certification_status'] == 'SIMULATION_ONLY_NOT_CERTIFIED' for x in registry['connectors'])


def test_contract_validate_and_assist_pack():
    r = client.post('/connector/v1/discourse/validate', json={'rendition':{'title':'Test','text':'Body'},'destination':{'platform_key':'discourse'},'connection':{}})
    assert r.status_code == 200
    assert r.json()['ok'] is True
    r = client.post('/connector/v1/assisted/build_assist_pack', json={'rendition':{'text':'Ready to post'},'destination':{'url':'https://example.invalid'}})
    assert r.status_code == 200
    assert 'checklist' in r.json()


def test_publish_requires_idempotency_key():
    response = client.post('/api/v1/publish', json={'connector_key':'discourse','rendition':{'title':'Hello','text':'World'},'destination':{'url':'https://example.invalid','platform_key':'discourse'}})
    assert response.status_code == 400
    assert response.json()['error']['code'] == 'IDEMPOTENCY_KEY_REQUIRED'


def test_rule_engine_blocks_self_promo():
    response = client.post('/api/v1/rules/check', json={'connector_key':'discourse','rendition':{'title':'Ad','text':'Buy my thing','is_promotional':True},'destination':{'platform_key':'discourse','self_promo_allowed':False}})
    assert response.status_code == 200
    assert response.json()['ok'] is False
    assert response.json()['violations'][0]['code'] == 'DEST_RULE_SELF_PROMO_BLOCKED'


def test_publish_job_is_idempotent():
    import uuid
    key = "pytest-" + uuid.uuid4().hex
    payload = {
        "connector_key":"discourse",
        "rendition":{"title":"Idempotency test", "text":"Same key must not create duplicates", "content_type":"text", "rights_confirmed":True},
        "destination":{"url":"https://example.invalid/test", "platform_key":"discourse", "self_promo_allowed":True}
    }
    first = client.post('/api/v1/publish', json=payload, headers={'Idempotency-Key':key})
    second = client.post('/api/v1/publish', json=payload, headers={'Idempotency-Key':key})
    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()['job_id'] == second.json()['job_id']
    assert first.json()['created'] is True
    assert second.json()['created'] is False
    job = client.get(first.json()['status_url'] if first.json()['status_url'].startswith('/') else '/'+first.json()['status_url'])
    assert job.status_code == 200
    assert job.json()['status'] in {'succeeded', 'running', 'queued'}


def test_hmac_signature_verification():
    from app.security import sign_webhook, verify_webhook
    payload = b'{"event":"test"}'
    signature = sign_webhook(payload, secret='unit-test-secret')
    assert verify_webhook(payload, signature, secret='unit-test-secret') is True
    assert verify_webhook(payload, signature, secret='wrong-secret') is False


def test_publish_requires_rights_confirmation():
    import uuid
    key = "rights-" + uuid.uuid4().hex
    payload = {
        "connector_key": "discourse",
        "rendition": {"title": "Rights check", "text": "Test body", "rights_confirmed": False},
        "destination": {"url": "https://example.invalid/rights", "platform_key": "discourse"},
    }
    response = client.post("/api/v1/publish", json=payload, headers={"Idempotency-Key": key})
    assert response.status_code == 202
    job = client.get(response.json()["status_url"]).json()
    assert job["status"] == "failed"
    assert job["error"]["code"] == "CONTENT_RIGHTS_NOT_CONFIRMED"


def test_persistent_frequency_cap_blocks_second_distinct_post():
    import uuid
    destination_url = "https://example.invalid/frequency-" + uuid.uuid4().hex
    common = {
        "connector_key": "discourse",
        "destination": {"url": destination_url, "platform_key": "discourse", "frequency_cap": 1,
                        "frequency_window_seconds": 604800, "self_promo_allowed": True},
    }
    first_payload = {**common, "rendition": {"title": "First", "text": "Post 1", "rights_confirmed": True}}
    first = client.post("/api/v1/publish", json=first_payload, headers={"Idempotency-Key": "freq-1-" + uuid.uuid4().hex})
    assert first.status_code == 202
    first_job = client.get(first.json()["status_url"]).json()
    assert first_job["status"] == "succeeded"

    second_payload = {**common, "rendition": {"title": "Second", "text": "Post 2", "rights_confirmed": True}}
    second = client.post("/api/v1/publish", json=second_payload, headers={"Idempotency-Key": "freq-2-" + uuid.uuid4().hex})
    assert second.status_code == 202
    second_job = client.get(second.json()["status_url"]).json()
    assert second_job["status"] == "failed"
    assert second_job["error"]["code"] == "DEST_RULE_FREQUENCY_CAP"


def test_same_connector_idempotency_key_rejects_changed_payload():
    import uuid
    key = "connector-idem-" + uuid.uuid4().hex
    destination = {"url": "https://example.invalid/direct-idem-" + uuid.uuid4().hex,
                   "platform_key": "discourse", "self_promo_allowed": True}
    base = {"destination": destination, "connection": {}}
    first = client.post("/connector/v1/discourse/publish", json={
        **base, "rendition": {"title": "Original", "text": "Body", "rights_confirmed": True},
        "idempotency_key": key,
    })
    assert first.status_code == 200
    second = client.post("/connector/v1/discourse/publish", json={
        **base, "rendition": {"title": "Changed", "text": "Different body", "rights_confirmed": True},
        "idempotency_key": key,
    })
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST"


def test_manual_only_destination_rejects_automatic_publish():
    import uuid
    payload = {
        "connector_key": "discourse",
        "rendition": {"title": "Manual only", "text": "Text", "rights_confirmed": True},
        "destination": {"url": "https://example.invalid/manual-" + uuid.uuid4().hex,
                        "platform_key": "discourse", "automation_allowed": False},
    }
    response = client.post("/api/v1/publish", json=payload, headers={"Idempotency-Key": "manual-" + uuid.uuid4().hex})
    assert response.status_code == 202
    job = client.get(response.json()["status_url"]).json()
    assert job["status"] == "failed"
    assert job["error"]["code"] == "AUTOMATION_NOT_ALLOWED"


def test_ai_disclosure_required_is_enforced():
    response = client.post("/api/v1/rules/check", json={
        "connector_key": "discourse",
        "rendition": {"title": "AI post", "text": "Body", "ai_disclosure": False},
        "destination": {"platform_key": "discourse", "disclosure_required": True},
    })
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert response.json()["violations"][0]["code"] == "DEST_RULE_AI_DISCLOSURE_REQUIRED"


def test_no_links_destination_policy_is_enforced():
    response = client.post("/api/v1/rules/check", json={
        "connector_key": "discourse",
        "rendition": {"title": "Link post", "text": "Read https://example.com/article"},
        "destination": {"platform_key": "discourse", "link_policy": "no_links"},
    })
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert response.json()["violations"][0]["code"] == "DEST_RULE_LINK_POLICY"
