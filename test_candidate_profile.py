from unittest.mock import patch

import models
from pathlib import Path
from resume_profile import extract_resume_profile
from university_profile import resume_education_profile
from test_security_boundaries import _make_candidate, _valid_pdf_bytes


def test_education_fields_are_not_guessed_from_job_or_other_resume_sections():
    profile = resume_education_profile(
        "姓名：测试候选人\n求职意向：前端工程师\n实习经历\n"
        "金融科技产品实习生 2022.9 - 2023.6"
    )
    assert profile == {
        "school": "", "major": "", "degree": "", "graduation_year": "", "school_tags": [],
    }


def test_four_pdf_profiles_in_candidate_list(client, admin_headers):
    expected = {
        "张佳妮": ("浙江大学", "信息管理与信息系统", "本科", "2026", True),
        "王浩然": ("哈尔滨工业大学", "计算机科学与技术", "硕士", "2026", True),
        "刘晨": ("北京邮电大学", "软件工程", "本科", "2026", False),
        "李思齐": ("中国人民大学", "人力资源管理", "硕士", "2026", True),
    }
    for path in (Path(__file__).parent / "虚拟简历").glob("*.pdf"):
        with patch.dict("os.environ", RESUME_PARSING_ENABLED="false"):
            response = client.post("/api/parse-resume", headers=admin_headers,
                                   files={"file": ("resume.pdf", path.read_bytes(), "application/pdf")})
        assert response.status_code == 200, response.text
        assert response.json()["name"] == path.name.split("-")[0]
    rows = client.get("/api/candidates", headers=admin_headers).json()
    assert {r["name"] for r in rows} == set(expected)
    for row in rows:
        school, major, degree, graduation_year, is985 = expected[row["name"]]
        assert row["school"] == school
        assert row["major"] == major
        assert row["degree"] == degree
        assert row["graduation_year"] == graduation_year
        assert ("985工程" in row["school_tags"]) == is985
        assert "211" in row["school_tags"]


def test_graduation_year_comes_from_current_education_record():
    profile = resume_education_profile(
        "教育经历 EDUCATION\n第一大学 First University | 工学院 2020.9 - 2024.6\n"
        "软件工程 学士\n第二大学 Second University | 计算机学院 2024.9 - 2026.6\n"
        "人工智能 硕士研究生（在读）\n实习经历 INTERNSHIP\n产品实习 2023.1 - 2023.6"
    )
    assert profile["major"] == "人工智能"
    assert profile["graduation_year"] == "2026"


def test_candidate_list_tolerates_legacy_null_profile_fields(client, db_session, admin_headers):
    candidate = models.Candidate(name=None, job=None, stage=None, exp=None, skills=None)
    db_session.add(candidate)
    db_session.commit()
    response = client.get("/api/candidates", headers=admin_headers)
    assert response.status_code == 200, response.text
    row = next(item for item in response.json() if item["id"] == candidate.id)
    assert row["name"] == "姓名待补充"
    assert row["job"] == "未指定职位"
    assert row["stage"] == "初筛"
    assert row["exp"] == "未知"
    assert row["skills"] == []


def test_spaced_bilingual_name_before_education_section():
    contact = "liuchen@example.test | 求职意向：前端开发工程师"
    assert extract_resume_profile("刘 晨 Chen Liu\n" + contact + "\n教育经历 EDUCATION")["name"] == "刘晨"
    assert extract_resume_profile(contact + "\n教育经历 EDUCATION")["name"] == ""


def test_direct_upload_extracts_basic_fields_without_ai(client, admin_headers):
    from tempfile import TemporaryDirectory

    import main
    pdf = _valid_pdf_bytes("Name: Zhang San\nPhone: 13800001234\nEmail: zhangsan@example.com")
    with patch.dict("os.environ", RESUME_PARSING_ENABLED="false"), patch.object(
        main.genai, "GenerativeModel", side_effect=AssertionError("unexpected Gemini request")
    ):
        result = client.post("/api/parse-resume", headers=admin_headers,
                             files={"file": ("original.pdf", pdf, "application/pdf")})
        assert result.status_code == 200, result.text
        item = result.json()
        assert item["name"] == "Zhang San" and item["stage"] == "初筛"
        assert item["phone"] == "13800001234"
        assert item["email"] == "zhangsan@example.com"
        assert "Zhang San" in item["raw_text"]
        assert item["applications"] and not item["ai_analysis"]
        url = f"/api/candidates/{item['id']}/resume"
        with TemporaryDirectory() as upload_dir, patch.object(main, "UPLOAD_DIR", upload_dir):
            assert client.get(url, headers=admin_headers).content == pdf
            replacement = _valid_pdf_bytes("replacement")
            result = client.post(f"/api/candidates/{item['id']}/reupload-resume", headers=admin_headers,
                                 files={"file": ("replacement.pdf", replacement, "application/pdf")})
            assert result.status_code == 200, result.text
            import os
            assert not os.listdir(upload_dir)
            assert client.get(url, headers=admin_headers).content == replacement


