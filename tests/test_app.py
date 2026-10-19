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
