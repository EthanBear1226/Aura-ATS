def test_settings_departments(client, admin_headers):
    # Delete all existing to start fresh or just append and delete
    # GET
    response = client.get("/api/settings/departments", headers=admin_headers)
    assert response.status_code == 200
    initial_count = len(response.json())
    
    # POST
    payload = {"name": "Test Department"}
    response = client.post("/api/settings/departments", json=payload, headers=admin_headers)
    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Test Department"
    assert "id" in data
    item_id = data["id"]
    
    # DELETE
    response = client.delete(f"/api/settings/departments/{item_id}", headers=admin_headers)
    assert response.status_code == 200
    assert response.json() == {"ok": True}

def test_settings_interviewers(client, admin_headers):
    response = client.get("/api/settings/interviewers", headers=admin_headers)
    assert response.status_code == 200, response.text
    
    payload = {"name": "Test Interviewer", "role_type": "Manager"}
    response = client.post("/api/settings/interviewers", json=payload, headers=admin_headers)
    assert response.status_code == 200, response.text
    item_id = response.json()["id"]
    
    response = client.delete(f"/api/settings/interviewers/{item_id}", headers=admin_headers)
    assert response.status_code == 200, response.text

def test_admin_can_create_collaborator_account_without_invitation(
    client, db_session, admin_headers,
):
    import models
    from main import verify_password

    department = models.Department(name="Direct Account Department")
    db_session.add(department)
    db_session.commit()

    response = client.post(
        "/api/auth/collaborators",
        headers=admin_headers,
        json={
            "name": "Direct Collaborator",
            "email": "DIRECT@example.com",
            "role": "Recruiter",
            "department": department.name,
            "password": "secure-pass-123",
        },
    )
    assert response.status_code == 200, response.text
    account = response.json()
    assert account["email"] == "direct@example.com"
    assert account["role"] == "Recruiter"

    user = db_session.query(models.User).filter_by(email="direct@example.com").one()
    assert verify_password("secure-pass-123", user.hashed_password)
    membership = db_session.query(models.UserInvitation).filter_by(
        email="direct@example.com"
    ).one()
    assert membership.status == "accepted"
    assert membership.department == department.name
    interviewer = db_session.query(models.Interviewer).filter_by(
        name="Direct Collaborator"
    ).one()
    assert interviewer.department_id == department.id
    login = client.post(
        "/api/auth/login",
        json={"email": "direct@example.com", "password": "secure-pass-123"},
    )
    assert login.status_code == 200, login.text
    assert login.json()["user"]["role"] == "Recruiter"

    duplicate = client.post(
        "/api/auth/collaborators",
        headers=admin_headers,
        json={
            "name": "Duplicate",
            "email": "direct@example.com",
            "role": "Interviewer",
            "password": "secure-pass-123",
        },
    )
    assert duplicate.status_code == 400

def test_only_admin_can_create_collaborator_account(client, make_auth_headers):
    headers = make_auth_headers("recruiter-create@test.local", role="Recruiter")
    response = client.post(
        "/api/auth/collaborators",
        headers=headers,
        json={
            "name": "Unauthorized",
            "email": "unauthorized@test.local",
            "role": "Interviewer",
            "password": "secure-pass-123",
        },
    )
    assert response.status_code == 403

def test_collaborator_account_rejects_admin_role_and_short_password(
    client, admin_headers,
):
    payload = {
        "name": "Invalid Collaborator",
        "email": "invalid-collaborator@test.local",
        "role": "Admin",
        "password": "secure-pass-123",
    }
    response = client.post(
        "/api/auth/collaborators", headers=admin_headers, json=payload,
    )
    assert response.status_code == 400

    payload["role"] = "Interviewer"
    payload["password"] = "short"
    response = client.post(
        "/api/auth/collaborators", headers=admin_headers, json=payload,
    )
    assert response.status_code == 422

def test_settings_navigation_and_collaborator_invitation_are_present():
    from pathlib import Path

    html = (Path(__file__).parent / "settings.html").read_text(encoding="utf-8")
    nav = html.split('<div class="settings-nav">', 1)[1].split(
        '<div class="settings-content">', 1
    )[0]
    assert "🏢" not in nav
    assert "👥" not in nav
    assert "📍" not in nav
    assert "🔄" not in nav
    assert "协作账号" in nav
    assert "发送飞书激活通知" in html

def test_settings_locations(client, admin_headers):
    response = client.get("/api/settings/locations", headers=admin_headers)
    assert response.status_code == 200
    
    payload = {"name": "Test Location", "type": "线上"}
    response = client.post("/api/settings/locations", json=payload, headers=admin_headers)
    assert response.status_code == 200
    item_id = response.json()["id"]
    
    response = client.delete(f"/api/settings/locations/{item_id}", headers=admin_headers)
    assert response.status_code == 200

def test_dynamic_option_apis_are_not_cacheable(client, admin_headers):
    for path in ("/api/settings/locations", "/api/jobs"):
        response = client.get(path, headers=admin_headers)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "private, no-store, no-cache, must-revalidate"
        assert response.headers["pragma"] == "no-cache"
        assert response.headers["vary"] == "Authorization"

def test_settings_interview_processes(client, admin_headers):
    response = client.get("/api/settings/interview-processes", headers=admin_headers)
    assert response.status_code == 200
    
    payload = {"name": "Test Process", "stages": "测试"}
    response = client.post("/api/settings/interview-processes", json=payload, headers=admin_headers)
    assert response.status_code == 200
    item_id = response.json()["id"]
    
    response = client.delete(f"/api/settings/interview-processes/{item_id}", headers=admin_headers)
    assert response.status_code == 200

def test_settings_categories(client, admin_headers):
    response = client.get("/api/settings/categories", headers=admin_headers)
    assert response.status_code == 200
    
    payload = {"name": "Test Category"}
    response = client.post("/api/settings/categories", json=payload, headers=admin_headers)
    assert response.status_code == 200
    item_id = response.json()["id"]
    
    response = client.delete(f"/api/settings/categories/{item_id}", headers=admin_headers)
    assert response.status_code == 200

def test_admin_email_delivery(client, db_session, admin_headers):
    import os
    from unittest.mock import patch
    from models import UserInvitation

    payload = dict(name="Test", role="Admin", email="admin-invite@example.test")
    def send():
        return client.post("/api/auth/invite", headers=admin_headers, json=payload)

    with patch.dict(os.environ, {"SMTP_PASSWORD": ""}):
        assert send().status_code == 503
        assert not db_session.query(UserInvitation).filter_by(email=payload["email"]).first()
    env = dict(SMTP_SERVER="smtp.example.test", SMTP_PORT="465", SMTP_USER="sender@example.test",
               SMTP_PASSWORD="test", AURA_PUBLIC_URL="https://sep.example.test")
    with patch.dict(os.environ, env), patch("smtplib.SMTP_SSL") as smtp:
        assert send().status_code == 200
        row = db_session.query(UserInvitation).filter_by(email=payload["email"]).one()
        token = row.token
        from email import message_from_string
        message = message_from_string(smtp.return_value.sendmail.call_args.args[2])
        assert ("https://sep.example.test/register.html?invite_token=" + token
                in message.get_payload(decode=True).decode())
        smtp.return_value.login.side_effect = OSError("connection failed")
        assert send().status_code == 502
        db_session.expire_all()
        assert row.token == token
