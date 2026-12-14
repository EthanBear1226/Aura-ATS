import json
import os
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import anyio
import pytest
from cryptography.fernet import InvalidToken

import feishu_onboarding as onboarding
import models
from feishu_integration import FeishuClient, FeishuError
from httpx_compat import httpx


ENV = {
    "FEISHU_APP_ID": "cli_onboarding", "FEISHU_APP_SECRET": "server-secret",
    "FEISHU_TOKEN_ENCRYPTION_KEY": "dHR0dHR0dHR0dHR0dHR0dHR0dHR0dHR0dHR0dHR0dHQ=",
    "AURA_PUBLIC_URL": "https://sep-aura.test",
    "FEISHU_CALENDAR_ENABLED": "false", "FEISHU_NOTIFICATIONS_ENABLED": "false",
}
TOKENS = {
    "access_token": "user-access-private", "refresh_token": "refresh-private",
    "scope": "calendar:calendar.free_busy:read offline_access",
    "expires_in": 7200, "refresh_token_expires_in": 604800, "code": 0,
}


def browser_request(method, url, **kwargs):
    async def send():
        from main import app
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="https://sep-aura.test", follow_redirects=False) as browser:
            return await browser.request(method, url, **kwargs)
    return anyio.run(send)


def response(data, status=200):
    row = type("Response", (), {})()
    row.status_code = status
    row.json = lambda: data
    return row


def invite(client, headers, **extra):
    messages = []
    def post(path, body, token=None, params=None, delivery=False):
        assert path == "/im/v1/messages" and body["receive_id"] == "ou_invited"
        messages.append(json.loads(body["content"])["text"])
        return {"code": 0, "data": {"message_id": "om_activation"}}
    with patch.object(FeishuClient, "lookup", return_value="ou_invited"), patch.object(
            FeishuClient, "token", return_value="tenant"), patch.object(FeishuClient, "_post", side_effect=post):
        result = client.post("/api/settings/feishu/onboarding", headers=headers,
                             json=dict({"email": "person@corp.test", "name": "Invited Person"}, **extra))
    assert result.status_code == 200, result.text
    token = re.search(r"#token=([A-Za-z0-9_-]+)", messages[0]).group(1)
    assert "https://sep-aura.test/feishu-activate.html#token=" in messages[0]
    return result.json(), token


def start(token, calendar=True):
    result = browser_request("POST", "/api/auth/feishu/activate", json={"token": token})
    assert result.status_code == 200, result.text
    query = parse_qs(urlsplit(result.json()["authorize_url"]).query)
    assert query["redirect_uri"] == ["https://sep-aura.test" + onboarding.CALLBACK_PATH]
    assert query["code_challenge_method"] == ["S256"]
    assert query["prompt"] == ["consent"]
    if calendar:
        assert set(query["scope"][0].split()) == set(onboarding.SCOPES)
    else:
        assert "scope" not in query
    assert "httponly" in result.headers["set-cookie"].lower()
    assert "secure" in result.headers["set-cookie"].lower()
    return query, dict(result.cookies)


def complete(query, cookies, info=None, tokens=None):
    with patch.object(onboarding, "oauth_request", return_value=tokens or TOKENS), patch.object(
            onboarding, "user_info", return_value=info or {"open_id": "ou_invited"}), patch.object(
            FeishuClient, "lookup", return_value="ou_invited"):
        return browser_request("GET", onboarding.CALLBACK_PATH,
                               params={"code": "one-use-code", "state": query["state"][0]}, cookies=cookies)


