import json
import os
from datetime import datetime, timedelta
from unittest.mock import patch

import models
import feishu_integration as feishu
from test_calendar_api import seed, payload, availability


ENV = {"FEISHU_APP_ID": "cli_test", "FEISHU_APP_SECRET": "test-secret",
       "FEISHU_CALENDAR_ENABLED": "true", "FEISHU_NOTIFICATIONS_ENABLED": "true",
       "FEISHU_TOKEN_ENCRYPTION_KEY": "dHR0dHR0dHR0dHR0dHR0dHR0dHR0dHR0dHR0dHR0dHQ="}


def test_feishu_snow_secret_credentials():
    with patch.dict(os.environ, {"1345_secret_key": "cli_snow", "1345_secret_value": "sample"}, clear=True):
        assert feishu.configured()
        assert feishu.app_credentials() == ("cli_snow", "sample")
        with patch.dict(os.environ, {"1345_secret_value": "", "FEISHU_APP_SECRET": "other"}):
            assert not feishu.configured()


def setup_binding(db):
    person, candidate = seed(db)
    user = models.User(email="interviewer@corp.test", name=person.name,
                       role="Interviewer", company="Test", hashed_password="unused")
    db.add(user)
    db.flush()
    db.add_all([
        models.InterviewerAccount(interviewer_id=person.id, user_id=user.id),
        models.FeishuAccount(user_id=user.id, app_id="cli_test", open_id="ou_verified", email=user.email),
        models.CalendarIdentity(interviewer_id=person.id, feishu_open_id="ou_verified"),
    ])
    db.commit()
    from feishu_onboarding import save_grant
    grant = models.FeishuUserGrant(user_id=user.id, app_id="cli_test", open_id="ou_verified")
    with patch.dict(os.environ, ENV):
        save_grant(grant, {
            "access_token": "calendar-user-token", "refresh_token": "calendar-refresh-token",
            "scope": "calendar:calendar.free_busy:read offline_access",
            "expires_in": 7200, "refresh_token_expires_in": 604800,
        })
    db.add(grant)
    db.commit()
    return person, candidate, user


def response(data, status=200):
    result = type("Response", (), {})()
    result.status_code = status
    result.json = lambda: data
    return result


def transport(url, **kwargs):
    if url.endswith("/auth/v3/tenant_access_token/internal"):
        assert kwargs["json"]["app_secret"] == ENV["FEISHU_APP_SECRET"]
        return response({"code": 0, "tenant_access_token": "tenant-test-token", "expire": 7200})
    expected_token = "calendar-user-token" if url.endswith("/calendar/v4/freebusy/list") else "tenant-test-token"
    assert kwargs["headers"]["Authorization"] == "Bearer " + expected_token
    if url.endswith("/contact/v3/users/batch_get_id"):
        assert kwargs["params"] == {"user_id_type": "open_id"}
        return response({"code": 0, "data": {"user_list": [
            {"user_id": "ou_verified", "email": kwargs["json"]["emails"][0]}
        ]}})
    if url.endswith("/calendar/v4/freebusy/list"):
        assert kwargs["params"] == {"user_id_type": "open_id"}
        assert kwargs["json"]["user_id"] == "ou_verified"
        return response({"code": 0, "data": {"freebusy_list": [
            {"start_time": "2026-11-02T10:00:00+08:00", "end_time": "2026-11-02T11:00:00+08:00"}
        ]}})
    if url.endswith("/im/v1/messages"):
        assert kwargs["params"] == {"receive_id_type": "open_id"}
        assert kwargs["json"]["receive_id"] == "ou_verified"
        text = json.loads(kwargs["json"]["content"])["text"]
        assert "Calendar Candidate" in text and "北京时间" in text
        assert "resume" not in text and "test-secret" not in text
        return response({"code": 0, "data": {"message_id": "om_test"}})
    raise AssertionError("Unexpected Feishu path")


