import datetime
from pathlib import Path

import models


def test_pending_screening_page_and_interviewer_badge_are_wired():
    root = Path(__file__).parent
    page = (root / "my-screening.html").read_text(encoding="utf-8")
    sidebar = (root / "assets/js/app.js").read_text(encoding="utf-8")
    dev_server = (root / "dev_server.py").read_text(encoding="utf-8")

    assert "api/interviewer/pending-screening" in page
    assert "api/candidates/${candidateId}/resume" in page
    assert "my-screening" in sidebar
    assert "pending-screening/count" in sidebar
    assert "nav-item-dot" in sidebar
    assert '"my-screening.html"' in dev_server


def test_interviewer_pending_screening_is_account_scoped(client, db_session, make_auth_headers):
    db_session.add_all([
        models.Job(title="Engineering Role", department="Engineering"),
        models.Job(title="Design Role", department="Design"),
    ])
    db_session.add(models.UserInvitation(
        email="screening-interviewer@test.local",
        name="Screening Interviewer",
        department="Engineering",
        role="Interviewer",
        token="screening-interviewer-token",
        status="accepted",
    ))
    db_session.flush()
    in_scope = models.Candidate(
        name="In Scope",
        job="Engineering Role",
        stage="初筛",
        exp="3 years",
        phone="1234567890",
        email="candidate@example.test",
        created_at=datetime.datetime.utcnow(),
    )
    out_of_scope = models.Candidate(
        name="Other Department",
        job="Design Role",
        stage="初筛",
        exp="2 years",
    )
    already_processed = models.Candidate(
        name="Already Processed",
        job="Engineering Role",
        stage="复筛通过",
        exp="5 years",
    )
    db_session.add_all([in_scope, out_of_scope, already_processed])
    db_session.commit()

    headers = make_auth_headers(
        "screening-interviewer@test.local",
        role="Interviewer",
        name="Screening Interviewer",
    )
    response = client.get("/api/interviewer/pending-screening", headers=headers)
    assert response.json() == []
    in_scope.stage = "部门筛选"
    in_scope.screening_user_id = db_session.query(models.User).filter_by(email="screening-interviewer@test.local").one().id
    db_session.commit()
    response = client.get("/api/interviewer/pending-screening", headers=headers)
    assert response.status_code == 200, response.text
    assert [candidate["name"] for candidate in response.json()] == ["In Scope"]
    assert "phone" not in response.json()[0]
    assert "email" not in response.json()[0]

    count = client.get("/api/interviewer/pending-screening/count", headers=headers)
    assert count.status_code == 200
    assert count.json() == {"count": 1}

    allowed_but_missing_file = client.get(
        f"/api/candidates/{in_scope.id}/resume", headers=headers
    )
    assert allowed_but_missing_file.status_code == 404
    forbidden = client.get(
        f"/api/candidates/{out_of_scope.id}/resume", headers=headers
    )
    assert forbidden.status_code == 403
    processed_forbidden = client.get(
        f"/api/candidates/{already_processed.id}/resume", headers=headers
    )
    assert processed_forbidden.status_code == 403


def test_only_interviewers_can_read_pending_screening(client, make_auth_headers):
    recruiter_headers = make_auth_headers(
        "screening-recruiter@test.local",
        role="Recruiter",
        name="Screening Recruiter",
    )
    response = client.get(
        "/api/interviewer/pending-screening", headers=recruiter_headers
    )
    assert response.status_code == 403


def test_department_recommendation_uses_selected_account(client, db_session, admin_headers, make_auth_headers):
    default_headers = make_auth_headers("default@test.local", role="HiringManager", name="同名")
    chosen_headers = make_auth_headers("chosen@test.local", role="Interviewer", name="同名")
    default = db_session.query(models.User).filter_by(email="default@test.local").one()
    chosen = db_session.query(models.User).filter_by(email="chosen@test.local").one()
    job = client.post("/api/jobs", headers=admin_headers, json={
        "title": "QA", "department": "Test", "location": "Office", "hr_name": "HR",
        "description": "测试招聘系统", "screening_user_id": default.id,
    })
    assert job.status_code == 200, job.text
    options = client.get("/api/screening/accounts?job_title=QA", headers=admin_headers).json()
    assert options["default_id"] == default.id
    candidate = models.Candidate(name="测试", job="QA", stage="初筛", exp="本科")
    db_session.add(candidate)
    db_session.commit()
    url = f"/api/candidates/{candidate.id}/transition"
    assert client.post(url, headers=admin_headers, json={"action": "advance"}).status_code == 400
    assert client.post(url, headers=admin_headers, json={"action": "advance", "screening_user_id": chosen.id}).status_code == 200
    queue = "/api/interviewer/pending-screening"
    assert [c["id"] for c in client.get(queue, headers=chosen_headers).json()] == [candidate.id]
    assert client.get(queue, headers=default_headers).json() == []