def test_feishu_email_invite_recipient_activation_creates_linked_account_and_login(client, db_session, admin_headers):
    with patch.dict(os.environ, ENV):
        created, token = invite(client, admin_headers)
        assert created["delivery_status"] == "sent"
        assert not db_session.query(models.User).filter_by(email="person@corp.test").count()
        invitation = db_session.query(models.FeishuOnboarding).one()
        assert invitation.token_hash != token and len(invitation.token_hash) == 64
        query, cookies = start(token)
        flow = db_session.query(models.FeishuOAuthFlow).one()
        assert query["code_challenge"][0] == onboarding.WebApplicationClient("test").create_code_challenge(flow.verifier, "S256")
        result = complete(query, cookies)
        assert result.status_code == 303 and result.headers["location"] == "/feishu-activate.html?complete=1"
        db_session.expire_all()
        user = db_session.query(models.User).filter_by(email="person@corp.test").one()
        assert user.role == "Interviewer"
        binding = db_session.query(models.InterviewerAccount).filter_by(user_id=user.id).one()
        assert db_session.query(models.CalendarIdentity).filter_by(interviewer_id=binding.interviewer_id).one().feishu_open_id == "ou_invited"
        assert db_session.query(models.FeishuAccount).filter_by(user_id=user.id).one().open_id == "ou_invited"
        grant = db_session.query(models.FeishuUserGrant).one()
        assert TOKENS["access_token"] not in grant.access_token and TOKENS["refresh_token"] not in grant.refresh_token
        assert onboarding.calendar_token(db_session, db_session.query(models.FeishuAccount).one()) == TOKENS["access_token"]
        assert invitation.status == "activated"
        directory = client.get("/api/settings/feishu/onboarding", headers=admin_headers)
        assert directory.json()["interviewers"][0]["calendar_authorized"] is True
        assert "private" not in directory.text and "secret" not in directory.text
        assert "no-store" in directory.headers["cache-control"]
        session_cookies = dict(result.cookies)
        session = browser_request("POST", "/api/auth/feishu/session", cookies=session_cookies)
        assert session.status_code == 200 and session.json()["user"]["role"] == "Interviewer"
        assert client.get("/api/auth/me", headers={"Authorization": "Bearer " + session.json()["access_token"]}).json()["id"] == user.id
        assert browser_request("POST", "/api/auth/feishu/session", cookies=session_cookies).status_code == 401
        assert browser_request("POST", "/api/auth/feishu/activate", json={"token": token}).status_code == 400
        assert "error=" in complete(query, cookies).headers["location"]


def test_feishu_invite_admin_only_readiness_validation_and_no_role_escalation(client, db_session, admin_headers, make_auth_headers):
    recruiter = make_auth_headers("hr-onboarding@test.local", "Recruiter")
    with patch.dict(os.environ, ENV), patch.object(FeishuClient, "lookup") as lookup:
        assert client.get("/api/settings/feishu/onboarding", headers=recruiter).status_code == 403
        assert client.post("/api/settings/feishu/onboarding", headers=recruiter, json={"email": "a@corp.test"}).status_code == 403
        assert client.post("/api/settings/feishu/onboarding", headers=admin_headers, json={"email": "broken"}).status_code == 422
        assert client.post("/api/settings/feishu/onboarding", headers=admin_headers,
                           json={"email": "a@corp.test", "role": "Admin"}).status_code == 422
        assert client.post("/api/settings/feishu/onboarding", headers=admin_headers, json={"email": "hr-onboarding@test.local"}).status_code == 409
        for value in ("http://localhost:18000", "https://wrong.test/path", "https://user:pass@corp.test"):
            with patch.dict(os.environ, {"AURA_PUBLIC_URL": value}):
                assert client.post("/api/settings/feishu/onboarding", headers=admin_headers, json={"email": "a@corp.test"}).status_code == 503
        with patch.dict(os.environ, {"FEISHU_TOKEN_ENCRYPTION_KEY": ""}):
            assert client.get("/api/settings/feishu/onboarding", headers=admin_headers).json()["ready"]
        lookup.assert_not_called()