def test_existing_candidate_can_reextract_basic_fields_from_stored_resume(
    client, db_session, admin_headers
):
    import main

    candidate = _make_candidate(db_session, name="姓名待补充", phone=None, email=None, exp="未知",
                                pdf_path="/uploads/legacy.pdf", raw_text=None)
    db_session.add(models.ResumeDocument(
        path=candidate.pdf_path,
        content=_valid_pdf_bytes("Name: Zhang San\nPhone: 13800001234\nEmail: zhangsan@example.com"),
    ))
    db_session.commit()
    with patch.object(main.genai, "GenerativeModel", side_effect=AssertionError("AI must stay disabled")):
        response = client.post(
            f"/api/candidates/{candidate.id}/extract-basic-profile", headers=admin_headers
        )
    assert response.status_code == 200, response.text
    assert response.json()["name"] == "Zhang San"
    assert response.json()["phone"] == "13800001234"
    assert response.json()["email"] == "zhangsan@example.com"
    assert "Zhang San" in response.json()["raw_text"]


def test_direct_upload_ignores_exact_hash_when_old_resume_file_is_missing(
    client, db_session, admin_headers
):
    import hashlib
    import main

    pdf = _valid_pdf_bytes("Same exact resume")
    digest = hashlib.sha256(pdf).hexdigest()
    db_session.add(models.Candidate(
        name="Stale record", job="未指定职位", stage="初筛",
        pdf_path=f"/uploads/{digest}-missing.pdf",
    ))
    db_session.commit()
    with patch.dict("os.environ", RESUME_PARSING_ENABLED="false"):
        response = client.post(
            "/api/parse-resume", headers=admin_headers,
            files={"file": ("resume.pdf", pdf, "application/pdf")},
        )
    assert response.status_code == 200, response.text


def test_direct_upload_still_blocks_duplicate_with_resume_in_database(
    client, db_session, admin_headers
):
    import hashlib

    pdf = _valid_pdf_bytes("Same exact resume")
    digest = hashlib.sha256(pdf).hexdigest()
    path = f"/uploads/{digest}-stored.pdf"
    db_session.add(models.ResumeDocument(path=path, content=pdf))
    db_session.add(models.Candidate(
        name="Existing", job="未指定职位", stage="初筛", pdf_path=path,
    ))
    db_session.commit()
    with patch.dict("os.environ", RESUME_PARSING_ENABLED="false"):
        response = client.post(
            "/api/parse-resume", headers=admin_headers,
            files={"file": ("resume.pdf", pdf, "application/pdf")},
        )
    assert response.status_code == 400
    assert "相同简历" in response.json()["detail"]


def test_profile_extraction_is_explicit_and_does_not_guess():
    profile = extract_resume_profile(
        "姓名：张雪 | 学历：本科\n电话 139-0000-1234 邮箱 actual@test.local\n博士项目，硕士优先"
    )
    assert profile == {
        "name": "张雪", "exp": "本科", "phone": "13900001234", "email": "actual@test.local",
    }
    missing = extract_resume_profile("博士项目 硕士优先\nLegacy number: 310104199508122345")
    assert missing == {"name": "", "exp": "", "phone": "", "email": ""}
    header = extract_resume_profile("张雪 Zhang Xue\nheader@test.local\n教育背景\n计算机 硕⼠研究⽣ (在读)\n工作经历\n博士项目")
    assert header["name"] == "张雪"
    assert header["exp"] == "硕士（在读）"
    wrapped_header = extract_resume_profile(
        "简历\n李思齐 Siqi Li\n邮箱 lis...@example.com\n电话 13800001111"
    )
    assert wrapped_header["name"] == "李思齐"
    labelled_header = extract_resume_profile("姓名：李思齐（Siqi Li）\n邮箱: li@test.local")
    assert labelled_header["name"] == "李思齐"
    institution = extract_resume_profile("清华大学 Tsinghua University\n博士项目导师招聘")
    assert institution["name"] == ""


def test_profile_patch_persists_and_preserves_resume(client, db_session, admin_headers):
    candidate = _make_candidate(db_session, pdf_path="/uploads/original.pdf")
    original_raw = candidate.raw_text
    response = client.patch(f"/api/candidates/{candidate.id}", headers=admin_headers, json={
        "name": "  Correct Name  ", "phone": " +86 139-0000-1234 ",
        "email": " new@test.local ", "exp": " 硕士 ",
    })
    assert response.status_code == 200, response.text
    assert response.json()["name"] == "Correct Name"
    assert response.json()["phone"] == "+86 139-0000-1234"
    assert response.json()["raw_text"] == original_raw
    assert response.json()["pdf_path"] == "/uploads/original.pdf"
    refreshed = client.get(f"/api/candidates/{candidate.id}", headers=admin_headers).json()
    assert refreshed["email"] == "new@test.local"
    assert refreshed["exp"] == "硕士"
    assert len(refreshed["logs"]) == 1
    assert refreshed["logs"][0]["operator"] == "Admin"
    assert refreshed["updated_at"] != refreshed["created_at"]
    no_op = client.patch(f"/api/candidates/{candidate.id}", headers=admin_headers, json={"name": "Correct Name"})
    assert len(no_op.json()["logs"]) == 1
    cleared = client.patch(f"/api/candidates/{candidate.id}", headers=admin_headers, json={"phone": "", "email": "", "exp": ""})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["phone"] == ""
    assert cleared.json()["email"] == ""


