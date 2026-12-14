from unittest.mock import patch

import models


def test_candidate_delete_is_sep_only_and_cleans_associated_records(
    client, db_session, admin_headers
):
    candidate = models.Candidate(name="Delete Me", job="QA", stage="初筛", pdf_path="/uploads/delete.pdf")
    db_session.add(candidate)
    db_session.commit()
    db_session.refresh(candidate)
    candidate_id = candidate.id
    db_session.add(models.ResumeDocument(path=candidate.pdf_path, content=b"%PDF-test"))
    db_session.add(models.JobApplication(candidate_id=candidate.id, job_title="QA", stage="初筛"))
    db_session.add(models.SystemTask(title="Candidate task", candidate_id=candidate.id))
    db_session.add(models.OfferApprovalInstance(
        candidate_id=candidate.id, candidate_name=candidate.name, job_title="QA",
        salary="", job_level="", department="", creator_email="admin@test.local",
        steps_data=[], offer_details={},
    ))
    interview = models.Interview(
        candidate_id=candidate.id, interviewer_name="Interviewer", job_title="QA",
    )
    db_session.add(interview)
    db_session.commit()
    db_session.refresh(interview)
    interview_id = interview.id
    db_session.add(models.FeishuDelivery(
        interview_id=interview_id, app_id="test", open_id="recipient",
        uuid="test-notification", content="{}",
    ))
    db_session.add(models.InterviewFeedbackRevision(
        interview_id=interview.id, revision_number=1, action="created",
        actor_name="Interviewer", actor_role="Interviewer", feedback_snapshot="{}",
    ))
    db_session.commit()

    with patch.dict("os.environ", CONTAINER_ENV="test"):
        assert client.delete(f"/api/candidates/{candidate_id}", headers=admin_headers).status_code == 404

    with patch.dict("os.environ", CONTAINER_ENV="sep"):
        result = client.delete(f"/api/candidates/{candidate_id}", headers=admin_headers)

    assert result.status_code == 200, result.text
    db_session.expire_all()
    assert db_session.get(models.Candidate, candidate_id) is None
    assert db_session.get(models.ResumeDocument, "/uploads/delete.pdf") is None
    assert db_session.query(models.JobApplication).filter_by(candidate_id=candidate_id).count() == 0
    assert db_session.query(models.Interview).filter_by(candidate_id=candidate_id).count() == 0
    assert db_session.query(models.FeishuDelivery).filter_by(interview_id=interview_id).count() == 0
    assert db_session.query(models.InterviewFeedbackRevision).filter_by(interview_id=interview_id).count() == 0
    assert db_session.query(models.SystemTask).filter_by(candidate_id=candidate_id).count() == 0
    assert db_session.query(models.OfferApprovalInstance).filter_by(candidate_id=candidate_id).count() == 0


def test_candidate_delete_is_not_available_to_non_hr_roles(client, db_session, make_auth_headers):
    candidate = models.Candidate(name="Keep Me", job="QA", stage="初筛")
    db_session.add(candidate)
    db_session.commit()
    headers = make_auth_headers("interviewer-delete@test.local", role="Interviewer")
    with patch.dict("os.environ", CONTAINER_ENV="sep"):
        response = client.delete(f"/api/candidates/{candidate.id}", headers=headers)
    assert response.status_code == 403
    assert db_session.get(models.Candidate, candidate.id) is not None
