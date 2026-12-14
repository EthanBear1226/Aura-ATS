from datetime import datetime

import models


def post_job(client, headers, title, **fields):
    response = client.post("/api/jobs", headers=headers, json={
        "title": title, "department": "Engineering", "location": "Beijing",
        "hr_name": "Same display name", "description": "Build frontend features.", **fields,
    })
    assert response.status_code == 200, response.text
    return response.json()


def test_recruiter_job_sharing_is_scoped_by_account_and_job_id(client, db_session, admin_headers, make_auth_headers):
    owner = make_auth_headers("owner@test.local", "Recruiter", "Same display name")
    colleague = make_auth_headers("colleague@test.local", "Recruiter", "Same display name")
    colleague_user = db_session.query(models.User).filter_by(email="colleague@test.local").one()
    admin_user = db_session.query(models.User).filter_by(email="admin@test.local").one()
    private = post_job(client, admin_headers, "Frontend Engineer")
    own = post_job(client, owner, "Frontend Engineer", created_by_user_id=admin_user.id)
    private_path = f"/api/jobs/{private['id']}"
    own_path = f"/api/jobs/{own['id']}"
    private_candidate = models.Candidate(
        name="Private candidate", job=private["title"], job_id=private["id"], exp="Bachelor",
    )
    own_candidate = models.Candidate(
        name="Own candidate", job=own["title"], job_id=own["id"], exp="Bachelor",
    )
    legacy_candidate = models.Candidate(name="Unlinked candidate", job=own["title"], exp="Bachelor")
    db_session.add_all([private_candidate, own_candidate, legacy_candidate])
    db_session.commit()
    private_candidate_path = f"/api/candidates/{private_candidate.id}"
    own_candidate_path = f"/api/candidates/{own_candidate.id}"

    own_jobs = client.get("/api/jobs", headers=owner).json()
    assert [job["id"] for job in own_jobs] == [own["id"]]
    assert own_jobs[0]["funnel"]["screened"] == 1
    assert client.get("/api/jobs", headers=colleague).json() == []
    assert len(client.get("/api/jobs", headers=admin_headers).json()) == 2
    assert client.get(private_path, headers=owner).status_code == 404
    assert client.patch(private_path, headers=owner, json={"shared_recruiter_ids": [colleague_user.id]}).status_code == 404
    assert client.get(private_candidate_path, headers=owner).status_code == 403
    assert client.post(private_candidate_path + "/notes", headers=owner, json={"content": "Hidden"}).status_code == 403
    candidates = client.get("/api/candidates", headers=owner).json()
    assert [candidate["id"] for candidate in candidates] == [own_candidate.id]
    upload = client.post("/api/parse-resume", headers=owner,
                         data={"job_id": private["id"]}, files={"file": ("resume.pdf", b"%PDF-", "application/pdf")})
    assert upload.status_code == 404
    assert client.patch(own_path, headers=owner, json={"shared_recruiter_ids": [admin_user.id]}).status_code == 400

    options = client.get("/api/jobs/recruiter-options", headers=owner).json()
    assert [account["id"] for account in options] == [colleague_user.id]
    assert client.patch(own_path, headers=owner, json={"shared_recruiter_ids": [colleague_user.id]}).status_code == 200
    assert client.get(own_path, headers=colleague).json()["can_edit"] is False
    assert client.get(own_candidate_path, headers=colleague).status_code == 200
    assert client.patch(own_path, headers=colleague, json={"shared_recruiter_ids": []}).status_code == 403
    assert client.patch(own_path, headers=owner, json={"shared_recruiter_ids": []}).status_code == 200
    assert client.get(own_path, headers=colleague).status_code == 404
    assert client.get(own_candidate_path, headers=colleague).status_code == 403

    assert client.patch(private_path, headers=admin_headers, json={"shared_recruiter_ids": [colleague_user.id]}).status_code == 200
    assert client.get(private_path, headers=colleague).status_code == 200
    assert client.get(private_candidate_path, headers=colleague).status_code == 200
    assert client.get(f"/api/public/jobs/{private['id']}").status_code == 200


def test_job_visibility_migration_keeps_legacy_ownership_unassigned(monkeypatch):
    import database
    from sqlalchemy import create_engine, text

    legacy_engine = create_engine("sqlite://")
    monkeypatch.setattr(database, "engine", legacy_engine)
    try:
        with legacy_engine.begin() as conn:
            conn.execute(text("CREATE TABLE jobs (id INTEGER PRIMARY KEY, title VARCHAR(100))"))
            conn.execute(text("CREATE TABLE candidates (id INTEGER PRIMARY KEY, job VARCHAR(100))"))
            conn.execute(text("INSERT INTO jobs VALUES (1, 'Unique'), (2, 'Duplicate'), (3, 'Duplicate')"))
            conn.execute(text("INSERT INTO candidates VALUES (1, 'Unique'), (2, 'Duplicate'), (3, 'Missing')"))
        database.auto_migrate_columns()
        database.auto_migrate_columns()
        with legacy_engine.connect() as conn:
            assert conn.execute(text("SELECT created_by_user_id FROM jobs ORDER BY id")).scalars().all() == [None] * 3
            assert conn.execute(text("SELECT job_id FROM candidates ORDER BY id")).scalars().all() == [1, None, None]
    finally:
        legacy_engine.dispose()