def test_profile_patch_validates_before_mutation(client, db_session, admin_headers):
    candidate = _make_candidate(db_session)
    for payload in [
        {"name": " "}, {"name": "a" * 81}, {"email": "invalid"}, {"phone": "unknown"},
        {"phone": "123"}, {"exp": "a" * 81}, {"name": "bad\nname"},
        {"email": "a@test.local", "phone": "not a phone", "stage": "面试"},
    ]:
        response = client.patch(f"/api/candidates/{candidate.id}", headers=admin_headers, json=payload)
        assert response.status_code == 422, response.text
    db_session.expire_all()
    assert db_session.get(models.Candidate, candidate.id).stage == "初筛"
    assert db_session.query(models.CandidateLog).count() == 0


def test_profile_patch_requires_recruiting_role(client, db_session, make_auth_headers, share_candidate_job):
    candidate = _make_candidate(db_session)
    headers = make_auth_headers("profile-interviewer@test.local", role="Interviewer", name="Reviewer")
    assert client.patch(f"/api/candidates/{candidate.id}", headers=headers, json={"name": "Other"}).status_code == 403
    import datetime
    db_session.add(models.Interview(
        candidate_id=candidate.id, interviewer_name="Reviewer", job_title=candidate.job,
        start_time=datetime.datetime.utcnow(), end_time=datetime.datetime.utcnow(), location="Online",
    ))
    db_session.commit()
    assert client.patch(f"/api/candidates/{candidate.id}", headers=headers, json={"name": "Other", "stage": "面试"}).status_code == 403
    # A no-op must not leak the unmasked contacts through the PATCH response.
    no_op = client.patch(f"/api/candidates/{candidate.id}", headers=headers, json={})
    assert no_op.status_code == 200, no_op.text
    assert "*" in no_op.json()["phone"]
    for role in ("Recruiter", "Admin"):
        recruiter = make_auth_headers(f"profile-{role}@test.local", role=role)
        if role == "Recruiter":
            share_candidate_job(candidate, f"profile-{role}@test.local")
        response = client.patch(f"/api/candidates/{candidate.id}", headers=recruiter, json={"name": role})
        assert response.status_code == 200, response.text
    db_session.expire_all()
    assert db_session.get(models.Candidate, candidate.id).stage == "初筛"


@patch.dict("os.environ", RESUME_PARSING_ENABLED="true")
def test_resume_without_ai_extracts_real_basics(client, db_session, admin_headers):
    import main
    with patch.object(main, "api_key", ""), patch.object(main.genai, "GenerativeModel") as ai:
        response = client.post("/api/parse-resume", headers=admin_headers,
            files={"file": ("untrusted-filename.pdf", _valid_pdf_bytes("Name: Real Person | Phone: 13900001234 Email: real@test.local"), "application/pdf")})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["name"] == "Real Person"
        assert body["phone"] == "13900001234"
        assert body["email"] == "real@test.local"
        assert body["skills"] == []
        assert body["exp"] == "未知"
        assert body["job"] == "未指定职位"
        ai.assert_not_called()


@patch.dict("os.environ", RESUME_PARSING_ENABLED="true")
def test_resume_ai_failure_never_creates_demo_identity(client, db_session, admin_headers):
    import main
    for index, error in enumerate(("429 quota exceeded", "service unavailable")):
        with patch.object(main, "api_key", "synthetic-key"), patch.object(main.genai, "GenerativeModel", side_effect=RuntimeError(error)):
            response = client.post("/api/parse-resume", headers=admin_headers,
                files={"file": (f"wrong-person-{index}.pdf", _valid_pdf_bytes(f"Actual resume {index}"), "application/pdf")})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["name"] == "姓名待补充"
        assert body["email"] == "暂无"
        assert body["exp"] == "未知"
        assert body["skills"] == []
        assert "demo@example.com" not in response.text
        assert "Actual resume" in body["raw_text"]


@patch.dict("os.environ", RESUME_PARSING_ENABLED="true")
def test_resume_extraction_preserves_source_characters(client, db_session, admin_headers):
    import main
    source = "姓名：张雪 | 学历：本科\n聘用专员招聘，足球项目\n\n邮箱 actual@test.local"

    class Page:
        def extract_text(self):
            return source

    class Pdf:
        pages = [Page()]
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass

    with patch.object(main, "api_key", ""), patch.object(main.pdfplumber, "open", return_value=Pdf()):
        response = client.post("/api/parse-resume", headers=admin_headers,
            files={"file": ("resume.pdf", _valid_pdf_bytes(), "application/pdf")})
    assert response.status_code == 200, response.text
    assert response.json()["raw_text"] == source + "\n"
    assert response.json()["name"] == "张雪"
    assert response.json()["exp"] == "本科"