def test_feishu_account_admin_confirmation_and_stale_preview(client, db_session, admin_headers, make_auth_headers):
    person, _, user = setup_binding(db_session)
    db_session.query(models.FeishuAccount).delete()
    db_session.commit()
    base = f"/api/settings/interviewers/{person.id}/feishu"
    recruiter = make_auth_headers("feishu-hr@corp.test", "Recruiter", "HR")
    with patch.dict(os.environ, ENV), patch.object(feishu.httpx, "post", side_effect=transport):
        feishu._tokens.clear()
        assert client.get("/api/settings/feishu", headers=recruiter).status_code == 403
        assert client.post(base + "/lookup", headers=recruiter).status_code == 403
        preview = client.post(base + "/lookup", headers=admin_headers).json()
        assert preview["user_id"] == user.id and preview["open_id"] == "ou_verified"
        bad = dict(preview, user_id=user.id + 1)
        assert client.request("PUT", base, json=bad, headers=admin_headers).status_code == 409
        assert client.request("PUT", base, json=preview, headers=recruiter).status_code == 403
        assert client.request("PUT", base, json=preview, headers=admin_headers).status_code == 200
        listing = client.get("/api/settings/feishu", headers=admin_headers).json()
        assert listing["interviewers"][0]["status"] == "bound"
        assert "secret" not in json.dumps(listing)
        user.email = "renamed@corp.test"
        db_session.commit()
        assert client.get("/api/settings/feishu", headers=admin_headers).json()["interviewers"][0]["status"] == "stale"
        assert client.request("PUT", base, json=preview, headers=admin_headers).status_code == 409
        assert client.delete(base, headers=admin_headers).status_code == 200
        assert not db_session.query(models.FeishuAccount).count()
        assert not db_session.query(models.CalendarIdentity).count()


def test_feishu_real_transport_calendar_and_delivery_idempotent(client, db_session, admin_headers):
    person, candidate, _ = setup_binding(db_session)
    with patch.dict(os.environ, ENV), patch.object(feishu.httpx, "post", side_effect=transport) as http:
        feishu._tokens.clear()
        data = availability(client, admin_headers, person).json()
        assert data["external_status"] == "connected"
        assert next(slot for slot in data["slots"] if slot["time"] == "10:00")["external_busy"]
        created = client.post("/api/interviews", json=payload(person, candidate), headers=admin_headers)
        assert created.status_code == 200, created.text
        assert created.json()["feishu_notification"]["status"] == "sent"
        url = f"/api/interviews/{created.json()['id']}/feishu-notification"
        assert client.post(url + "/retry", headers=admin_headers).json()["status"] == "sent"
        assert len([call for call in http.call_args_list if call.args[0].endswith("/im/v1/messages")]) == 1
        assert len([call for call in http.call_args_list if "tenant_access_token" in call.args[0]]) == 1


def test_feishu_lookup_failures_never_bind(client, db_session, admin_headers):
    person, _, _ = setup_binding(db_session)
    db_session.query(models.FeishuAccount).delete()
    db_session.commit()
    for users in ([], [{"user_id": "ou_wrong", "email": "wrong@corp.test"}],
                  [{"user_id": "user-id", "email": "interviewer@corp.test"}],
                  [{"user_id": "ou_one", "email": "interviewer@corp.test", "status": {"is_resigned": True}}]):
        with patch.dict(os.environ, ENV), patch.object(feishu.FeishuClient, "request", return_value={"user_list": users}):
            result = client.post(f"/api/settings/interviewers/{person.id}/feishu/lookup", headers=admin_headers)
            assert result.status_code == 503
            assert not db_session.query(models.FeishuAccount).count()


def test_feishu_calendar_malformed_unverified_and_changed_app_fail_closed(client, db_session, admin_headers):
    person, candidate, _ = setup_binding(db_session)
    for result in ({}, {"freebusy_list": None}, {"freebusy_list": [{"start_time": "2026-11-02T09:00", "end_time": "2026-11-02T10:00"}]},
                   {"freebusy_list": [{"start_time": "garbage", "end_time": "garbage"}]}):
        with patch.dict(os.environ, ENV), patch.object(feishu.FeishuClient, "request", return_value=result):
            assert availability(client, admin_headers, person).json()["external_status"] == "unavailable"
            assert client.post("/api/interviews", json=payload(person, candidate), headers=admin_headers).status_code == 503
    with patch.dict(os.environ, dict(ENV, FEISHU_APP_ID="cli_other")), patch.object(feishu.httpx, "post") as http:
        assert availability(client, admin_headers, person).json()["external_status"] == "unavailable"
        http.assert_not_called()
    db_session.query(models.FeishuAccount).delete()
    db_session.commit()
    with patch.dict(os.environ, ENV), patch.object(feishu.httpx, "post") as http:
        assert availability(client, admin_headers, person).json()["external_status"] == "unavailable"
        http.assert_not_called()