@pytest.mark.parametrize("role", ["HiringManager", "Recruiter"])
def test_feishu_collaborator_activation_and_login_use_identity_only(client, db_session, admin_headers, role):
    department = models.Department(name="Research")
    db_session.add(department)
    db_session.commit()
    identity_tokens = {"access_token": "identity-token"}
    with patch.dict(os.environ, ENV):
        created, token = invite(client, admin_headers, role=role, department_id=department.id)
        row = db_session.query(models.FeishuOnboarding).one()
        assert row.role == role
        row.last_sent_at = datetime.utcnow() - timedelta(minutes=2)
        db_session.commit()
        with patch.object(FeishuClient, "lookup", return_value="ou_invited"), patch.object(
                FeishuClient, "token", return_value="tenant"), patch.object(
                FeishuClient, "_post", return_value={"data": {"message_id": "om_resend"}}) as send:
            resend = client.post(f"/api/settings/feishu/onboarding/{created['id']}/resend", headers=admin_headers)
        assert resend.status_code == 200
        message = json.loads(send.call_args.args[1]["content"])["text"]
        new_token = re.search(r"#token=([A-Za-z0-9_-]+)&activation=account", message).group(1)
        assert new_token != token and "日历" not in message
        query, cookies = start(new_token, calendar=False)
        result = complete(query, cookies, tokens=identity_tokens)
        assert result.headers["location"] == "/feishu-activate.html?complete=1"
        session = browser_request("POST", "/api/auth/feishu/session", cookies=dict(result.cookies))
        assert session.json()["user"]["role"] == role
        assert not session.json()["calendar_authorized"]
        assert db_session.query(models.UserInvitation).one().department == department.name
        assert not db_session.query(models.FeishuUserGrant).count()
        assert not db_session.query(models.InterviewerAccount).count()
        directory = client.get("/api/settings/feishu/onboarding", headers=admin_headers).json()["interviewers"]
        assert len(directory) == 1 and directory[0]["role"] == role and directory[0]["status"] == "activated"
        login = browser_request("GET", "/api/auth/feishu/login")
        query = parse_qs(urlsplit(login.headers["location"]).query)
        assert "prompt" not in query
        assert "scope" not in query
        assert "complete=1" in complete(query, dict(login.cookies), tokens=identity_tokens).headers["location"]


def test_recruiter_calendar_consent_preserves_role(client, db_session, admin_headers, make_auth_headers):
    make_auth_headers("person@corp.test", "Recruiter", "Invited Person")
    with patch.dict(os.environ, ENV):
        _, token = invite(client, admin_headers, role="Recruiter")
        result = complete(*start(token))
        assert "complete=1" in result.headers["location"]
        session = browser_request("POST", "/api/auth/feishu/session", cookies=dict(result.cookies))
        assert session.json()["calendar_authorized"]
        assert session.json()["user"]["role"] == "Recruiter"
        assert db_session.query(models.InterviewerAccount).count() == 1


def test_feishu_token_cipher_derives_stable_key_from_app_credentials():
    with patch.dict(os.environ, ENV):
        with patch.dict(os.environ, {"FEISHU_TOKEN_ENCRYPTION_KEY": ""}):
            first = onboarding.cipher()
            token = first.encrypt(b"calendar-token")
            assert onboarding.cipher().decrypt(token) == b"calendar-token"
            with patch.dict(os.environ, {"FEISHU_APP_SECRET": "rotated-secret"}):
                with pytest.raises(InvalidToken):
                    onboarding.cipher().decrypt(token)


def test_feishu_cancelled_collaborator_invite_invalidates_inflight_activation(client, db_session, admin_headers):
    with patch.dict(os.environ, ENV):
        created, token = invite(client, admin_headers, role="Recruiter")
        query, cookies = start(token, calendar=False)
        result = client.delete(f"/api/settings/feishu/onboarding/{created['id']}", headers=admin_headers)
        assert result.status_code == 200
        assert browser_request("POST", "/api/auth/feishu/activate", json={"token": token}).status_code == 400
        assert "error=" in complete(query, cookies, tokens={"access_token": "test"}).headers["location"]
        assert not db_session.query(models.User).filter_by(email="person@corp.test").count()


def test_feishu_migration_preserves_historical_invitation_role(monkeypatch):
    import database
    from sqlalchemy import create_engine, text

    legacy_engine = create_engine("sqlite://")
    monkeypatch.setattr(database, "engine", legacy_engine)
    try:
        with legacy_engine.begin() as conn:
            conn.execute(text("CREATE TABLE feishu_onboarding (id INTEGER PRIMARY KEY)"))
            conn.execute(text("INSERT INTO feishu_onboarding (id) VALUES (1)"))
        database.auto_migrate_columns()
        database.auto_migrate_columns()
        with legacy_engine.connect() as conn:
            assert conn.execute(text("SELECT role FROM feishu_onboarding WHERE id = 1")).scalar_one() == "Interviewer"
    finally:
        legacy_engine.dispose()


def test_models_keep_application_relationships_without_database_foreign_keys():
    from sqlalchemy import ForeignKeyConstraint
    from sqlalchemy.orm import configure_mappers

    configure_mappers()
    constraints = [
        (table.name, constraint.name)
        for table in models.Base.metadata.tables.values()
        for constraint in table.constraints
        if isinstance(constraint, ForeignKeyConstraint)
    ]
    assert constraints == []


