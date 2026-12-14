"""Recruitment operations reporting and key position controls."""

import re
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

import models
import schemas
from database import engine, get_db


STAGE_BUCKETS = {
    "初筛": {"初筛"},
    "部门筛选": {"部门筛选", "用人部门筛选", "复筛通过"},
    "面试": {"面试", "面试中", "一面", "二面", "HR面"},
    "Offer": {"Offer", "发Offer", "沟通offer"},
    "背调": {"背调"},
    "入职": {"入职"},
}
ACTIVE_STAGES = set().union(*STAGE_BUCKETS.values())


class KeyPositionUpdate(BaseModel):
    is_key_position: bool


def _ensure_key_position_column():
    try:
        with engine.begin() as connection:
            inspector = inspect(connection)
            if "jobs" not in inspector.get_table_names():
                return
            columns = {column["name"] for column in inspector.get_columns("jobs")}
            if "is_key_position" not in columns:
                connection.execute(text(
                    "ALTER TABLE jobs ADD COLUMN is_key_position BOOLEAN NOT NULL DEFAULT FALSE"
                ))
    except Exception as error:
        print(f"Recruitment operations migration deferred: {error}")


def _is_stage_log(log):
    return bool(re.search(
        r"阶段|流转|推进|撤回|复筛|面试|重新进入流程|Offer|入职",
        log.action or "",
    ))


def _stage_started_at(candidate):
    for log in candidate.logs:
        if _is_stage_log(log):
            return log.created_at
    return candidate.created_at


def _job_recruiter(db, title):
    job = db.query(models.Job).filter(models.Job.title == title).order_by(models.Job.id.desc()).first()
    if not job or not job.hr_name:
        return None
    return db.query(models.User).filter(
        models.User.name == job.hr_name,
        models.User.role.in_(["SuperAdmin", "Admin", "Recruiter"]),
    ).order_by(models.User.id).first()


def _current_operator(db, candidate):
    if candidate.stage in {"部门筛选", "用人部门筛选"} and candidate.screening_user_id:
        assigned = db.get(models.User, candidate.screening_user_id)
        if assigned:
            return assigned
    if candidate.stage == "复筛通过":
        recruiter = _job_recruiter(db, candidate.job)
        if recruiter:
            return recruiter
    for log in candidate.logs:
        if _is_stage_log(log) and log.operator:
            user = db.query(models.User).filter(models.User.name == log.operator).order_by(models.User.id).first()
            if user:
                return user
    for log in candidate.logs:
        if log.operator and any(value in (log.action or "") for value in ("上传简历", "解析成功并入库")):
            user = db.query(models.User).filter(models.User.name == log.operator).order_by(models.User.id).first()
            if user:
                return user
    return _job_recruiter(db, candidate.job)


def _overdue_rows(db, owner_user_id=None, role=None, allowed_jobs=None, candidate_scope=None):
    now = datetime.utcnow()
    query = db.query(models.Candidate).filter(
        models.Candidate.stage.in_(ACTIVE_STAGES)
    )
    if candidate_scope is not None:
        query = query.filter(candidate_scope)
    candidates = query.order_by(models.Candidate.updated_at.asc()).all()
    results = []
    for candidate in candidates:
        if allowed_jobs is not None and candidate.job not in allowed_jobs:
            continue
        started_at = _stage_started_at(candidate)
        if not started_at or now - started_at <= timedelta(days=7):
            continue
        if role == "Interviewer" and not (
            candidate.stage in {"部门筛选", "用人部门筛选"}
            and candidate.screening_user_id == owner_user_id
        ):
            continue
        owner = _current_operator(db, candidate)
        if owner_user_id is not None and (not owner or owner.id != owner_user_id):
            continue
        results.append({
            "candidate_id": candidate.id,
            "candidate_name": candidate.name or "姓名待补充",
            "job": candidate.job or "未指定职位",
            "stage": candidate.stage or "初筛",
            "stage_since": started_at,
            "age_days": max(8, (now - started_at).days),
            "owner_name": owner.name if owner else "负责人待识别",
        })
    return results


