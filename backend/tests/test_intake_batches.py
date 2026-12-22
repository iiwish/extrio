import pytest
from fastapi.testclient import TestClient
from test_collector_input import collector_store as collector_store
from test_collector_lifecycle import validate_schema
from test_store_pg import pg_store as pg_store
from test_users import PASSWORDS, login_client, make_user
from test_users import user_store as user_store

from extrio import app, network_controls
from extrio.job_control import finish_resources

BASE = "/api/v1/intake-batches"
HEADERS = {"Idempotency-Key": "intake-create-test-0001"}
BODY = {"collectionName": "采购", "intent": "公告", "sources": [{"entryUrl": "https://example.com/list"}]}


def test_intake_queue_status_retry_and_replay(collector_store):
    db = collector_store
    with TestClient(app.app) as client:
        sources = BODY["sources"] * 2 + [{"entryUrl": "https://user:unsafe@example.com/index"}, {"entryUrl": "https://example.com/b"}]
        body = {**BODY, "sources": sources, "autoExplore": True, "name": "批次一"}
        created = client.post(BASE, headers=HEADERS, json=body)
        assert created.status_code == 201, created.text
        assert "unsafe" not in created.text
        batch = created.json()
        validate_schema("IntakeBatchDetail", batch)
        assert batch["counts"] == dict(total=4, created=0, exploring=2, readyForReview=0, failed=0, duplicate=1, invalid=1)
        assert [row["status"] for row in batch["items"]] == ["exploring", "duplicate", "invalid", "exploring"]
        assert client.post(BASE, headers=HEADERS, json=body).json() == batch
        assert client.post(BASE, headers=HEADERS, json=BODY).status_code == 409
        url = BASE + "/" + batch["id"]
        assert db.claim_job(60, available=("http", "browser")) is None
        first, second = db.claim_job(60, available=("ai",)), db.claim_job(60, available=("ai",))
        assert db.claim_job(60) is None
        assert first["kind"] == second["kind"] == "explore"
        assert first["payload"]["aiRunId"] == batch["items"][0]["aiRunId"]
        with db.transaction() as conn:
            finish_resources(db, conn, first, {"code": "EXPLORATION_FAILED", "message": "failure"})
            db.update_ai_run(second["payload"]["aiRunId"], conn, status="succeeded", resultStatus="candidate_ready")
            collector = db.get_collector(second["payload"]["collectorId"], conn)
            collector.update(status="ready_review", activeOperationId=None)
            db.save_collector(collector, conn)
        failed = client.get(url).json()
        assert failed["items"][0]["status"] == "failed" and failed["items"][0]["errorMessage"]
        assert failed["items"][3]["status"] == "ready_for_review"
        listed = client.get(BASE + "?limit=1&page=1").json()
        validate_schema("IntakeBatchList", listed)
        assert listed["items"][0]["counts"] == failed["counts"] == {**batch["counts"], "failed": 1, "readyForReview": 1, "exploring": 0}
        retry = url + "/retry-failed"
        assert client.post(retry).status_code == 400
        result = client.post(retry, headers=HEADERS).json()
        assert result["counts"] == {**failed["counts"], "failed": 0, "exploring": 1}
        assert result["items"][0]["aiRunId"] != first["payload"]["aiRunId"]
        assert client.post(retry, headers=HEADERS).json() == result
        assert client.post(retry, headers={"Idempotency-Key": "intake-second-retry"}).json() == result
        assert db.claim_job(60)["payload"]["aiRunId"] == result["items"][0]["aiRunId"]
        assert db.claim_job(60) is None
        duplicate = client.post(BASE, headers={"Idempotency-Key": "intake-duplicate-again"}, json=BODY).json()
        assert duplicate["counts"]["duplicate"] == 1 and duplicate["collectionId"] is None
        assert client.get(BASE + "?limit=1&page=2").json()["items"][0]["id"] == batch["id"]


def test_opt_out_and_network_preflight(collector_store, monkeypatch):
    with TestClient(app.app) as client:
        assert client.get(BASE + "/unknown").status_code == 404
        assert client.post(BASE, headers=HEADERS, json={**BODY, "autoExplore": 1}).status_code == 422
        result = client.post(BASE, headers=HEADERS, json={**BODY, "autoExplore": False}).json()
        assert result["counts"]["created"] == 1 and collector_store.claim_job(60) is None
        cid = result["items"][0]["collectorId"]
        res = client.post(f"/api/v1/collectors/{cid}/explorations", headers=HEADERS)
        assert res.status_code == 202
        assert client.get(BASE + "/" + result["id"]).json()["items"][0]["aiRunId"] == res.json()["aiRunId"]
        assert collector_store.claim_job(60)["kind"] == "explore"

        def offline(*args):
            raise network_controls.NetworkError("PROXY_UNAVAILABLE")

        with monkeypatch.context() as patch:
            patch.setattr(network_controls, "plan", offline)
            body = {**BODY, "sources": [{"entryUrl": "https://example.com/blocked"}]}
            batch = client.post(BASE, headers={"Idempotency-Key": "network-preflight-test"}, json=body).json()
            assert batch["items"][0]["status"] == "failed" and collector_store.claim_job(60) is None
        retried = client.post(BASE + "/" + batch["id"] + "/retry-failed", headers=HEADERS).json()
        assert retried["items"][0]["status"] == "exploring"


@pytest.mark.parametrize("role", ["engineer", "reviewer", "viewer"])
def test_batch_permissions(user_store, role):
    make_user(user_store, role, role)
    client = login_client(role, PASSWORDS[role])
    allowed = role == "engineer"
    response = client.post(BASE, headers=HEADERS, json=BODY)
    assert response.status_code == (201 if allowed else 403)
    url = BASE + "/" + response.json().get("id", "unknown")
    assert client.get(BASE).status_code == client.get(url).status_code == (200 if allowed else 403)
    assert client.post(url + "/retry-failed", headers=HEADERS).status_code == (200 if allowed else 403)