def test_feishu_forwarded_link_wrong_recipient_cannot_activate(client, db_session, admin_headers):
    with patch.dict(os.environ, ENV):
        _, token = invite(client, admin_headers)
        query, cookies = start(token)
        result = complete(query, cookies, info={"open_id": "ou_other"})
        assert "error=" in result.headers["location"]
        assert not db_session.query(models.User).filter_by(email="person@corp.test").count()
        assert not db_session.query(models.FeishuUserGrant).count()
        assert not db_session.query(models.InterviewerAccount).count()
        db_session.expire_all()
        assert db_session.query(models.FeishuOnboarding).one().status == "pending"
        query, cookies = start(token)
        assert "complete=1" in complete(query, cookies).headers["location"]


def test_feishu_cancelled_missing_scope_expired_and_wrong_browser_do_not_activate(client, db_session, admin_headers):
    with patch.dict(os.environ, ENV):
        _, token = invite(client, admin_headers)
        query, cookies = start(token)
        cancelled = browser_request("GET", onboarding.CALLBACK_PATH, params={"state": query["state"][0], "error": "access_denied"}, cookies=cookies)
        assert "error=" in cancelled.headers["location"]
        query, cookies = start(token)
        assert "error=" in complete(query, {}).headers["location"]
        db_session.expire_all()
        flow = db_session.query(models.FeishuOAuthFlow).filter_by(state_hash=onboarding.digest(query["state"][0])).one()
        assert flow.consumed_at is None
        incomplete = dict(TOKENS, scope="offline_access")
        assert "error=" in complete(query, cookies, tokens=incomplete).headers["location"]
        assert not db_session.query(models.User).filter_by(email="person@corp.test").count()
        row = db_session.query(models.FeishuOnboarding).one()
        row.expires_at = datetime.utcnow() - timedelta(seconds=1)
        db_session.commit()
        assert browser_request("POST", "/api/auth/feishu/activate", json={"token": token}).status_code == 400


def test_feishu_resend_invalidates_old_link_and_inflight_authorization(client, db_session, admin_headers):
    with patch.dict(os.environ, ENV):
        _, token = invite(client, admin_headers)
        query, cookies = start(token)
        assert client.post("/api/settings/feishu/onboarding", headers=admin_headers, json={"email": "person@corp.test"}).status_code == 429
        row = db_session.query(models.FeishuOnboarding).one()
        row.last_sent_at = datetime.utcnow() - timedelta(minutes=2)
        db_session.commit()
        _, new_token = invite(client, admin_headers)
        assert new_token != token
        assert browser_request("POST", "/api/auth/feishu/activate", json={"token": token}).status_code == 400
        assert "error=" in complete(query, cookies).headers["location"]
        query, cookies = start(new_token)
        assert "complete=1" in complete(query, cookies).headers["location"]


def test_feishu_existing_account_and_explicit_historical_person_preserved(client, db_session, admin_headers, make_auth_headers):
    headers = make_auth_headers("person@corp.test", "Interviewer", "Existing Person")
    user = db_session.query(models.User).filter_by(email="person@corp.test").one()
    person = models.Interviewer(name="Historical Person", role_type="Interviewer")
    db_session.add(person)
    db_session.commit()
    db_session.add(models.InterviewerAccount(interviewer_id=person.id, user_id=user.id))
    db_session.commit()
    with patch.dict(os.environ, ENV):
        _, token = invite(client, admin_headers, interviewer_id=person.id)
        query, cookies = start(token)
        assert "complete=1" in complete(query, cookies).headers["location"]
        db_session.expire_all()
        assert db_session.query(models.User).filter_by(email="person@corp.test").one().id == user.id
        assert db_session.query(models.InterviewerAccount).one().interviewer_id == person.id
        assert db_session.query(models.Interviewer).count() == 1
        assert client.get("/api/auth/me", headers=headers).status_code == 200
        conflict = client.post("/api/settings/feishu/onboarding", headers=admin_headers,
                               json={"email": "other@corp.test", "interviewer_id": person.id})
        assert conflict.status_code == 409