def test_missing_daily_list_rechecks_covering_window(client, db_session, admin_headers):
    person, _, _ = setup_binding(db_session)
    rows = [{"start_time": "2026-12-11T23:00:00+08:00", "end_time": "2026-12-12T10:00:00+08:00"}]
    with patch.dict(os.environ, ENV), patch.object(feishu.FeishuClient, "request",
            side_effect=[{}, {"freebusy_list": rows}]) as request:
        data = availability(client, admin_headers, person, day="2026-12-12").json()
    assert request.call_count == 2
    assert data["external_status"] == "connected"
    slots = data["slots"]
    assert [slot["time"] for slot in slots] == [f"{hour:02}:00" for hour in range(24)]
    assert slots[0]["external_busy"] and slots[9]["external_busy"]
    assert slots[10]["isFree"] and slots[23]["isFree"]
    assert slots[23]["end_time"] == "2026-12-13T00:00:00"


def test_feishu_calendar_accepts_nanosecond_busy_times(client, db_session, admin_headers):
    person, _, _ = setup_binding(db_session)
    response = {"freebusy_list": [{"start_time": "2026-11-02T10:00:00.123456789+08:00",
                                   "end_time": "2026-11-02T11:00:00.123456789+08:00"}]}
    with patch.dict(os.environ, ENV), patch.object(feishu.FeishuClient, "request", return_value=response):
        data = availability(client, admin_headers, person).json()
    assert data["external_status"] == "connected"
    assert next(slot for slot in data["slots"] if slot["time"] == "10:00")["external_busy"] is True


def test_feishu_failed_delivery_preserves_interview_and_retry_uuid(client, db_session, admin_headers, make_auth_headers):
    person, candidate, _ = setup_binding(db_session)
    def fail_message(url, **kwargs):
        if url.endswith("/im/v1/messages"):
            raise TimeoutError("test-secret upstream private detail")
        return transport(url, **kwargs)
    with patch.dict(os.environ, ENV), patch.object(feishu.httpx, "post", side_effect=fail_message):
        feishu._tokens.clear()
        result = client.post("/api/interviews", json=payload(person, candidate), headers=admin_headers)
        assert result.status_code == 200, result.text
        assert result.json()["feishu_notification"]["status"] == "unknown"
        assert "test-secret" not in result.text
    row = db_session.query(models.FeishuDelivery).one()
    original_uuid = row.uuid
    url = f"/api/interviews/{result.json()['id']}/feishu-notification"
    stranger = make_auth_headers("feishu-stranger@corp.test", "Interviewer", "Stranger")
    with patch.dict(os.environ, ENV), patch.object(feishu.httpx, "post", side_effect=transport) as http:
        assert client.get(url, headers=stranger).status_code == 403
        assert client.post(url + "/retry", headers=stranger).status_code == 403
        retried = client.post(url + "/retry", headers=admin_headers).json()
        assert retried["status"] == "sent"
        sent = next(call for call in http.call_args_list if call.args[0].endswith("/im/v1/messages"))
        assert sent.kwargs["json"]["uuid"] == original_uuid
    assert db_session.query(models.Interview).count() == 1
    db_session.refresh(candidate)
    assert candidate.stage == "面试中"


def test_feishu_uncertain_expired_and_sending_messages_not_resent(client, db_session, admin_headers):
    person, candidate, _ = setup_binding(db_session)
    with patch.dict(os.environ, dict(ENV, FEISHU_CALENDAR_ENABLED="false")), patch.object(
            feishu.FeishuClient, "token", side_effect=feishu.FeishuError("配置错误")):
        result = client.post("/api/interviews", json=payload(person, candidate), headers=admin_headers)
        assert result.status_code == 200, result.text
    row = db_session.query(models.FeishuDelivery).one()
    row.status, row.first_attempt_at = "unknown", datetime.utcnow() - timedelta(hours=2)
    db_session.commit()
    url = f"/api/interviews/{result.json()['id']}/feishu-notification"
    with patch.dict(os.environ, ENV), patch.object(feishu.httpx, "post") as http:
        assert client.get(url, headers=admin_headers).json()["can_retry"] is False
        assert client.post(url + "/retry", headers=admin_headers).json()["status"] == "unknown"
        row.status = "sending"
        db_session.commit()
        assert client.post(url + "/retry", headers=admin_headers).json()["status"] == "sending"
        http.assert_not_called()