def create_router(get_current_user, recruiter_candidate_scope):
    _ensure_key_position_column()
    router = APIRouter()

    @router.get("/api/recruitment-ops")
    def get_recruitment_ops(
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        db: Session = Depends(get_db),
        current_user: models.User = Depends(get_current_user),
    ):
        if current_user.role != "SuperAdmin":
            raise HTTPException(status_code=403, detail="仅超级管理员可以查看招聘运营看板")
        period_end = end_date or date.today()
        period_start = start_date or (period_end - timedelta(days=29))
        if period_start > period_end:
            raise HTTPException(status_code=422, detail="统计开始日期不能晚于结束日期")
        start_at = datetime.combine(period_start, datetime.min.time())
        end_at = datetime.combine(period_end + timedelta(days=1), datetime.min.time())

        jobs = db.query(models.Job).order_by(models.Job.title).all()
        candidates = db.query(models.Candidate).all()
        active_candidates = [item for item in candidates if (item.stage or "初筛") in ACTIVE_STAGES]
        new_count = sum(1 for item in candidates if item.created_at and start_at <= item.created_at < end_at)
        period_logs = db.query(models.CandidateLog).filter(
            models.CandidateLog.created_at >= start_at,
            models.CandidateLog.created_at < end_at,
        ).all()
        progress_logs = [log for log in period_logs if _is_stage_log(log)]
        progressed = {log.candidate_id for log in progress_logs}
        hires = {log.candidate_id for log in progress_logs if "入职" in (log.action or "")}
        overdue = _overdue_rows(db)

        now = datetime.utcnow()
        pipeline = []
        for label, stages in STAGE_BUCKETS.items():
            stage_candidates = [item for item in active_candidates if (item.stage or "初筛") in stages]
            ages = [max(0, (now - _stage_started_at(item)).days) for item in stage_candidates]
            pipeline.append({
                "stage": label,
                "count": len(stage_candidates),
                "overdue_count": sum(1 for value in ages if value > 7),
                "average_days": round(sum(ages) / len(ages), 1) if ages else 0,
            })

        key_jobs = []
        for job in jobs:
            if not job.is_key_position:
                continue
            job_candidates = [item for item in active_candidates if item.job == job.title]
            key_jobs.append({
                "id": job.id,
                "title": job.title,
                "department": job.department or "未分配部门",
                "status": job.status or "状态未知",
                "headcount": job.headcount or 1,
                "candidate_count": len(job_candidates),
                "overdue_count": sum(1 for item in overdue if item["job"] == job.title),
                "stages": {
                    label: sum(1 for item in job_candidates if (item.stage or "初筛") in stages)
                    for label, stages in STAGE_BUCKETS.items()
                },
            })

        return {
            "period": {"start_date": period_start.isoformat(), "end_date": period_end.isoformat()},
            "summary": {
                "active_jobs": sum(1 for job in jobs if job.status == "热招中"),
                "key_jobs": sum(1 for job in jobs if job.is_key_position and job.status == "热招中"),
                "new_candidates": new_count,
                "progressed_candidates": len(progressed),
                "hires": len(hires),
                "active_candidates": len(active_candidates),
                "overdue_candidates": len(overdue),
            },
            "pipeline": pipeline,
            "key_jobs_detail": key_jobs,
            "overdue": overdue,
        }

    @router.get("/api/recruitment-ops/my-overdue")
    def get_my_overdue(
        db: Session = Depends(get_db),
        current_user: models.User = Depends(get_current_user),
    ):
        allowed_jobs = None
        if current_user.role == "HiringManager":
            invitation = db.query(models.UserInvitation).filter(
                models.UserInvitation.email == current_user.email
            ).first()
            allowed_jobs = {
                job.title for job in db.query(models.Job).filter_by(department=invitation.department).all()
            } if invitation and invitation.department else set()
        scope = recruiter_candidate_scope(db, current_user) if current_user.role == "Recruiter" else None
        return _overdue_rows(db, current_user.id, current_user.role, allowed_jobs, scope)

    @router.patch("/api/jobs/{job_id}/key-position", response_model=schemas.Job)
    def set_key_position(
        job_id: int,
        update: KeyPositionUpdate,
        db: Session = Depends(get_db),
        current_user: models.User = Depends(get_current_user),
    ):
        if current_user.role != "SuperAdmin":
            raise HTTPException(status_code=403, detail="仅超级管理员可以标记关键职位")
        job = db.get(models.Job, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="职位不存在")
        job.is_key_position = update.is_key_position
        db.commit()
        db.refresh(job)
        return job

    @router.get("/recruitment-ops.html")
    def read_recruitment_ops_page():
        return FileResponse("recruitment-ops.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

    return router