def test_feishu_lookup_and_message_failures_do_not_fake_activation(client, db_session, admin_headers):
    with patch.dict(os.environ, ENV), patch.object(FeishuClient, "lookup", side_effect=FeishuError("Not visible")):
        result = client.post("/api/settings/feishu/onboarding", headers=admin_headers, json={"email": "person@corp.test"})
        assert result.status_code == 503 and not db_session.query(models.FeishuOnboarding).count()
    with patch.dict(os.environ, ENV), patch.object(FeishuClient, "lookup", return_value="ou_invited"), patch.object(
            FeishuClient, "token", return_value="tenant"), patch.object(
            FeishuClient, "_post", side_effect=FeishuError("结果待核对", uncertain=True)):
        result = client.post("/api/settings/feishu/onboarding", headers=admin_headers, json={"email": "person@corp.test"})
        assert result.status_code == 200 and result.json()["delivery_status"] == "unknown"
        assert not db_session.query(models.User).filter_by(email="person@corp.test").count()


@pytest.mark.parametrize(
    ("status", "code", "delivery_status"),
    [(400, 230013, "failed"), (503, 999999, "unknown")],
)
def test_feishu_invite_delivery_classifies_rejection_and_uncertain_failure(
        client, db_session, admin_headers, status, code, delivery_status):
    with patch.dict(os.environ, ENV), patch.object(
            FeishuClient, "lookup", return_value="ou_invited"), patch.object(
            FeishuClient, "token", return_value="tenant"), patch.object(
            onboarding.httpx, "post", return_value=response({"code": code}, status)):
        result = client.post("/api/settings/feishu/onboarding", headers=admin_headers,
                             json={"email": "person@corp.test", "role": "HiringManager"})
    assert result.status_code == 200
    assert result.json()["delivery_status"] == delivery_status
    row = db_session.query(models.FeishuOnboarding).one()
    if code == 230013:
        assert "可用范围" in row.error and "发布版本" in row.error
    else:
        assert row.error and "可用范围" not in row.error


def test_feishu_login_only_previously_activated_account(client, db_session, admin_headers):
    with patch.dict(os.environ, ENV):
        result = browser_request("GET", "/api/auth/feishu/login")
        query = parse_qs(urlsplit(result.headers["location"]).query)
        assert "error=" in complete(query, dict(result.cookies)).headers["location"]
        _, token = invite(client, admin_headers)
        query, cookies = start(token)
        assert "complete=1" in complete(query, cookies).headers["location"]
        result = browser_request("GET", "/api/auth/feishu/login")
        query = parse_qs(urlsplit(result.headers["location"]).query)
        assert "complete=1" in complete(query, dict(result.cookies)).headers["location"]


def test_feishu_oauth_transport_uses_documented_pkce_exchange_and_sanitizes_errors(client, db_session, admin_headers):
    with patch.dict(os.environ, ENV):
        _, token = invite(client, admin_headers)
        query, cookies = start(token)
        observed = []
        def exchange(url, **kwargs):
            import base64
            import hashlib
            assert url == "https://open.feishu.cn/open-apis/authen/v2/oauth/token"
            body = kwargs["json"]
            assert body["grant_type"] == "authorization_code"
            assert body["client_id"] == ENV["FEISHU_APP_ID"]
            assert body["client_secret"] == ENV["FEISHU_APP_SECRET"]
            assert len(body["code_verifier"]) == 64
            digest = hashlib.sha256(body["code_verifier"].encode("ascii")).digest()
            assert base64.urlsafe_b64encode(digest).decode().rstrip("=") == query["code_challenge"][0]
            assert body["redirect_uri"] == query["redirect_uri"][0]
            observed.append(True)
            return response(TOKENS)
        with patch.object(onboarding.httpx, "post", side_effect=exchange), patch.object(
                onboarding.httpx, "get", return_value=response({"code": 0, "data": {"open_id": "ou_invited"}})), patch.object(
                FeishuClient, "lookup", return_value="ou_invited"):
            result = browser_request("GET", onboarding.CALLBACK_PATH,
                                     params={"state": query["state"][0], "code": "code"}, cookies=cookies)
        assert "complete=1" in result.headers["location"] and observed
        with patch.object(onboarding.httpx, "post", return_value=response({"code": 20071, "error": "server-secret private"}, 400)):
            try:
                onboarding.oauth_request({})
                raise AssertionError("Expected failure")
            except FeishuError as error:
                assert "server-secret" not in str(error) and "private" not in str(error)
                assert "20071" in str(error) and "回调地址" in str(error)