def test_feishu_rejection_hides_errors_and_recipient_change_never_sends(client, db_session, admin_headers):
    person, candidate, _ = setup_binding(db_session)
    def reject(url, **kwargs):
        if url.endswith("/im/v1/messages"):
            return response({"code": 99991672, "msg": "test-secret private user info"})
        return transport(url, **kwargs)
    with patch.dict(os.environ, ENV), patch.object(feishu.httpx, "post", side_effect=reject):
        feishu._tokens.clear()
        result = client.post("/api/interviews", json=payload(person, candidate), headers=admin_headers)
        assert result.json()["feishu_notification"]["status"] == "failed"
        assert "test-secret" not in result.text
    account = db_session.query(models.FeishuAccount).one()
    account.open_id = "ou_changed"
    db_session.commit()
    with patch.dict(os.environ, ENV), patch.object(feishu.httpx, "post") as http:
        result = client.post(f"/api/interviews/{result.json()['id']}/feishu-notification/retry", headers=admin_headers)
        assert result.json()["status"] == "failed"
        http.assert_not_called()


def test_feishu_notification_disabled_has_no_transport(client, db_session, admin_headers):
    person, candidate = seed(db_session)
    with patch.dict(os.environ, {"FEISHU_CALENDAR_ENABLED": "false", "FEISHU_NOTIFICATIONS_ENABLED": "false"}), patch.object(
            feishu.httpx, "post") as http:
        result = client.post("/api/interviews", json=payload(person, candidate), headers=admin_headers)
        assert result.status_code == 200
        assert result.json()["feishu_notification"]["status"] == "not_sent"
        assert not result.json()["feishu_notification"]["can_retry"]
        http.assert_not_called()


def test_feishu_delivery_claim_blocks_concurrent_sender(client, db_session, admin_headers):
    from sqlalchemy.orm import Session
    person, candidate, _ = setup_binding(db_session)
    observed = []
    def concurrent_transport(url, **kwargs):
        if url.endswith("/im/v1/messages"):
            with Session(bind=db_session.get_bind()) as other:
                interview = other.query(models.Interview).one()
                state = feishu.send_invitation(other, interview)
                assert state["status"] == "sending" and not state["can_retry"]
                observed.append(state)
        return transport(url, **kwargs)
    with patch.dict(os.environ, ENV), patch.object(feishu.httpx, "post", side_effect=concurrent_transport) as http:
        feishu._tokens.clear()
        result = client.post("/api/interviews", json=payload(person, candidate), headers=admin_headers)
        assert result.json()["feishu_notification"]["status"] == "sent"
        assert len(observed) == 1
        assert len([call for call in http.call_args_list if call.args[0].endswith("/im/v1/messages")]) == 1


def test_feishu_empty_busy_window_is_only_free_after_verified_success(client, db_session, admin_headers):
    person, candidate, _ = setup_binding(db_session)
    with patch.dict(os.environ, ENV), patch.object(feishu.FeishuClient, "request", return_value={"freebusy_list": []}):
        data = availability(client, admin_headers, person).json()
        assert data["external_status"] == "connected"
        assert all(slot["isFree"] and slot["external_busy"] is False for slot in data["slots"])


def test_feishu_late_link_can_send_once_but_cancelled_cannot(client, db_session, admin_headers):
    person, candidate, _ = setup_binding(db_session)
    with patch.dict(os.environ, {"FEISHU_CALENDAR_ENABLED": "false", "FEISHU_NOTIFICATIONS_ENABLED": "false"}):
        result = client.post("/api/interviews", json=payload(person, candidate), headers=admin_headers)
    url = f"/api/interviews/{result.json()['id']}/feishu-notification"
    with patch.dict(os.environ, ENV), patch.object(feishu.httpx, "post", side_effect=transport) as http:
        feishu._tokens.clear()
        assert client.get(url, headers=admin_headers).json()["can_retry"]
        assert client.post(url + "/retry", headers=admin_headers).json()["status"] == "sent"
        assert client.post(url + "/retry", headers=admin_headers).json()["status"] == "sent"
        assert len([call for call in http.call_args_list if call.args[0].endswith("/im/v1/messages")]) == 1
    interview = db_session.query(models.Interview).one()
    db_session.query(models.FeishuDelivery).delete()
    interview.status = "已取消"
    db_session.commit()
    with patch.dict(os.environ, ENV), patch.object(feishu.httpx, "post") as http:
        assert not client.post(url + "/retry", headers=admin_headers).json()["can_retry"]
        http.assert_not_called()