def test_feishu_calendar_refresh_single_use_rotation_and_uncertain_fail_closed(client, db_session, admin_headers):
    with patch.dict(os.environ, ENV):
        _, token = invite(client, admin_headers)
        query, cookies = start(token)
        assert "complete=1" in complete(query, cookies).headers["location"]
        account = db_session.query(models.FeishuAccount).one()
        grant = db_session.query(models.FeishuUserGrant).one()
        grant.expires_at = datetime.utcnow() - timedelta(seconds=1)
        db_session.commit()
        def refresh(body):
            assert body["grant_type"] == "refresh_token" and body["refresh_token"] == TOKENS["refresh_token"]
            from database import SessionLocal
            with SessionLocal() as second:
                try:
                    onboarding.calendar_token(second, second.query(models.FeishuAccount).one())
                    raise AssertionError("Concurrent refresh should fail closed")
                except FeishuError:
                    pass
            return dict(TOKENS, access_token="rotated-access", refresh_token="rotated-refresh")
        with patch.object(onboarding, "oauth_request", side_effect=refresh) as exchange:
            assert onboarding.calendar_token(db_session, account) == "rotated-access"
            assert onboarding.calendar_token(db_session, account) == "rotated-access"
            assert exchange.call_count == 1
        grant.expires_at = datetime.utcnow() - timedelta(seconds=1)
        db_session.commit()
        with patch.object(onboarding, "oauth_request", side_effect=FeishuError("timeout")) as exchange:
            for _ in range(2):
                try:
                    onboarding.calendar_token(db_session, account)
                    raise AssertionError("Unknown refresh must fail closed")
                except FeishuError:
                    pass
            assert exchange.call_count == 1


def test_feishu_changed_app_or_identity_during_authorization_cannot_activate(client, db_session, admin_headers):
    with patch.dict(os.environ, ENV):
        _, token = invite(client, admin_headers)
        query, cookies = start(token)
        with patch.dict(os.environ, {"FEISHU_APP_ID": "cli_other"}), patch.object(onboarding, "oauth_request") as exchange:
            assert "error=" in complete(query, cookies).headers["location"]
            exchange.assert_not_called()
        query, cookies = start(token)
        with patch.object(onboarding, "oauth_request", return_value=TOKENS), patch.object(
                onboarding, "user_info", return_value={"open_id": "ou_invited"}), patch.object(
                FeishuClient, "lookup", return_value="ou_new_owner"):
            result = browser_request("GET", onboarding.CALLBACK_PATH,
                                     params={"state": query["state"][0], "code": "code"}, cookies=cookies)
        assert "error=" in result.headers["location"]
        assert not db_session.query(models.User).filter_by(email="person@corp.test").count()


def test_feishu_legacy_binding_without_personal_calendar_consent_fails_closed(client, db_session, admin_headers):
    from datetime import timezone
    from feishu_integration import FeishuCalendarProvider
    with patch.dict(os.environ, ENV):
        _, token = invite(client, admin_headers)
        query, cookies = start(token)
        assert "complete=1" in complete(query, cookies).headers["location"]
        db_session.query(models.FeishuUserGrant).delete()
        db_session.commit()
        identity = db_session.query(models.CalendarIdentity).one()
        with patch.object(onboarding.httpx, "post") as transport:
            try:
                FeishuCalendarProvider().busy_intervals(
                    identity, datetime(2026, 12, 8, tzinfo=timezone.utc),
                    datetime(2026, 12, 9, tzinfo=timezone.utc),
                )
                raise AssertionError("A manual binding is not personal calendar consent")
            except FeishuError as error:
                assert "授权" in str(error)
            transport.assert_not_called()
        directory = client.get("/api/settings/feishu/onboarding", headers=admin_headers).json()
        assert not directory["interviewers"][0]["calendar_authorized"]


def test_feishu_malformed_upstream_and_expired_handoff_never_expose_tokens(client, db_session, admin_headers):
    with patch.dict(os.environ, ENV):
        for malformed in ([], None, {"code": 0, "data": None}):
            with patch.object(onboarding.httpx, "get", return_value=response(malformed)):
                try:
                    onboarding.user_info("test")
                    raise AssertionError("Malformed user info must be rejected")
                except FeishuError:
                    pass
        assert browser_request("POST", "/api/auth/feishu/activate", json={"token": None}).status_code == 422
        _, token = invite(client, admin_headers)
        query, cookies = start(token)
        result = complete(query, cookies)
        assert "complete=1" in result.headers["location"]
        db_session.expire_all()
        flow = db_session.query(models.FeishuOAuthFlow).one()
        flow.ticket_expires_at = datetime.utcnow() - timedelta(seconds=1)
        db_session.commit()
        result = browser_request("POST", "/api/auth/feishu/session", cookies=dict(result.cookies))
        assert result.status_code == 401 and "private" not in result.text


def test_feishu_self_service_pages_replace_manual_binding_and_ship_assets():
    from pathlib import Path
    root = Path(__file__).parent
    settings = (root / "settings.html").read_text(encoding="utf-8")
    assert ">协作账号</button>" in settings
    assert ">面试官绑定</button>" not in settings and ">飞书账号</button>" not in settings
    assert re.search(r'src="assets/js/feishu-onboarding\.js\?v=\d+"', settings)
    assert 'src="assets/js/interviewer-accounts.js' not in settings
    assert 'src="assets/js/feishu-accounts.js' not in settings
    assert "tb-invitations-collaborator" not in settings
    assert 'id="onboardingRole"' in settings
    page = (root / "feishu-activate.html").read_text(encoding="utf-8")
    script = (root / "assets/js/feishu-activate.js").read_text(encoding="utf-8")
    assert "激活并授权日历" in page and "no-referrer" in page
    assert "/api/auth/feishu/session" in script and "location.hash" in script
    assert "FEISHU_APP_SECRET" not in script and "refresh_token" not in script
    assert "/api/auth/feishu/login" in (root / "login.html").read_text(encoding="utf-8")


def test_feishu_member_removal_revokes_grant_and_pending_login_ticket(client, db_session, admin_headers):
    with patch.dict(os.environ, ENV):
        _, token = invite(client, admin_headers)
        query, cookies = start(token)
        result = complete(query, cookies)
        assert "complete=1" in result.headers["location"]
        membership = db_session.query(models.UserInvitation).filter_by(email="person@corp.test").one()
        removed = client.delete(f"/api/auth/invite/{membership.id}", headers=admin_headers)
        assert removed.status_code == 200, removed.text
        assert not db_session.query(models.FeishuUserGrant).count()
        assert not db_session.query(models.FeishuAccount).count()
        assert not db_session.query(models.InterviewerAccount).count()
        assert not db_session.query(models.CalendarIdentity).count()
        assert db_session.query(models.Interviewer).count() == 1
        assert browser_request("POST", "/api/auth/feishu/session", cookies=dict(result.cookies)).status_code == 401
        assert browser_request("POST", "/api/auth/feishu/activate", json={"token": token}).status_code == 400


def test_feishu_removing_person_invalidates_unaccepted_invitation(client, db_session, admin_headers):
    person = models.Interviewer(name="Old Person", role_type="Interviewer")
    db_session.add(person)
    db_session.commit()
    with patch.dict(os.environ, ENV):
        _, token = invite(client, admin_headers, interviewer_id=person.id)
        query, cookies = start(token)
        removed = client.delete(f"/api/settings/interviewers/{person.id}", headers=admin_headers)
        assert removed.status_code == 200, removed.text
        assert "error=" in complete(query, cookies).headers["location"]
        assert not db_session.query(models.User).filter_by(email="person@corp.test").count()
        db_session.expire_all()
        assert db_session.query(models.FeishuOnboarding).one().status == "revoked"


def test_feishu_cross_origin_activation_and_session_are_rejected(client, db_session, admin_headers):
    with patch.dict(os.environ, ENV):
        _, token = invite(client, admin_headers)
        cross_origin = {"Origin": "https://other.example.com"}
        result = browser_request("POST", "/api/auth/feishu/activate", headers=cross_origin, json={"token": token})
        assert result.status_code == 403 and not db_session.query(models.FeishuOAuthFlow).count()
        query, cookies = start(token)
        callback = complete(query, cookies)
        assert "complete=1" in callback.headers["location"]
        result = browser_request("POST", "/api/auth/feishu/session", headers=cross_origin, cookies=dict(callback.cookies))
        assert result.status_code == 403 and "access_token" not in result.text
        result = browser_request("POST", "/api/auth/feishu/session", headers={"Origin": ENV["AURA_PUBLIC_URL"]},
                                 cookies=dict(callback.cookies))
        assert result.status_code == 200
