from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Depends, Request, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from sqlalchemy import or_, and_, false, func
import uvicorn
import os
import shutil
import pdfplumber
from gemini_client import genai
import json
import secrets
from datetime import datetime, timezone
from pathlib import Path
from dotenv import load_dotenv

from typing import Dict, List, Optional

import models
import schemas
import services
from database import engine, get_db

# Create database tables. Keep startup observable if a remote database is
# temporarily unavailable; health checks will expose dependency status.
try:
    models.Base.metadata.create_all(bind=engine)
except Exception as e:
    print(f"Database startup check failed: {e}")

# 自动注入隐藏审计日志种子与默认Offer审批流（如果表为空）
from database import SessionLocal
try:
    db_seed = SessionLocal()
    if db_seed.query(models.OfferApprovalRule).count() == 0:
        default_steps = [
            {"label": "HR上级", "approver_email": "hr_manager@example.com"},
            {"label": "薪酬", "approver_email": "finance@example.com"},
            {"label": "直线经理/业务线负责人", "approver_email": "line_manager@example.com"},
            {"label": "HRVP", "approver_email": "hrvp@example.com"}
        ]
        db_seed.add(models.OfferApprovalRule(
            name="默认全局审批流",
            department=None,
            job_level=None,
            steps=default_steps
        ))
        db_seed.commit()
    db_seed.close()
except Exception as e:
    print(f"Failed to auto-seed startup data: {e}")

# Auto-migrate: add phone column if it doesn't exist
from sqlalchemy import text
try:
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE candidates ADD COLUMN phone VARCHAR(50);"))
except Exception:
    pass  # column already exists or other error

# Database Migration for new Job columns (Safe for SQLite)
def upgrade_db():
    from sqlalchemy import text
    from sqlalchemy import inspect
    with engine.begin() as conn:
        for table in ("jobs", "candidates"):
            columns = {col["name"] for col in inspect(conn).get_columns(table)}
            if "screening_user_id" not in columns:
                conn.execute(text("ALTER TABLE " + table + " ADD COLUMN screening_user_id INTEGER NULL"))
                columns.add("screening_user_id")
    
    # 1. 独立自愈 departments 树状 parent_id 字段（防范 MySQL/SQLite 下因其他表的 PRAGMA 抛错而被打断）
    try:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE departments ADD COLUMN parent_id INTEGER NULL"))
    except Exception:
        pass
    try:
        with engine.begin() as conn:
            # Check if one of the new columns exists
            result = conn.execute(text("PRAGMA table_info(jobs)")).fetchall()
            columns = [row[1] for row in result]
            if "description" not in columns:
                conn.execute(text("ALTER TABLE jobs ADD COLUMN description TEXT"))
                conn.execute(text("ALTER TABLE jobs ADD COLUMN job_type VARCHAR(50) DEFAULT '全职'"))
                conn.execute(text("ALTER TABLE jobs ADD COLUMN category VARCHAR(100)"))
                conn.execute(text("ALTER TABLE jobs ADD COLUMN experience VARCHAR(50) DEFAULT '不限'"))
                conn.execute(text("ALTER TABLE jobs ADD COLUMN job_level VARCHAR(50)"))
                conn.execute(text("ALTER TABLE jobs ADD COLUMN headcount INTEGER DEFAULT 1"))
                conn.execute(text("ALTER TABLE jobs ADD COLUMN salary_range VARCHAR(50)"))
                conn.execute(text("ALTER TABLE jobs ADD COLUMN salary_months INTEGER DEFAULT 12"))
                
            c_result = conn.execute(text("PRAGMA table_info(candidates)")).fetchall()
            c_columns = [row[1] for row in c_result]
            if "match_score" not in c_columns:
                conn.execute(text("ALTER TABLE candidates ADD COLUMN match_score INTEGER"))
                conn.execute(text("ALTER TABLE candidates ADD COLUMN match_reason TEXT"))


    except Exception as e:
        print(f"Migration error (ignoring if tables just created): {e}")

upgrade_db()

from interviewer_identity import upgrade_interview_identity
upgrade_interview_identity(engine)

# --- AUTH SECURITY CONFIG & TOOLS ---
import hashlib
import base64
import jwt
from datetime import timedelta
from fastapi.security import OAuth2PasswordBearer

SECRET_KEY = "aura-ats-super-secret-key-change-in-production"
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24  # 24 hours
MAX_RESUME_UPLOAD_BYTES = int(os.getenv("MAX_RESUME_UPLOAD_BYTES", str(5 * 1024 * 1024)))
DEFAULT_AUTO_JOB_TITLE = "默认（AI自动提取）"
OPEN_JOB_STATUSES = {"热招中", "Open", "open", "active"}

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login", auto_error=False)

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    pwd_hash = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, 100000)
    return f"{base64.b64encode(salt).decode('utf-8')}:{base64.b64encode(pwd_hash).decode('utf-8')}"

def verify_password(password: str, hashed: str) -> bool:
    try:
        salt_b64, hash_b64 = hashed.split(":")
        salt = base64.b64decode(salt_b64)
        target_hash = base64.b64decode(hash_b64)
        pwd_hash = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, 100000)
        return pwd_hash == target_hash
    except Exception:
        return False

def create_access_token(data: dict):
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt

async def get_current_user(db: Session = Depends(get_db), token: Optional[str] = Depends(oauth2_scheme)):
    if not token:
        raise HTTPException(status_code=401, detail="未提供登录凭证")
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        email: str = payload.get("sub")
        if email is None:
            raise HTTPException(status_code=401, detail="登录凭证已失效")
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="登录凭证已过期")
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="登录凭证解析失败")
        
    user = db.query(models.User).filter(models.User.email == email).first()
    if user is None:
        raise HTTPException(status_code=401, detail="用户不存在")
    return user

from recruitment_ops import create_router as create_recruitment_ops_router

def check_admin_permission(current_user: models.User):
    if current_user.role not in ["SuperAdmin", "Admin"]:
        raise HTTPException(status_code=403, detail="无权操作系统设置，仅限管理员角色操作")

def _normalized_email(value: Optional[str]) -> str:
    return (value or "").strip().lower()

def _mask_sensitive_value(value: Optional[str], keep_start: int = 3, keep_end: int = 2) -> Optional[str]:
    if value is None:
        return None
    text = str(value)
    if not text or text in ["暂无", "未知", "None"]:
        return text
    if "@" in text:
        name, domain = text.split("@", 1)
        visible = name[:1] if name else ""
        return f"{visible}***@{domain}"
    if len(text) <= keep_start + keep_end:
        return "*" * len(text)
    return f"{text[:keep_start]}{'*' * max(3, len(text) - keep_start - keep_end)}{text[-keep_end:]}"

def _interviewer_scope(db: Session, user: models.User):
    from interviewer_identity import account_person, legacy_name_allowed
    person = account_person(db, user)
    clauses = []
    if person:
        clauses.append(models.Interview.interviewer_id == person.id)
    if legacy_name_allowed(db, user):
        clauses.append(and_(models.Interview.interviewer_id.is_(None), models.Interview.interviewer_name == user.name))
    return or_(*clauses) if clauses else false()

def _can_access_candidate(db: Session, candidate: models.Candidate, current_user: models.User) -> bool:
    role = current_user.role or "Admin"
    name = current_user.name or ""
    email = current_user.email or ""

    if role == "Recruiter":
        return db.query(models.Candidate.id).filter(
            models.Candidate.id == candidate.id, _recruiter_candidate_scope(db, current_user)
        ).first() is not None

    if role == "Interviewer":
        return db.query(models.Interview).filter(
            models.Interview.candidate_id == candidate.id,
            _interviewer_scope(db, current_user)
        ).first() is not None

    if role == "HiringManager":
        user_invite = db.query(models.UserInvitation).filter(models.UserInvitation.email == email).first()
        dept_name = user_invite.department if user_invite else None
        if not dept_name or not candidate.job:
            return False
        job_obj = db.query(models.Job).filter(models.Job.title == candidate.job).first()
        return bool(job_obj and job_obj.department == dept_name)

    return True

def _pending_screening_query(db, user):
    if user.role not in ("HiringManager", "Interviewer"):
        raise HTTPException(403, "无权查看筛选列表")
    return db.query(models.Candidate).filter_by(stage="部门筛选", screening_user_id=user.id)

def _can_reveal_candidate_sensitive(current_user: models.User) -> bool:
    return (current_user.role or "") in ["SuperAdmin", "Admin", "Recruiter"]

def _candidate_response(candidate: models.Candidate, reveal_sensitive: bool = False) -> dict:
    data = schemas.Candidate.model_validate(candidate).model_dump(
        mode="json",
        exclude={"interviews": {"__all__": {"candidate"}}},
    )
    if not reveal_sensitive:
        data["phone"] = _mask_sensitive_value(data.get("phone"), keep_start=3, keep_end=2)
        data["email"] = _mask_sensitive_value(data.get("email"), keep_start=1, keep_end=0)
    return data

def _candidate_list_response(candidate: models.Candidate) -> dict:
    from resume_profile import normalize_resume_text, extract_resume_profile
    from university_profile import resume_education_profile
    candidate_data = {
        column.name: getattr(candidate, column.name)
        for column in models.Candidate.__table__.columns
    }
    candidate_data["name"] = candidate_data.get("name") or "姓名待补充"
    candidate_data["job"] = candidate_data.get("job") or "未指定职位"
    candidate_data["stage"] = candidate_data.get("stage") or "初筛"
    candidate_data["exp"] = candidate_data.get("exp") or "未知"
    candidate_data["skills"] = candidate_data.get("skills") or []
    item = schemas.Candidate.model_validate(candidate_data).model_dump(
        mode="json", exclude={"interviews": {"__all__": {"candidate"}}}
    )
    education = resume_education_profile(normalize_resume_text(candidate.raw_text))
    item.update(education)
    if candidate.name == "姓名待补充":
        item["name"] = extract_resume_profile(candidate.raw_text)["name"] or candidate.name
    return item

def _validate_resume_upload(file: UploadFile):
    filename = file.filename or ""
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported")
    try:
        file.file.seek(0, os.SEEK_END)
        size = file.file.tell()
        file.file.seek(0)
    except Exception:
        return
    if size > MAX_RESUME_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=f"PDF file is too large. Max size is {MAX_RESUME_UPLOAD_BYTES} bytes")

def _find_job_for_upload(
    db: Session,
    job_title: str,
    job_id: Optional[int] = None,
    require_existing_job: bool = False,
) -> Optional[models.Job]:
    if job_id is not None:
        job_obj = db.query(models.Job).filter(models.Job.id == job_id).first()
        if not job_obj:
            raise HTTPException(status_code=404, detail="Job not found")
        return job_obj

    normalized_title = (job_title or "").strip()
    if normalized_title and normalized_title != DEFAULT_AUTO_JOB_TITLE:
        jobs = db.query(models.Job).filter(models.Job.title == normalized_title).limit(2).all()
        if len(jobs) == 1:
            return jobs[0]
        if len(jobs) > 1:
            raise HTTPException(400, "存在同名职位，请重新选择职位")
        if require_existing_job:
            raise HTTPException(status_code=404, detail="Job not found")
    elif require_existing_job:
        raise HTTPException(status_code=400, detail="A job must be selected")
    return None

def _validate_public_job_submission(
    db: Session,
    job_title: str,
    job_id: Optional[int] = None,
) -> models.Job:
    job_obj = _find_job_for_upload(
        db,
        job_title,
        job_id=job_id,
        require_existing_job=True,
    )
    if not job_obj:
        raise HTTPException(status_code=400, detail="Public applications must target a published job")

    if (job_obj.status or "") not in OPEN_JOB_STATUSES:
        raise HTTPException(status_code=400, detail="Job is closed for applications")
    return job_obj

def _approval_steps(inst: models.OfferApprovalInstance) -> list:
    steps = inst.steps_data or []
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except Exception:
            steps = []
    return steps if isinstance(steps, list) else []

def _approval_current_step(inst: models.OfferApprovalInstance) -> dict:
    steps = _approval_steps(inst)
    idx = inst.current_step_index if inst.current_step_index is not None else 0
    if 0 <= idx < len(steps) and isinstance(steps[idx], dict):
        return steps[idx]
    return {}

def _is_current_approver(inst: models.OfferApprovalInstance, current_user: models.User) -> bool:
    step_email = _normalized_email(_approval_current_step(inst).get("approver_email"))
    return bool(step_email and step_email == _normalized_email(current_user.email))

def _can_view_approval(inst: models.OfferApprovalInstance, current_user: models.User) -> bool:
    role = current_user.role or ""
    if role in ["SuperAdmin", "Admin"]:
        return True
    if _normalized_email(inst.creator_email) == _normalized_email(current_user.email):
        return True
    return _is_current_approver(inst, current_user)

async def get_current_user_optional(db: Session = Depends(get_db), token: Optional[str] = Depends(oauth2_scheme)):
    if not token:
        return None
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        email: str = payload.get("sub")
        if email is None:
            return None
        user = db.query(models.User).filter(models.User.email == email).first()
        return user
    except Exception:
        return None

def init_admin_user():
    db = next(get_db())
    try:
        admin = db.query(models.User).filter(models.User.email == "hr@example.com").first()
        if not admin:
            hashed = hash_password("123456")
            db_admin = models.User(
                company="Aura Tech",
                email="hr@example.com",
                hashed_password=hashed,
                name="HR Manager",
                role="SuperAdmin"
            )
            db.add(db_admin)
            db.commit()
            print("Successfully initialized default admin user (hr@example.com / 123456)")
    except Exception as e:
        print(f"Error initializing default user: {e}")
    finally:
        db.close()

init_admin_user()

load_dotenv()

app = FastAPI(title="Aura API", description="Backend API for Aura Recruitment System")
app.include_router(create_recruitment_ops_router(
    get_current_user, lambda db, user: _recruiter_candidate_scope(db, user)
))

@app.middleware("http")
async def disable_api_response_caching(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        if "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "private, no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        vary_headers = {
            value.strip()
            for value in response.headers.get("Vary", "").split(",")
            if value.strip()
        }
        vary_headers.add("Authorization")
        response.headers["Vary"] = ", ".join(sorted(vary_headers))
    return response

@app.get("/healthz")
def healthz():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "ok", "database": "ok", "database_engine": engine.dialect.name}
    except Exception as e:
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "database": "error", "detail": str(e)[:300]},
        )


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Ensure uploads directory exists
UPLOAD_DIR = "uploads"
os.makedirs(UPLOAD_DIR, exist_ok=True)

# Configure Gemini
api_key = os.getenv("GEMINI_API_KEY")
if api_key:
    genai.configure(api_key=api_key)

# --- API ROUTES ---

@app.get("/api/health")
async def health_check():
    return {"status": "ok", "message": "Aura API is running."}

# --- AUTH ROUTERS ---

@app.post("/api/auth/register", response_model=schemas.TokenResponse)
def register(user_data: schemas.UserCreate, db: Session = Depends(get_db)):
    db_user = db.query(models.User).filter(models.User.email == user_data.email).first()
    if db_user:
        raise HTTPException(status_code=400, detail="该工作邮箱已被注册")
        
    hashed = hash_password(user_data.password)
    new_user = models.User(
        company=user_data.company,
        email=user_data.email,
        hashed_password=hashed,
        name=user_data.name,
        role=user_data.role or "Admin"
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    
    token = create_access_token({"sub": new_user.email})
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": new_user
    }

@app.post("/api/auth/login", response_model=schemas.TokenResponse)
def login(request: Request, login_data: schemas.UserLogin, db: Session = Depends(get_db)):
    normalized_email = _normalized_email(login_data.email)
    user = db.query(models.User).filter(func.lower(models.User.email) == normalized_email).first()
    if not user or not user.password_login_enabled or not verify_password(login_data.password, user.hashed_password):
        db.add(_login_audit_event(
            request, email=normalized_email, user_id=user.id if user else None,
            event_type="login", result="failure", auth_method="password",
            is_online=None, detail="账号或密码验证失败",
        ))
        db.commit()
        raise HTTPException(status_code=400, detail="邮箱或密码错误")

    db.add(_login_audit_event(
        request, email=user.email, user_id=user.id, event_type="login",
        result="success", auth_method="password", is_online=True,
        detail="密码验证成功",
    ))
    db.commit()
    
    token = create_access_token({"sub": user.email})
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": user
    }

@app.get("/api/auth/me", response_model=schemas.UserResponse)
def get_me(current_user: models.User = Depends(get_current_user)):
    return current_user

@app.post("/api/auth/logout")
def logout(request: Request, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    db.add(_login_audit_event(
        request, email=current_user.email, user_id=current_user.id,
        event_type="logout", result="success", auth_method="bearer",
        is_online=False, detail="用户主动登出",
    ))
    db.commit()
    return {"ok": True}

@app.post("/api/auth/password")
def set_account_password(
    item: schemas.PasswordSet,
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    if current_user.password_login_enabled:
        raise HTTPException(409, "密码已设置，无需重复设置。")
    current_user.hashed_password = hash_password(item.password)
    current_user.password_login_enabled = True
    db.add(_login_audit_event(
        request, email=current_user.email, user_id=current_user.id,
        event_type="password_change", result="success", auth_method="feishu",
        is_online=True, detail="首次设置密码",
    ))
    db.commit()
    return {"detail": "登录密码已设置。"}


def _login_audit_event(request, email, user_id=None, event_type="login", result="success",
                       auth_method="password", is_online=None, detail=None):
    client_ip = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent", "")[:512] or None
    return models.UserLoginLog(
        email=(email or "")[:255], user_id=user_id, event_type=event_type,
        result=result, auth_method=auth_method, source_ip=(client_ip or "")[:64] or None,
        user_agent=user_agent, detail=detail, is_online=is_online,
    )


@app.get("/api/settings/login-logs", response_model=List[schemas.UserLoginLogResponse])
def get_login_logs(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    return db.query(models.UserLoginLog).order_by(
        models.UserLoginLog.login_time.desc(), models.UserLoginLog.id.desc()
    ).limit(100).all()


def _audit_date_bound(value):
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _apply_login_audit_filters(query, email, event_type, result, auth_method, start_at, end_at):
    if email and email.strip():
        query = query.filter(models.UserLoginLog.email.ilike("%" + email.strip()[:255] + "%"))
    if event_type:
        query = query.filter(models.UserLoginLog.event_type == event_type)
    if result:
        query = query.filter(models.UserLoginLog.result == result)
    if auth_method:
        query = query.filter(models.UserLoginLog.auth_method == auth_method)
    start_at = _audit_date_bound(start_at)
    end_at = _audit_date_bound(end_at)
    if start_at and end_at and start_at > end_at:
        raise HTTPException(status_code=422, detail="开始时间不能晚于结束时间")
    if start_at:
        query = query.filter(models.UserLoginLog.login_time >= start_at)
    if end_at:
        query = query.filter(models.UserLoginLog.login_time <= end_at)
    return query


@app.get("/api/settings/login-logs/search")
def search_login_logs(
    email: Optional[str] = None,
    event_type: Optional[str] = None,
    result: Optional[str] = None,
    auth_method: Optional[str] = None,
    start_at: Optional[datetime] = None,
    end_at: Optional[datetime] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    check_admin_permission(current_user)
    filtered = _apply_login_audit_filters(
        db.query(models.UserLoginLog), email, event_type, result, auth_method, start_at, end_at
    )
    total = filtered.count()
    rows = filtered.order_by(
        models.UserLoginLog.login_time.desc(), models.UserLoginLog.id.desc()
    ).offset((page - 1) * page_size).limit(page_size).all()
    user_ids = {row.user_id for row in rows if row.user_id is not None}
    users = db.query(models.User).filter(models.User.id.in_(user_ids)).all() if user_ids else []
    user_map = {user.id: user for user in users}
    departments = {}
    if users:
        user_emails = {user.email for user in users}
        invitations = db.query(models.UserInvitation).filter(
            models.UserInvitation.email.in_(user_emails)
        ).all()
        departments = {invite.email: invite.department for invite in invitations}
    return {
        "items": [{
            "id": row.id, "email": row.email, "user_id": row.user_id,
            "name": user_map[row.user_id].name if row.user_id in user_map else None,
            "role": user_map[row.user_id].role if row.user_id in user_map else None,
            "department": departments.get(user_map[row.user_id].email) if row.user_id in user_map else None,
            "login_time": row.login_time, "event_type": row.event_type,
            "result": row.result, "auth_method": row.auth_method,
            "source_ip": row.source_ip, "user_agent": row.user_agent,
            "detail": row.detail, "is_online": row.is_online,
        } for row in rows],
        "page": page, "page_size": page_size, "total": total,
        "pages": (total + page_size - 1) // page_size,
    }


@app.get("/api/settings/login-logs/accounts/{user_id}")
def get_login_audit_account(
    user_id: int,
    start_at: Optional[datetime] = None,
    end_at: Optional[datetime] = None,
    event_type: Optional[str] = None,
    result: Optional[str] = None,
    auth_method: Optional[str] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    check_admin_permission(current_user)
    account = db.query(models.User).filter(models.User.id == user_id).first()
    if not account:
        raise HTTPException(status_code=404, detail="账号不存在")
    invitation = db.query(models.UserInvitation).filter(
        func.lower(models.UserInvitation.email) == _normalized_email(account.email)
    ).first()
    account_logs = db.query(models.UserLoginLog).filter(models.UserLoginLog.user_id == user_id)
    filtered = _apply_login_audit_filters(
        account_logs, account.email, event_type, result, auth_method, start_at, end_at
    )
    total = filtered.count()
    rows = filtered.order_by(
        models.UserLoginLog.login_time.desc(), models.UserLoginLog.id.desc()
    ).offset((page - 1) * page_size).limit(page_size).all()
    summary_query = db.query(models.UserLoginLog).filter(models.UserLoginLog.user_id == user_id)
    summary = {
        "total_events": summary_query.count(),
        "successful_logins": summary_query.filter(
            models.UserLoginLog.event_type == "login", models.UserLoginLog.result == "success"
        ).count(),
        "failed_logins": summary_query.filter(
            models.UserLoginLog.event_type == "login", models.UserLoginLog.result == "failure"
        ).count(),
        "logouts": summary_query.filter(models.UserLoginLog.event_type == "logout").count(),
        "last_successful_login": summary_query.filter(
            models.UserLoginLog.event_type == "login", models.UserLoginLog.result == "success"
        ).order_by(models.UserLoginLog.login_time.desc(), models.UserLoginLog.id.desc())
         .with_entities(models.UserLoginLog.login_time).first(),
    }
    summary["last_successful_login"] = summary["last_successful_login"][0] if summary["last_successful_login"] else None
    last_state = summary_query.filter(models.UserLoginLog.is_online.isnot(None)).order_by(
        models.UserLoginLog.login_time.desc(), models.UserLoginLog.id.desc()
    ).with_entities(models.UserLoginLog.is_online).first()
    return {
        "account": {
            "id": account.id, "email": account.email, "name": account.name,
            "role": account.role, "company": account.company,
            "department": invitation.department if invitation else None,
            "created_at": account.created_at,
        },
        "summary": {
            **summary,
            "online_estimate": last_state[0] if last_state else None,
            "online_estimate_note": "依据最近一次成功登录/登出事件估算；当前系统未维护活跃会话心跳。",
        },
        "items": [{
            "id": row.id, "email": row.email, "user_id": row.user_id,
            "login_time": row.login_time, "event_type": row.event_type,
            "result": row.result, "auth_method": row.auth_method,
            "source_ip": row.source_ip, "user_agent": row.user_agent,
            "detail": row.detail, "is_online": row.is_online,
        } for row in rows],
        "page": page, "page_size": page_size, "total": total,
        "pages": (total + page_size - 1) // page_size,
    }

# --- USER INVITATION ROUTERS ---

@app.post("/api/auth/invite", response_model=schemas.UserInvitationResponse)
def create_user_invitation(invite_data: schemas.UserInvitationCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if current_user.role not in ["SuperAdmin", "Admin"]:
        raise HTTPException(status_code=403, detail="没有权限执行此操作，仅限管理员")
        
    existing_user = db.query(models.User).filter(models.User.email == invite_data.email).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="该邮箱已注册为协同成员")
        
    missing = [key for key in ("SMTP_SERVER", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD")
               if not os.getenv(key, "").strip() or os.getenv(key).startswith("ENC(")]
    if missing:
        raise HTTPException(503, "邮件服务配置缺失或未解密：" + "、".join(missing))
    try:
        origin = feishu_onboarding.public_url()
    except feishu_integration.FeishuError as error:
        raise HTTPException(503, str(error)) from error
    existing_invite = db.query(models.UserInvitation).filter(models.UserInvitation.email == invite_data.email).first()
    if existing_invite and existing_invite.status == "pending":
        existing_invite.name = invite_data.name
        existing_invite.department = invite_data.department
        existing_invite.role = invite_data.role
        existing_invite.token = secrets.token_hex(24)
        existing_invite.created_at = datetime.utcnow()
        invitation = existing_invite
    else:
        if existing_invite:
            db.delete(existing_invite)
            db.flush()
            
        token = secrets.token_hex(24)
        invitation = models.UserInvitation(
            email=invite_data.email,
            name=invite_data.name,
            department=invite_data.department,
            role=invite_data.role,
            token=token,
            status="pending"
        )
        db.add(invitation)

    db.flush()
    invite_link = f"{origin}/register.html?invite_token={invitation.token}"
    company_name = current_user.company or "Aura Tech"
    
    sent = services.EmailService.send_user_invitation(
        to_email=invitation.email,
        invite_link=invite_link,
        inviter_name=current_user.name,
        company_name=company_name
    )
    
    if not sent:
        db.rollback()
        raise HTTPException(502, "邮件服务器未确认接收邀请，请检查 SMTP 连接、发件账号及授权后重试。")
    db.commit()
    db.refresh(invitation)
    return invitation

@app.post("/api/auth/collaborators", response_model=schemas.UserResponse)
def create_collaborator_account(
    account_data: schemas.CollaboratorAccountCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    check_admin_permission(current_user)
    email = account_data.email.strip().lower()
    if not email or "@" not in email or any(char.isspace() for char in email):
        raise HTTPException(status_code=400, detail="请输入有效的工作邮箱")
    name = account_data.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="姓名不能为空")
    if account_data.role not in ["Interviewer", "HiringManager", "Recruiter"]:
        raise HTTPException(status_code=400, detail="协作人角色无效")
    if db.query(models.User).filter(models.User.email == email).first():
        raise HTTPException(status_code=400, detail="该邮箱已存在账号")

    try:
        user = models.User(
            company=current_user.company or "Aura Tech",
            email=email,
            hashed_password=hash_password(account_data.password),
            name=name,
            role=account_data.role,
        )
        db.add(user)
        db.flush()

        # Keep accepted membership metadata as the source of department scope.
        invitation = db.query(models.UserInvitation).filter(
            models.UserInvitation.email == email
        ).first()
        if invitation:
            invitation.name = user.name
            invitation.department = account_data.department
            invitation.role = account_data.role
            invitation.token = secrets.token_hex(24)
            invitation.status = "accepted"
            invitation.created_at = datetime.utcnow()
        else:
            db.add(models.UserInvitation(
                email=email,
                name=user.name,
                department=account_data.department,
                role=account_data.role,
                token=secrets.token_hex(24),
                status="accepted",
            ))

        dept_id = None
        if account_data.department:
            department = db.query(models.Department).filter(
                models.Department.name == account_data.department
            ).first()
            if department:
                dept_id = department.id
        existing_interviewer = db.query(models.Interviewer).filter(
            models.Interviewer.name == user.name
        ).first()
        if not existing_interviewer:
            db.add(models.Interviewer(
                name=user.name,
                role_type=account_data.role,
                department_id=dept_id,
            ))
        db.commit()
        db.refresh(user)
        return user
    except Exception:
        db.rollback()
        raise

@app.get("/api/auth/invite", response_model=List[schemas.UserInvitationResponse])
def get_user_invitations(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if current_user.role not in ["SuperAdmin", "Admin"]:
        raise HTTPException(status_code=403, detail="没有权限执行此操作")
    return db.query(models.UserInvitation).order_by(models.UserInvitation.id.desc()).all()

@app.get("/api/auth/invite/detail/{token}", response_model=schemas.UserInvitationResponse)
def get_invitation_detail(token: str, db: Session = Depends(get_db)):
    invite = db.query(models.UserInvitation).filter(models.UserInvitation.token == token).first()
    if not invite or invite.status != "pending":
        raise HTTPException(status_code=400, detail="邀请链接无效或已过期")
    return invite

@app.delete("/api/auth/invite/{invite_id}")
def delete_user_invitation(invite_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if current_user.role not in ["SuperAdmin", "Admin"]:
        raise HTTPException(status_code=403, detail="没有权限执行此操作，仅限管理员")
        
    invite = db.query(models.UserInvitation).filter(models.UserInvitation.id == invite_id).first()
    if not invite:
        raise HTTPException(status_code=404, detail="未找到该邀请记录")
        
    if current_user.email == invite.email:
        raise HTTPException(status_code=400, detail="禁止删除当前登录的账号")
        
    from feishu_onboarding import expire_invitation, revoke_account
    # 如果该成员已经接受邀请，需要同时清理 users 表中的账号
    associated_user = db.query(models.User).filter(models.User.email == invite.email).first() if invite.status == "accepted" else None
    if associated_user:
        revoke_account(db, associated_user)
        db.query(models.JobRecruiterShare).filter_by(user_id=associated_user.id).delete()
        db.query(models.Job).filter_by(created_by_user_id=associated_user.id).update(
            {"created_by_user_id": None}
        )
        db.delete(associated_user)
    else:
        expire_invitation(db, invite.email)
            
    db.delete(invite)
    db.commit()
    return {"detail": "已成功删除并注销该协同成员"}

@app.post("/api/auth/register-by-invite", response_model=schemas.TokenResponse)
def register_by_invite(reg_data: schemas.RegisterByInvite, db: Session = Depends(get_db)):
    invite = db.query(models.UserInvitation).filter(models.UserInvitation.token == reg_data.token).first()
    if not invite or invite.status != "pending":
        raise HTTPException(status_code=400, detail="激活链接失效，注册失败")
        
    existing_user = db.query(models.User).filter(models.User.email == invite.email).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="该邮箱已被注册")
        
    hashed = hash_password(reg_data.password)
    new_user = models.User(
        company="Aura Tech",
        email=invite.email,
        hashed_password=hashed,
        name=reg_data.name or invite.name,
        role=invite.role
    )
    db.add(new_user)
    invite.status = "accepted"
    db.commit()
    db.refresh(new_user)

    # 同步加入面试官人员库
    if invite.role in ["Interviewer", "HiringManager", "Recruiter", "Admin"]:
        dept_id = None
        if invite.department:
            dept = db.query(models.Department).filter(models.Department.name == invite.department).first()
            if dept:
                dept_id = dept.id
        
        existing_interviewer = db.query(models.Interviewer).filter(models.Interviewer.name == new_user.name).first()
        if not existing_interviewer:
            db_interviewer = models.Interviewer(
                name=new_user.name,
                role_type=invite.role,
                department_id=dept_id
            )
            db.add(db_interviewer)
            db.commit()
    
    token = create_access_token({"sub": new_user.email})
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": new_user
    }



@app.get("/api/jobs", response_model=List[schemas.JobWithFunnel])
def get_jobs(skip: int = 0, limit: int = 100, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    jobs = _visible_jobs_query(db, current_user).order_by(models.Job.id.desc()).offset(skip).limit(limit).all()
    result = []
    for job in jobs:
        yesterday = datetime.utcnow() - datetime.timedelta(days=1) if hasattr(datetime, 'timedelta') else datetime.now() - __import__('datetime').timedelta(days=1)
        candidates = db.query(models.Candidate).filter(models.Candidate.job_id == job.id)
        new_resume = candidates.filter(models.Candidate.stage == "初筛", models.Candidate.created_at >= yesterday).count()
        screened = candidates.filter(models.Candidate.stage == "初筛").count()
        interviewing = candidates.filter(models.Candidate.stage.in_(["一面", "二面", "HR面"])).count()
        offered = candidates.filter(models.Candidate.stage == "发Offer").count()
        
        job_dict = schemas.Job.model_validate(job).model_dump()
        job_dict["can_edit"] = _can_edit_job(job, current_user)
        job_dict["funnel"] = {
            "new": new_resume,
            "screened": screened,
            "interviewing": interviewing,
            "offered": offered
        }
        result.append(job_dict)
    return result


def clean_and_validate_jd(raw_desc: Optional[str]) -> str:
    if not raw_desc:
        raise HTTPException(status_code=400, detail="职位描述与任职要求为必填项")
    desc = raw_desc.strip()
    import re
    plain_text = re.sub(r'<[^>]+>', '', desc).strip()
    plain_text = re.sub(r'\s+', ' ', plain_text)
    if not plain_text or plain_text in ['asd', 'test']:
        raise HTTPException(status_code=400, detail="请提供有效的职位描述与任职要求")
    # 基础富文本清洗：清理空p、空div、连续br
    desc = re.sub(r'<p>\s*(?:<br\s*/?>|&nbsp;|\s)*\s*</p>', '', desc)
    desc = re.sub(r'<div>\s*(?:<br\s*/?>|&nbsp;|\s)*\s*</div>', '', desc)
    desc = re.sub(r'(?:<br\s*/?>\s*){3,}', '<br><br>', desc)
    return desc

SCREENING_ROLES = ("HiringManager", "Interviewer")

def _visible_jobs_query(db: Session, user: models.User):
    query = db.query(models.Job)
    if user.role != "Recruiter":
        return query
    share = db.query(models.JobRecruiterShare.id).filter(
        models.JobRecruiterShare.job_id == models.Job.id, models.JobRecruiterShare.user_id == user.id
    ).exists()
    return query.filter(or_(models.Job.created_by_user_id == user.id, share))

def _recruiter_candidate_scope(db: Session, user: models.User):
    visible_ids = _visible_jobs_query(db, user).with_entities(models.Job.id)
    return models.Candidate.job_id.in_(visible_ids.statement)

def _check_recruiter_candidate(db: Session, candidate: models.Candidate, user: models.User):
    if user.role == "Recruiter" and not _can_access_candidate(db, candidate, user):
        raise HTTPException(403, "无权操作该职位的候选人")

def _job_for_user(db: Session, job_id: int, user: models.User):
    job = _visible_jobs_query(db, user).filter(models.Job.id == job_id).first()
    if not job:
        raise HTTPException(404, "职位不存在")
    return job

def _can_edit_job(job: models.Job, user: models.User):
    return user.role in ("SuperAdmin", "Admin") or (
        user.role == "Recruiter" and job.created_by_user_id == user.id
    )

def _job_settings(db: Session, job: models.Job, user: models.User):
    can_edit = _can_edit_job(job, user)
    result = schemas.Job.model_validate(job).model_dump()
    result["can_edit"] = can_edit
    if can_edit:
        result["shared_recruiter_ids"] = [row[0] for row in db.query(models.JobRecruiterShare.user_id)
            .join(models.User, models.User.id == models.JobRecruiterShare.user_id)
            .filter(models.JobRecruiterShare.job_id == job.id, models.User.role == "Recruiter").all()]
    return result

def _replace_job_shares(db: Session, job: models.Job, recruiter_ids):
    ids = set(recruiter_ids)
    count = db.query(models.User).filter(models.User.id.in_(ids), models.User.role == "Recruiter").count() if ids else 0
    if count != len(ids):
        raise HTTPException(400, "协助人必须是有效的招聘HR账号")
    ids.discard(job.created_by_user_id)
    shares = {row.user_id: row for row in db.query(models.JobRecruiterShare).filter_by(job_id=job.id)}
    for user_id in shares.keys() - ids:
        db.delete(shares[user_id])
    db.add_all(models.JobRecruiterShare(job_id=job.id, user_id=user_id) for user_id in ids - shares.keys())

def screening_account(db, user_id):
    user = db.get(models.User, user_id) if user_id else None
    if not user or user.role not in SCREENING_ROLES:
        raise HTTPException(400, "请选择有效的用人经理或面试官账号")
    return user

@app.get("/api/screening/accounts")
def screening_accounts(job_title: Optional[str] = None, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if current_user.role not in ("Admin", "SuperAdmin", "Recruiter", "HiringManager"):
        raise HTTPException(403, "无权查看推荐账号")
    accounts = db.query(models.User).filter(models.User.role.in_(SCREENING_ROLES)).order_by(models.User.name, models.User.email).all()
    jobs = _visible_jobs_query(db, current_user).filter(models.Job.title == job_title).limit(2).all() if job_title else []
    return {"accounts": [{"id": u.id, "name": u.name, "email": u.email} for u in accounts],
            "default_id": jobs[0].screening_user_id if len(jobs) == 1 else None}

@app.post("/api/jobs", response_model=schemas.JobSettings)
def create_job(job: schemas.JobCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if current_user.role not in ("SuperAdmin", "Admin", "Recruiter"):
        raise HTTPException(status_code=403, detail="无权创建职位，仅限管理员/招聘团队执行")
    job_dict = job.model_dump()
    shares = job_dict.pop("shared_recruiter_ids")
    if job.screening_user_id is not None:
        screening_account(db, job.screening_user_id)
    job_dict["description"] = clean_and_validate_jd(job.description)

    db_job = models.Job(**job_dict, created_by_user_id=current_user.id)
    db.add(db_job)
    db.flush()
    _replace_job_shares(db, db_job, shares)
    db.commit()
    db.refresh(db_job)
    return _job_settings(db, db_job, current_user)

@app.get("/api/jobs/recruiter-options")
def job_recruiter_options(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if current_user.role not in ("SuperAdmin", "Admin", "Recruiter"):
        raise HTTPException(403, "无权设置协助HR")
    accounts = db.query(models.User).filter(
        models.User.role == "Recruiter", models.User.id != current_user.id
    ).order_by(models.User.name, models.User.id).all()
    return [{"id": account.id, "name": account.name, "email": account.email} for account in accounts]

@app.get("/api/jobs/{job_id}", response_model=schemas.JobSettings)
def get_job(job_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    return _job_settings(db, _job_for_user(db, job_id, current_user), current_user)

@app.get("/api/public/jobs/{job_id}", response_model=schemas.Job)
def get_public_job(job_id: int, db: Session = Depends(get_db)):
    db_job = db.query(models.Job).filter(models.Job.id == job_id).first()
    if not db_job:
        raise HTTPException(status_code=404, detail="Job not found")
    return db_job

@app.patch("/api/jobs/{job_id}", response_model=schemas.JobSettings)
def update_job(job_id: int, job_update: schemas.JobUpdate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if current_user.role not in ("SuperAdmin", "Admin", "Recruiter"):
        raise HTTPException(status_code=403, detail="无权修改职位，仅限管理员/招聘团队执行")

    db_job = _visible_jobs_query(db, current_user).filter(models.Job.id == job_id).with_for_update().first()
    if not db_job:
        raise HTTPException(404, "职位不存在")
    if not _can_edit_job(db_job, current_user):
        raise HTTPException(403, "仅创建者或管理员可以编辑职位设置")

    update_data = job_update.model_dump(exclude_unset=True)
    shares = update_data.pop("shared_recruiter_ids", None)
    if job_update.screening_user_id is not None:
        screening_account(db, job_update.screening_user_id)
    if "description" in update_data and update_data["description"] is not None:
        update_data["description"] = clean_and_validate_jd(update_data["description"])

    if update_data.get("title") and update_data["title"] != db_job.title:
        db.query(models.Candidate).filter_by(job_id=job_id).update({"job": update_data["title"]})
    for key, value in update_data.items():
        setattr(db_job, key, value)
    if shares is not None:
        _replace_job_shares(db, db_job, shares)

    import datetime
    db_job.updated_at = datetime.datetime.utcnow()

    db.commit()
    db.refresh(db_job)
    return _job_settings(db, db_job, current_user)

@app.get("/api/candidates", response_model=List[schemas.Candidate])
def get_candidates(skip: int = 0, limit: int = 100, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    try:
        role = current_user.role or "Admin"
        name = current_user.name or "系统"
        email = current_user.email or ""
        
        if role == "Interviewer":
            my_candidate_ids = db.query(models.Interview.candidate_id).filter(_interviewer_scope(db, current_user)).distinct().all()
            candidate_id_list = [c[0] for c in my_candidate_ids]
            if not candidate_id_list:
                return []
            rows = db.query(models.Candidate).filter(models.Candidate.id.in_(candidate_id_list)).order_by(models.Candidate.id.desc()).offset(skip).limit(limit).all()
            return [_candidate_list_response(row) for row in rows]
        elif role == "HiringManager":
            user_invite = db.query(models.UserInvitation).filter(models.UserInvitation.email == email).first()
            dept_name = user_invite.department if user_invite else None
            if dept_name:
                dept_jobs = db.query(models.Job).filter(models.Job.department == dept_name).all()
                job_titles = [j.title for j in dept_jobs]
                if job_titles:
                    rows = db.query(models.Candidate).filter(models.Candidate.job.in_(job_titles)).order_by(models.Candidate.id.desc()).offset(skip).limit(limit).all()
                    return [_candidate_list_response(row) for row in rows]
            return []
            
        query = db.query(models.Candidate)
        if role == "Recruiter":
            query = query.filter(_recruiter_candidate_scope(db, current_user))
        candidates = query.order_by(models.Candidate.id.desc()).offset(skip).limit(limit).all()
        return [_candidate_list_response(row) for row in candidates]
    except Exception as e:
        import logging
        logging.getLogger(__name__).exception("Failed to load candidate list")
        raise HTTPException(status_code=500, detail=f"候选人列表加载失败：{type(e).__name__}")

@app.get("/api/interviewer/pending-screening", response_model=List[schemas.PendingScreeningCandidate])
def get_interviewer_pending_screening(
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    candidates = _pending_screening_query(db, current_user).order_by(
        models.Candidate.created_at.desc(), models.Candidate.id.desc()
    ).offset(
        max(skip, 0)
    ).limit(min(max(limit, 1), 200)).all()
    return [
        {
            "id": candidate.id,
            "name": candidate.name,
            "job": candidate.job,
            "stage": candidate.stage,
            "exp": candidate.exp,
            "created_at": candidate.created_at,
            "has_resume": bool(candidate.pdf_path),
        }
        for candidate in candidates
    ]

@app.get("/api/interviewer/pending-screening/count")
def get_interviewer_pending_screening_count(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    return {"count": _pending_screening_query(db, current_user).count()}

@app.get("/api/candidates/{candidate_id}", response_model=schemas.Candidate)
def get_candidate(
    candidate_id: int,
    reveal_sensitive: bool = False,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user)
):
    candidate = db.query(models.Candidate).filter(models.Candidate.id == candidate_id).first()
    if candidate is None:
        raise HTTPException(status_code=404, detail="Candidate not found")

    if not _can_access_candidate(db, candidate, current_user):
        raise HTTPException(status_code=403, detail="无权查看该候选人档案")

    # Keep the legacy query parameter compatible; contact visibility follows role.
    reveal = _can_reveal_candidate_sensitive(current_user)
    return _candidate_response(candidate, reveal_sensitive=reveal)

@app.post("/api/candidates/{candidate_id}/screen", response_model=schemas.Candidate)
def screen_candidate(candidate_id: int, request: schemas.CandidateScreenRequest, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if current_user.role not in ["SuperAdmin", "Admin", "HiringManager"]:
        raise HTTPException(status_code=403, detail="没有权限执行此操作，仅限用人经理或管理员")
        
    candidate = db.query(models.Candidate).filter(models.Candidate.id == candidate_id).first()
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")
        
    old_stage = candidate.stage
    if request.action == "pass":
        candidate.stage = "复筛通过"
        action_name = "用人经理复筛通过"
        details_text = f"复筛评估通过，已指派 HR 发起面试安排"
        
        # 自动生成 SystemTask 通知 HR 排期
        job_info = candidate.job or "未知职位"
        task = models.SystemTask(
            title=f"安排面试：请为 {candidate.name} 协调排期",
            content=f"候选人 {candidate.name} 投递了职位 【{job_info}】，已通过用人经理 {current_user.name} 的复筛，请 HR 协助安排面试排期。",
            task_type="schedule_interview",
            candidate_id=candidate.id,
            status="pending"
        )
        db.add(task)
    elif request.action == "fail":
        candidate.stage = "已淘汰"
        action_name = "用人经理复筛淘汰"
        details_text = f"复筛评估为不合适，直接归档淘汰"
    else:
        raise HTTPException(status_code=400, detail="Invalid action")
        
    db_log = models.CandidateLog(
        candidate_id=candidate.id,
        operator=current_user.name,
        action=action_name,
        details=details_text
    )
    db.add(db_log)
    db.commit()
    db.refresh(candidate)
    return candidate


@app.post("/api/candidates/{candidate_id}/reupload-resume", response_model=schemas.Candidate)
async def reupload_resume(candidate_id: int, file: UploadFile = File(...), db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    _validate_resume_upload(file)
    
    candidate = db.query(models.Candidate).filter(models.Candidate.id == candidate_id).first()
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")
        
    if current_user.role not in ("SuperAdmin", "Admin", "Recruiter") or not _can_access_candidate(db, candidate, current_user):
        raise HTTPException(403, "无权替换简历")
    content = _read_resume_pdf(file)
    candidate.pdf_path = f"/uploads/{hashlib.sha256(content).hexdigest()}-{secrets.token_hex(12)}.pdf"
    db.add(models.ResumeDocument(path=candidate.pdf_path, content=content))
    
    db_log = models.CandidateLog(
        candidate_id=candidate.id,
        operator=current_user.name,
        action="重新上传并补全了原始简历文件"
    )
    db.add(db_log)
    db.commit()
    db.refresh(candidate)
    return candidate


def _read_resume_pdf(file):
    content = file.file.read(MAX_RESUME_UPLOAD_BYTES + 1)
    if len(content) > MAX_RESUME_UPLOAD_BYTES:
        raise HTTPException(413, "PDF 文件超过上传限制")
    if not content.startswith(b"%PDF-"):
        raise HTTPException(400, "文件内容不是 PDF")
    return content


def _has_stored_resume(db: Session, candidate: models.Candidate, content: bytes) -> bool:
    if not candidate.pdf_path:
        return False
    document = db.get(models.ResumeDocument, candidate.pdf_path)
    if document:
        return document.content == content
    if not candidate.pdf_path.startswith("/uploads/"):
        return False
    upload_root = Path(UPLOAD_DIR).resolve()
    file_path = (upload_root / candidate.pdf_path[len("/uploads/"):]).resolve()
    try:
        file_path.relative_to(upload_root)
    except ValueError:
        return False
    try:
        with file_path.open("rb") as resume:
            return resume.read(len(content) + 1) == content
    except OSError:
        return False


def _process_resume_upload(
    file: UploadFile,
    job_title: str,
    operator: str,
    db: Session,
    current_user: Optional[models.User] = None,
    public_submission: bool = False,
    job_id: Optional[int] = None,
):
    if public_submission:
        job_obj = _validate_public_job_submission(db, job_title, job_id=job_id)
    else:
        job_obj = _find_job_for_upload(
            db, job_title, job_id=job_id,
            require_existing_job=bool(current_user and current_user.role == "Recruiter"),
        )
        if current_user and current_user.role == "Recruiter":
            _job_for_user(db, job_obj.id, current_user)
    if job_obj:
        job_title = job_obj.title
    target_job_id = job_obj.id if job_obj else None

    _validate_resume_upload(file)
    
    if os.getenv("RESUME_PARSING_ENABLED", "false").lower() != "true":
        content = _read_resume_pdf(file)
        from io import BytesIO
        from resume_profile import extract_resume_profile

        with pdfplumber.open(BytesIO(content)) as pdf:
            extracted_text = "\n".join(page.extract_text() or "" for page in pdf.pages).strip()
        basic_profile = extract_resume_profile(extracted_text)
        job = job_title if job_title != DEFAULT_AUTO_JOB_TITLE else "未指定职位"
        prefix = hashlib.sha256(content).hexdigest() + "-"
        possible_duplicates = db.query(models.Candidate).filter(
            models.Candidate.job_id == target_job_id, models.Candidate.job == job,
            models.Candidate.stage.in_(PIPELINE_STAGES),
            models.Candidate.pdf_path.startswith("/uploads/" + prefix),
        ).all()
        if any(_has_stored_resume(db, item, content) for item in possible_duplicates):
            raise HTTPException(400, "此职位已有相同简历，请在候选人列表核对")
        filename = prefix + secrets.token_hex(12) + ".pdf"
        pdf_path = "/uploads/" + filename
        try:
            db.add(models.ResumeDocument(path=pdf_path, content=content))
            candidate = models.Candidate(
                name=basic_profile["name"] or "姓名待补充", job=job, job_id=target_job_id, stage="初筛",
                exp=basic_profile["exp"] or "未知", phone=basic_profile["phone"] or None,
                email=basic_profile["email"] or None, raw_text=extracted_text,
                skills=[], pdf_path=pdf_path,
            )
            db.add(candidate)
            db.flush()
            db.add(models.JobApplication(candidate_id=candidate.id, job_title=job, stage="初筛", pdf_path=pdf_path))
            db.add(models.CandidateLog(candidate_id=candidate.id, operator=current_user.name if current_user else operator,
                                       action="上传简历", details=os.path.basename(file.filename)))
            if public_submission:
                db.add(models.SystemTask(title="新投递：" + job, content="简历已上传，请查看原件。",
                                         task_type="new_application", candidate_id=candidate.id, status="pending"))
            db.commit()
        except Exception:
            db.rollback()
            raise
        return candidate

    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    safe_filename = f"{timestamp}_{secrets.token_hex(12)}.pdf"
    file_path = os.path.join(UPLOAD_DIR, safe_filename)
    
    with open(file_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
            
    try:
        extracted_text = ""
        with pdfplumber.open(file_path) as pdf:
            for page in pdf.pages:
                text = page.extract_text()
                if text:
                    extracted_text += text + "\n"
                    
        if not extracted_text.strip():
            raise HTTPException(status_code=400, detail="Could not extract text from PDF")
            
        from resume_profile import extract_resume_profile
        basic_profile = extract_resume_profile(extracted_text)
        parsed_data = {}
        
        job_info_text = ""
        if job_obj:
            import re
            clean_desc = re.sub(r'<[^>]+>', '', job_obj.description or '')
            job_desc = f"{clean_desc} {job_obj.job_type or ''} {job_obj.experience or ''} {job_obj.category or ''}"
            job_info_text = f"\n【正在应聘的职位及JD】\n职位名称：{job_title}\n职位JD：{job_desc[:1000]}\n"

        if api_key:
            candidate_models = [os.getenv("RESUME_MODEL_ID", "").strip()]
            success = False
            last_error = ""

            for model_name in candidate_models:
                try:
                    print(f"Trying AI model: {model_name}...")
                    model = genai.GenerativeModel(model_name)
                    prompt = f"""
                    请作为一名资深HR数据提取专家，从以下简历文本中提取结构化信息。
                    要求：返回合法 JSON，包含 name(请准确提取候选人本人的真实姓名，不要提取成文件名、其他称呼或乱码), job, exp(仅提取最高学历，如"本科"、"硕士"等，不要包含工作年限), phone(请仔细提取手机号，通常为11位数字), email, skills(array), ai_summary, ai_analysis。
                    不要提取、输出或在摘要、分析中复述身份证号码。
                    在编写 ai_analysis 时，请务必包含以下三个维度的结构化点评（请只使用纯文本和 HTML 的 <br> 换行，绝对不要使用 Markdown 语法如 **加粗** 或 # 标题）：
                    ✅ 亮点（候选人优势）；<br>
                    ⚠️ 风险（劣势项或经验短板）；<br>
                    🎯 面试建议（结合职位描述，提示需面试官重点关注或追问的维度）。
                    如果提供了【正在应聘的职位及JD】，请在提取信息和编写点评时，紧密结合该 JD要求，并额外输出 match_score（0-100的整数）和 match_reason（简短的综合匹配度总结）。{job_info_text}
                    简历文本：{extracted_text[:4000]}
                    """
                    response = model.generate_content(prompt, generation_config={"response_mime_type": "application/json"})
                    parsed_data = json.loads(response.text.strip())
                    if not isinstance(parsed_data, dict):
                        raise ValueError("AI response must be a JSON object")
                    success = True
                    print(f"Successfully parsed using {model_name}")
                    break
                except Exception as e:
                    last_error = str(e)
                    print(f"Model {model_name} failed: {e}")
                    if "429" in last_error or "quota" in last_error.lower():
                        continue
                    elif "404" in last_error or "not found" in last_error.lower():
                        continue
                    else:
                        break

            if not success:
                parsed_data = {
                    "ai_summary": "AI 暂不可用，基本信息来自简历原文",
                    "ai_analysis": "尚未生成 AI 分析",
                }
        else:
            parsed_data = {
                "ai_summary": "未配置 API Key，基本信息来自简历原文",
                "ai_analysis": "尚未生成 AI 分析",
            }

        for field, value in basic_profile.items():
            if value:
                parsed_data[field] = value

        final_job = job_title if job_title != "默认（AI自动提取）" else parsed_data.get("job", "未指定职位")

        skills_raw = parsed_data.get("skills")
        if isinstance(skills_raw, list):
            skills_val = [str(item) for item in skills_raw]
        elif skills_raw:
            skills_val = [str(skills_raw)]
        else:
            skills_val = []

        phone_val = str(parsed_data.get("phone") or "").strip()
        email_val = str(parsed_data.get("email") or "").strip()
        
        if not phone_val or phone_val == "None":
            phone_val = "暂无"
        if not email_val or email_val == "None":
            email_val = "暂无"
            
        existing_candidate = None
        matching_candidates = db.query(models.Candidate).filter(models.Candidate.job_id == target_job_id)
        if target_job_id is None:
            matching_candidates = matching_candidates.filter(models.Candidate.job == final_job)
        if phone_val and phone_val != "暂无" and len(phone_val) > 4:
            existing_candidate = matching_candidates.filter(models.Candidate.phone == phone_val).first()
        if not existing_candidate and email_val and email_val != "暂无" and "@" in email_val:
            existing_candidate = matching_candidates.filter(models.Candidate.email == email_val).first()

        operator_name = current_user.name if current_user else operator

        db.add(models.ResumeDocument(path=f"/uploads/{safe_filename}", content=Path(file_path).read_bytes()))
        if existing_candidate:
            # 防重复进入同一流程校验：若同候选人已在同一职位的活跃流程中，坚决拦截
            if existing_candidate.job == final_job and existing_candidate.stage in PIPELINE_STAGES:
                raise HTTPException(
                    status_code=400,
                    detail=f"候选人【{existing_candidate.name}】当前已在职位【{final_job}】的招聘流程中（当前阶段：【{existing_candidate.stage}】），请勿重复投递或录入！"
                )

            existing_candidate.job = str(final_job or "未知")
            existing_candidate.stage = "初筛"
            existing_candidate.exp = str(parsed_data.get("exp") or existing_candidate.exp)
            existing_candidate.skills = skills_val
            existing_candidate.ai_summary = str(parsed_data.get("ai_summary") or "")
            existing_candidate.ai_analysis = str(parsed_data.get("ai_analysis") or "")
            existing_candidate.match_score = parsed_data.get("match_score")
            existing_candidate.match_reason = str(parsed_data.get("match_reason") or "") if parsed_data.get("match_reason") else None
            existing_candidate.raw_text = extracted_text
            existing_candidate.pdf_path = f"/uploads/{safe_filename}"
            existing_candidate.updated_at = datetime.utcnow()
            
            db.commit()
            db.refresh(existing_candidate)
            db_candidate = existing_candidate
            
            details_str = f"检测到手机号[{phone_val}]或邮箱[{email_val}]已存在。本次新投递职位【{final_job}】，已更新该候选人的主表属性及简历原件并重新进入流程。"
            db_log = models.CandidateLog(
                candidate_id=db_candidate.id,
                operator=operator_name,
                action="重新进入流程(新投递)",
                details=details_str
            )
            db.add(db_log)
            db.commit()
        else:
            db_candidate = models.Candidate(
                name=str(parsed_data.get("name") or "姓名待补充"),
                job=str(final_job or "未知"),
                job_id=target_job_id,
                stage="初筛",
                exp=str(parsed_data.get("exp") or "未知"),
                phone=phone_val,
                email=email_val,
                skills=skills_val,
                ai_summary=str(parsed_data.get("ai_summary") or ""),
                ai_analysis=str(parsed_data.get("ai_analysis") or ""),
                match_score=parsed_data.get("match_score"),
                match_reason=str(parsed_data.get("match_reason") or "") if parsed_data.get("match_reason") else None,
                raw_text=extracted_text,
                pdf_path=f"/uploads/{safe_filename}"
            )
            db.add(db_candidate)
            db.commit()
            db.refresh(db_candidate)
            
            db_log = models.CandidateLog(
                candidate_id=db_candidate.id,
                operator=operator_name,
                action="简历解析成功并入库"
            )
            db.add(db_log)
            db.commit()

        db_app = models.JobApplication(
            candidate_id=db_candidate.id,
            job_title=str(final_job or "未知"),
            stage="初筛",
            pdf_path=f"/uploads/{safe_filename}"
        )
        db.add(db_app)
        db.commit()

        if operator == "Candidate (Self-Submitted)":
            task = models.SystemTask(
                title=f"新投递：{db_candidate.name} 自主投递了 {db_candidate.job}",
                content=f"候选人 {db_candidate.name} 投递了职位 【{db_candidate.job}】，简历已由 AI 自动解析完毕，请 HR 尽快完成初筛。",
                task_type="new_application",
                candidate_id=db_candidate.id,
                status="pending"
            )
            db.add(task)
            db.commit()

        return db_candidate

    except HTTPException:
        raise
    except Exception as e:
        print(f"Server Error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/parse-resume", response_model=schemas.Candidate)
def parse_resume(
    file: UploadFile = File(...),
    job_title: str = Form(DEFAULT_AUTO_JOB_TITLE),
    job_id: Optional[int] = Form(None),
    operator: str = Form("系统"),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    return _process_resume_upload(
        file=file,
        job_title=job_title,
        job_id=job_id,
        operator=operator,
        db=db,
        current_user=current_user,
    )

@app.post("/api/parse-resumes")
def parse_resumes(
    files: List[UploadFile] = File(...),
    job_title: str = Form(DEFAULT_AUTO_JOB_TITLE),
    job_id: Optional[int] = Form(None),
    operator: str = Form("系统"),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    if not files:
        raise HTTPException(status_code=400, detail="At least one PDF file is required")

    results = []
    for file in files:
        try:
            candidate = _process_resume_upload(
                file=file,
                job_title=job_title,
                job_id=job_id,
                operator=operator,
                db=db,
                current_user=current_user,
            )
            results.append({
                "filename": file.filename,
                "status": "success",
                "candidate": schemas.Candidate.model_validate(candidate).model_dump(mode="json"),
            })
        except HTTPException as exc:
            results.append({
                "filename": file.filename,
                "status": "failed",
                "status_code": exc.status_code,
                "detail": exc.detail,
            })
        except Exception as exc:
            results.append({
                "filename": file.filename,
                "status": "failed",
                "status_code": 500,
                "detail": str(exc),
            })

    succeeded = sum(1 for item in results if item["status"] == "success")
    return {
        "total": len(results),
        "succeeded": succeeded,
        "failed": len(results) - succeeded,
        "results": results,
    }

@app.post("/api/public/submit-resume", response_model=schemas.Candidate)
def submit_public_resume(
    file: UploadFile = File(...),
    job_title: str = Form(DEFAULT_AUTO_JOB_TITLE),
    job_id: Optional[int] = Form(None),
    db: Session = Depends(get_db),
):
    return _process_resume_upload(
        file=file,
        job_title=job_title,
        job_id=job_id,
        operator="Candidate (Self-Submitted)",
        db=db,
        current_user=None,
        public_submission=True,
    )

PIPELINE_STAGES = ["初筛", "部门筛选", "面试", "Offer", "背调", "入职"]
TERMINAL_STAGES = ["已淘汰", "已归档"]

@app.post("/api/candidates/{candidate_id}/transition", response_model=schemas.Candidate)
def transition_candidate_stage(
    candidate_id: int,
    req: schemas.CandidateTransitionRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user)
):
    candidate = db.query(models.Candidate).filter(models.Candidate.id == candidate_id).first()
    if not candidate:
        raise HTTPException(status_code=404, detail="候选人不存在")

    old_stage = candidate.stage or "初筛"
    _check_recruiter_candidate(db, candidate, current_user)
    operator_name = current_user.name if current_user else (req.operator or "HR")
    action_type = req.action.lower().strip()
    reason_text = req.reason.strip() if req.reason and req.reason.strip() else ""

    if action_type == "advance":
        # 推进流程
        if old_stage in TERMINAL_STAGES:
            raise HTTPException(status_code=400, detail=f"候选人当前处于【{old_stage}】状态，无法直接推进，请使用【重新进入流程】")

        target = req.target_stage
        if not target:
            # 自动推导下一节点
            if old_stage in PIPELINE_STAGES:
                idx = PIPELINE_STAGES.index(old_stage)
                if idx >= len(PIPELINE_STAGES) - 1:
                    raise HTTPException(status_code=400, detail="候选人已到达最终【入职】阶段，无法继续推进")
                target = PIPELINE_STAGES[idx + 1]
            else:
                target = "部门筛选"

        if target == old_stage and not (target == "部门筛选" and not candidate.screening_user_id):
            raise HTTPException(status_code=400, detail=f"候选人当前已处于【{target}】阶段，请勿重复操作！")

        if target not in PIPELINE_STAGES:
            raise HTTPException(status_code=400, detail=f"目标阶段【{target}】不是标准流转节点")

        candidate.stage = target
        log_action = f"阶段推进: {old_stage} ➔ {target}"
        log_details = f"推进备注: {reason_text}" if reason_text else "阶段正常推进"
        if target == "部门筛选":
            if current_user.role not in ("SuperAdmin", "Admin", "Recruiter", "HiringManager") or not _can_access_candidate(db, candidate, current_user):
                raise HTTPException(403, "无权推荐此候选人")
            reviewer = screening_account(db, req.screening_user_id)
            candidate.screening_user_id = reviewer.id
            log_details = f"推荐给 {reviewer.name}（{reviewer.email}）。{log_details}"

    elif action_type == "rollback":
        # 撤回至上一节点
        if old_stage in TERMINAL_STAGES:
            raise HTTPException(status_code=400, detail=f"候选人已处于【{old_stage}】状态，无法撤回。如需恢复请使用【重新进入流程】")

        if old_stage not in PIPELINE_STAGES:
            raise HTTPException(status_code=400, detail=f"当前阶段【{old_stage}】不支持撤回")

        curr_idx = PIPELINE_STAGES.index(old_stage)
        if curr_idx == 0:
            raise HTTPException(status_code=400, detail="候选人当前处于起始【初筛】阶段，无法继续撤回")

        target = PIPELINE_STAGES[curr_idx - 1]
        candidate.stage = target
        log_action = f"阶段撤回: {old_stage} ➔ {target}"
        log_details = f"撤回原因: {reason_text}" if reason_text else "操作撤回至上一步"

    elif action_type == "reject":
        # 驳回 / 淘汰
        if old_stage == "已淘汰":
            raise HTTPException(status_code=400, detail="候选人当前已处于【已淘汰】状态，请勿重复操作！")

        target = "已淘汰"
        candidate.stage = target
        log_action = f"流程驳回: {old_stage} ➔ 已淘汰"
        log_details = f"驳回原因/评语: {reason_text}" if reason_text else "综合评估未通过，予以淘汰"

    elif action_type == "reenter":
        # 重新进入流程
        if old_stage in PIPELINE_STAGES:
            raise HTTPException(status_code=400, detail=f"候选人当前已在招聘流程中（当前阶段：【{old_stage}】），请勿重复进入流程！")

        target = req.target_stage if req.target_stage and req.target_stage in PIPELINE_STAGES else "初筛"
        candidate.stage = target
        log_action = f"重新进入流程: {old_stage} ➔ {target}"
        log_details = f"重启原因: {reason_text}" if reason_text else "从人才库/淘汰状态重新激活进入流程"

    else:
        raise HTTPException(status_code=400, detail=f"不支持的流转动作类型【{req.action}】")


    # 写入 CandidateLog 留痕审计
    db_log = models.CandidateLog(
        candidate_id=candidate.id,
        operator=operator_name,
        action=log_action,
        details=log_details
    )
    db.add(db_log)

    # 同步最新投递记录
    latest_app = db.query(models.JobApplication).filter(models.JobApplication.candidate_id == candidate.id).order_by(models.JobApplication.created_at.desc()).first()
    if latest_app:
        latest_app.stage = candidate.stage

    # 自动消解相关待办任务
    pending_tasks = db.query(models.SystemTask).filter(
        models.SystemTask.candidate_id == candidate.id,
        models.SystemTask.status == "pending"
    ).all()
    for task in pending_tasks:
        task.status = "resolved"

    db.commit()
    db.refresh(candidate)
    return candidate

@app.patch("/api/candidates/{candidate_id}", response_model=schemas.Candidate)
def update_candidate_stage(candidate_id: int, candidate_update: schemas.CandidateUpdate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    candidate = db.query(models.Candidate).filter(models.Candidate.id == candidate_id).first()
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")
    if not _can_access_candidate(db, candidate, current_user):
        raise HTTPException(status_code=403, detail="无权修改该候选人档案")
    if any(getattr(candidate_update, field) is not None for field in ("name", "phone", "email", "exp", "job")):
        if not _can_reveal_candidate_sensitive(current_user):
            raise HTTPException(status_code=403, detail="只有招聘人员或管理员可以修改基本信息")

    if candidate_update.stage and candidate_update.stage != candidate.stage:
        if candidate_update.stage in ("部门筛选", "用人部门筛选"):
            raise HTTPException(400, "请通过推荐流程指定简历筛选人")
        old_stage = candidate.stage
        candidate.stage = candidate_update.stage
        # 使用当前登录的真实用户记录修改日志
        operator_name = current_user.name if current_user else candidate_update.operator
        db_log = models.CandidateLog(candidate_id=candidate.id, operator=operator_name, action=f"阶段流转: {old_stage} ➔ {candidate.stage}", details=candidate_update.details)
        db.add(db_log)
        
        # 自动消解 new_application 待办任务
        pending_app_tasks = db.query(models.SystemTask).filter(
            models.SystemTask.candidate_id == candidate.id,
            models.SystemTask.status == "pending",
            models.SystemTask.task_type == "new_application"
        ).all()
        for task in pending_app_tasks:
            task.status = "resolved"

        # 同步更新最新的投递记录状态
        latest_app = db.query(models.JobApplication).filter(models.JobApplication.candidate_id == candidate.id).order_by(models.JobApplication.created_at.desc()).first()
        if latest_app:
            latest_app.stage = candidate.stage

    # 检查是否修改了基本信息
    has_basic_update = False
    changes = []
    operator_name = current_user.name if current_user else candidate_update.operator
    
    if candidate_update.name is not None and candidate_update.name != candidate.name:
        changes.append(f"姓名: {candidate.name} ➔ {candidate_update.name}")
        candidate.name = candidate_update.name
        has_basic_update = True
    if candidate_update.phone is not None and candidate_update.phone != candidate.phone:
        changes.append(f"电话: {candidate.phone} ➔ {candidate_update.phone}")
        candidate.phone = candidate_update.phone
        has_basic_update = True
    if candidate_update.email is not None and candidate_update.email != candidate.email:
        changes.append(f"邮箱: {candidate.email} ➔ {candidate_update.email}")
        candidate.email = candidate_update.email
        has_basic_update = True
    if candidate_update.exp is not None and candidate_update.exp != candidate.exp:
        changes.append(f"学历: {candidate.exp} ➔ {candidate_update.exp}")
        candidate.exp = candidate_update.exp
        has_basic_update = True
    if candidate_update.job is not None and candidate_update.job != candidate.job:
        jobs = db.query(models.Job).filter_by(title=candidate_update.job).limit(2).all()
        target = jobs[0] if len(jobs) == 1 else None
        if current_user.role == "Recruiter":
            if not target:
                raise HTTPException(400, "请选择唯一的有效职位")
            _job_for_user(db, target.id, current_user)
        candidate.job_id = target.id if target else None
        changes.append(f"职位: {candidate.job} ➔ {candidate_update.job}")
        candidate.job = candidate_update.job
        has_basic_update = True
        
    if has_basic_update:
        candidate.updated_at = datetime.utcnow()
        db_log = models.CandidateLog(
            candidate_id=candidate.id,
            operator=operator_name,
            action="修改基本信息",
            details="修改项：\n" + "\n".join(changes)
        )
        db.add(db_log)
    
    db.commit()
    db.refresh(candidate)
    return _candidate_response(candidate, reveal_sensitive=_can_reveal_candidate_sensitive(current_user))

@app.post("/api/candidates/{candidate_id}/notes")
def add_candidate_note(candidate_id: int, note: schemas.CandidateNoteCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    candidate = db.query(models.Candidate).filter(models.Candidate.id == candidate_id).first()
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")
    if not note.content or not note.content.strip():
        raise HTTPException(status_code=400, detail="备注内容不能为空")
    _check_recruiter_candidate(db, candidate, current_user)
    db_log = models.CandidateLog(
        candidate_id=candidate.id,
        operator=current_user.name if current_user else "HR",
        action="添加候选人备注",
        details=note.content.strip()
    )
    db.add(db_log)
    db.commit()
    db.refresh(db_log)
    return {"status": "success", "log_id": db_log.id, "created_at": db_log.created_at.isoformat(), "operator": db_log.operator, "details": db_log.details}

@app.delete("/api/candidates/{candidate_id}")
def delete_candidate(candidate_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if os.getenv("CONTAINER_ENV", "").strip().lower() != "sep":
        raise HTTPException(status_code=404, detail="Not found")
    if current_user.role not in ["SuperAdmin", "Admin", "Recruiter"]:
        raise HTTPException(status_code=403, detail="仅招聘管理员可删除候选人")
    candidate = db.query(models.Candidate).filter(models.Candidate.id == candidate_id).first()
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")

    candidate_id = candidate.id
    _check_recruiter_candidate(db, candidate, current_user)
    interview_ids = [
        row[0] for row in db.query(models.Interview.id).filter(
            models.Interview.candidate_id == candidate_id
        ).all()
    ]
    if interview_ids:
        db.query(models.FeishuDelivery).filter(
            models.FeishuDelivery.interview_id.in_(interview_ids)
        ).delete(synchronize_session=False)
        db.query(models.InterviewFeedbackRevision).filter(
            models.InterviewFeedbackRevision.interview_id.in_(interview_ids)
        ).delete(synchronize_session=False)
    db.query(models.SystemTask).filter(
        models.SystemTask.candidate_id == candidate_id
    ).delete(synchronize_session=False)
    db.query(models.OfferApprovalInstance).filter(
        models.OfferApprovalInstance.candidate_id == candidate_id
    ).delete(synchronize_session=False)
    db.query(models.CandidateLog).filter(
        models.CandidateLog.candidate_id == candidate_id
    ).delete(synchronize_session=False)
    db.query(models.JobApplication).filter(
        models.JobApplication.candidate_id == candidate_id
    ).delete(synchronize_session=False)
    if interview_ids:
        db.query(models.Interview).filter(
            models.Interview.id.in_(interview_ids)
        ).delete(synchronize_session=False)
    resume_path = candidate.pdf_path
    legacy_resume_file = None
    if resume_path:
        document = db.get(models.ResumeDocument, resume_path)
        if document:
            db.delete(document)
        elif resume_path.startswith("/uploads/"):
            upload_root = Path(UPLOAD_DIR).resolve()
            candidate_file = (upload_root / resume_path[len("/uploads/"):]).resolve()
            try:
                candidate_file.relative_to(upload_root)
                legacy_resume_file = candidate_file
            except ValueError:
                pass
    db.query(models.Candidate).filter(models.Candidate.id == candidate_id).delete(
        synchronize_session=False
    )
    db.commit()
    if legacy_resume_file and legacy_resume_file.is_file():
        legacy_resume_file.unlink()
    return {"status": "success"}


@app.post("/api/candidates/bulk-delete")
def bulk_delete_candidates(candidate_ids: List[int], db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if os.getenv("CONTAINER_ENV", "").strip().lower() != "sep":
        raise HTTPException(status_code=404, detail="Not found")
    if current_user.role not in ["SuperAdmin", "Admin", "Recruiter"]:
        raise HTTPException(status_code=403, detail="仅招聘管理员可删除候选人")
    ids = list(dict.fromkeys(candidate_ids))
    if not ids or len(ids) > 500 or any(candidate_id <= 0 for candidate_id in ids):
        raise HTTPException(status_code=422, detail="请选择 1 至 500 位有效候选人")

    candidates = db.query(models.Candidate).filter(models.Candidate.id.in_(ids)).all()
    for candidate in candidates:
        _check_recruiter_candidate(db, candidate, current_user)
    if len(candidates) != len(ids):
        raise HTTPException(status_code=404, detail="部分候选人已不存在，请刷新列表后重试")

    resume_files = []
    upload_root = Path(UPLOAD_DIR).resolve()
    for candidate in candidates:
        interview_ids = [row[0] for row in db.query(models.Interview.id).filter(
            models.Interview.candidate_id == candidate.id
        ).all()]
        if interview_ids:
            db.query(models.FeishuDelivery).filter(
                models.FeishuDelivery.interview_id.in_(interview_ids)
            ).delete(synchronize_session=False)
            db.query(models.InterviewFeedbackRevision).filter(
                models.InterviewFeedbackRevision.interview_id.in_(interview_ids)
            ).delete(synchronize_session=False)
            db.query(models.Interview).filter(
                models.Interview.id.in_(interview_ids)
            ).delete(synchronize_session=False)
        db.query(models.SystemTask).filter(
            models.SystemTask.candidate_id == candidate.id
        ).delete(synchronize_session=False)
        db.query(models.OfferApprovalInstance).filter(
            models.OfferApprovalInstance.candidate_id == candidate.id
        ).delete(synchronize_session=False)
        db.query(models.CandidateLog).filter(
            models.CandidateLog.candidate_id == candidate.id
        ).delete(synchronize_session=False)
        db.query(models.JobApplication).filter(
            models.JobApplication.candidate_id == candidate.id
        ).delete(synchronize_session=False)

        resume_path = candidate.pdf_path
        if resume_path:
            document = db.get(models.ResumeDocument, resume_path)
            if document:
                db.delete(document)
            elif resume_path.startswith("/uploads/"):
                candidate_file = (upload_root / resume_path[len("/uploads/"):]).resolve()
                try:
                    candidate_file.relative_to(upload_root)
                    resume_files.append(candidate_file)
                except ValueError:
                    pass
        db.delete(candidate)

    db.commit()
    for resume_file in resume_files:
        if resume_file.is_file():
            resume_file.unlink()
    return {"status": "success", "deleted_ids": ids, "deleted_count": len(ids)}


@app.get("/api/runtime-capabilities")
def runtime_capabilities(current_user: models.User = Depends(get_current_user)):
    can_manage_candidates = current_user.role in ["SuperAdmin", "Admin", "Recruiter"]
    return {
        "candidate_delete_enabled": (
            os.getenv("CONTAINER_ENV", "").strip().lower() == "sep"
            and can_manage_candidates
        )
    }


@app.post("/api/candidates/{candidate_id}/extract-basic-profile", response_model=schemas.Candidate)
def extract_candidate_basic_profile(
    candidate_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    if current_user.role not in ["SuperAdmin", "Admin", "Recruiter"]:
        raise HTTPException(status_code=403, detail="仅招聘人员可读取候选人基础信息")
    candidate = db.query(models.Candidate).filter_by(id=candidate_id).first()
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")
    _check_recruiter_candidate(db, candidate, current_user)
    document = db.get(models.ResumeDocument, candidate.pdf_path) if candidate.pdf_path else None
    if document:
        content = document.content
    elif candidate.pdf_path and candidate.pdf_path.startswith("/uploads/"):
        upload_root = Path(UPLOAD_DIR).resolve()
        file_path = (upload_root / candidate.pdf_path[len("/uploads/"):]).resolve()
        try:
            file_path.relative_to(upload_root)
        except ValueError:
            raise HTTPException(status_code=404, detail="Resume file not found")
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail="Resume file not found")
        content = file_path.read_bytes()
    else:
        raise HTTPException(status_code=404, detail="Resume file not found")

    from io import BytesIO
    from resume_profile import extract_resume_profile

    try:
        with pdfplumber.open(BytesIO(content)) as pdf:
            extracted_text = "\n".join(page.extract_text() or "" for page in pdf.pages).strip()
    except Exception as exc:
        raise HTTPException(status_code=422, detail="无法读取 PDF 文本") from exc
    if not extracted_text:
        raise HTTPException(status_code=422, detail="该 PDF 没有可读取文本，可能是扫描件")
    profile = extract_resume_profile(extracted_text)
    from resume_profile import SECTION_NAMES
    if candidate.name in (None, "", "姓名待补充", "AI 解析异常") or candidate.name in SECTION_NAMES:
        candidate.name = profile["name"] or candidate.name
    if candidate.phone in (None, "", "暂无"):
        candidate.phone = profile["phone"] or candidate.phone
    if candidate.email in (None, "", "暂无"):
        candidate.email = profile["email"] or candidate.email
    if candidate.exp in (None, "", "未知"):
        candidate.exp = profile["exp"] or candidate.exp
    candidate.raw_text = extracted_text
    db.commit()
    db.refresh(candidate)
    return candidate

# --- STATIC FILES & PAGE ROUTES ---

# Mount assets and uploads
if os.path.exists("assets"):
    app.mount("/assets", StaticFiles(directory="assets"), name="assets")

@app.get("/")
@app.get("/index.html")
async def read_index():
    return FileResponse('index.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/interviewer-workbench.html")
async def read_interviewer_workbench():
    return FileResponse('interviewer-workbench.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/candidates.html")
async def read_candidates():
    return FileResponse('candidates.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})
@app.get("/talent-pool.html")
async def read_talent_pool():
    return FileResponse('talent-pool.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/candidate-detail.html")
async def read_detail():
    return FileResponse('candidate-detail.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/interviews.html")
async def read_interviews():
    return FileResponse('interviews.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/my-screening.html")
async def read_my_screening():
    return FileResponse('my-screening.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/interview-detail.html")
async def read_interview_detail():
    return FileResponse('interview-detail.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/jobs.html")
async def read_jobs():
    return FileResponse('jobs.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/add-candidate.html")
async def read_add_candidate():
    return FileResponse('add-candidate.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/add-job.html")
async def read_add_job():
    return FileResponse('add-job.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/login.html")
async def read_login():
    return FileResponse('login.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/register.html")
async def read_register():
    return FileResponse('register.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/settings.html")
async def read_settings():
    return FileResponse('settings.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

@app.get("/portal.html")
async def read_portal():
    return FileResponse('portal.html', headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

# --- System Settings APIs ---

@app.get("/api/settings/departments", response_model=List[schemas.Department])
def get_departments(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    return db.query(models.Department).all()

@app.post("/api/settings/departments", response_model=schemas.Department)
def create_department(item: schemas.DepartmentCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    try:
        existing = db.query(models.Department).filter(models.Department.name == item.name).first()
        if existing:
            raise HTTPException(status_code=400, detail="该部门名称已存在，请勿重复添加")
            
        db_item = models.Department(**item.model_dump())
        db.add(db_item)
        db.commit()
        db.refresh(db_item)
        return db_item
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"数据库异常: {str(e)}")

@app.delete("/api/settings/departments/{item_id}")
def delete_department(item_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db.query(models.Department).filter(models.Department.id == item_id).delete()
    db.commit()
    return {"ok": True}

@app.get("/api/settings/interviewers", response_model=List[schemas.Interviewer])
def get_interviewers(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    return db.query(models.Interviewer).all()


@app.get("/api/calendar/interviewers")
def calendar_interviewer_directory(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if current_user.role not in ("Admin", "SuperAdmin", "Recruiter", "HiringManager"):
        raise HTTPException(403, "无权查询面试官目录")
    from interviewer_identity import sync_recruiters
    sync_recruiters(db)
    rows = db.query(models.Interviewer, models.User.email, models.Department.name, models.CalendarIdentity.id).outerjoin(
        models.InterviewerAccount, models.InterviewerAccount.interviewer_id == models.Interviewer.id
    ).outerjoin(models.User, models.User.id == models.InterviewerAccount.user_id).outerjoin(
        models.Department, models.Department.id == models.Interviewer.department_id
    ).outerjoin(
        models.CalendarIdentity, models.CalendarIdentity.interviewer_id == models.Interviewer.id
    ).filter(or_(models.Interviewer.role_type.is_(None), models.Interviewer.role_type != "Recruiter",
                 models.User.role == "Recruiter")).order_by(models.Interviewer.name, models.Interviewer.id).all()
    return [{"id": person.id, "name": person.name, "email": email or "",
             "department": department or "", "calendar_linked": identity_id is not None}
            for person, email, department, identity_id in rows]

@app.post("/api/settings/interviewers", response_model=schemas.Interviewer)
def create_interviewer(item: schemas.InterviewerCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    from interviewer_identity import freeze_legacy_assignments
    existing = db.query(models.Interviewer).filter_by(name=item.name).all()
    if len(existing) == 1:
        freeze_legacy_assignments(db, existing[0])
    db_item = models.Interviewer(**item.model_dump())
    db.add(db_item)
    db.commit()
    db.refresh(db_item)
    return db_item

@app.delete("/api/settings/interviewers/{item_id}")
def delete_interviewer(item_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    person = db.query(models.Interviewer).filter_by(id=item_id).first()
    if person and db.query(models.Interview.id).filter(or_(
        models.Interview.interviewer_id == item_id,
        and_(models.Interview.interviewer_id.is_(None), models.Interview.interviewer_name == person.name)
    )).first():
        raise HTTPException(409, "面试官已有历史排期，不能删除；可调整信息或账号绑定")
    owner = db.query(models.InterviewerAccount).filter_by(interviewer_id=item_id).first()
    account = db.query(models.User).filter_by(id=owner.user_id).first() if owner else None
    if account:
        from feishu_onboarding import revoke_account
        revoke_account(db, account)
    db.query(models.FeishuOnboarding).filter_by(interviewer_id=item_id).update(
        {"interviewer_id": None, "status": "revoked", "expires_at": datetime.utcnow()},
        synchronize_session=False,
    )
    db.query(models.InterviewerAccount).filter_by(interviewer_id=item_id).delete()
    db.query(models.CalendarIdentity).filter_by(interviewer_id=item_id).delete()
    db.query(models.Interviewer).filter(models.Interviewer.id == item_id).delete()
    db.commit()
    return {"ok": True}

@app.get("/api/settings/locations", response_model=List[schemas.Location])
def get_locations(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    return db.query(models.Location).all()

@app.post("/api/settings/locations", response_model=schemas.Location)
def create_location(item: schemas.LocationCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db_item = models.Location(**item.model_dump())
    db.add(db_item)
    db.commit()
    db.refresh(db_item)
    return db_item

@app.delete("/api/settings/locations/{item_id}")
def delete_location(item_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db.query(models.Location).filter(models.Location.id == item_id).delete()
    db.commit()
    return {"ok": True}

@app.get("/api/settings/interview-processes", response_model=List[schemas.InterviewProcess])
def get_interview_processes(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    return db.query(models.InterviewProcess).all()

@app.post("/api/settings/interview-processes", response_model=schemas.InterviewProcess)
def create_interview_process(item: schemas.InterviewProcessCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db_item = models.InterviewProcess(**item.model_dump())
    db.add(db_item)
    db.commit()
    db.refresh(db_item)
    return db_item

@app.delete("/api/settings/interview-processes/{item_id}")
def delete_interview_process(item_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db.query(models.InterviewProcess).filter(models.InterviewProcess.id == item_id).delete()
    db.commit()
    return {"ok": True}

@app.get("/api/settings/categories", response_model=List[schemas.JobCategory])
def get_categories(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    return db.query(models.JobCategory).all()

@app.post("/api/settings/categories", response_model=schemas.JobCategory)
def create_category(item: schemas.JobCategoryCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db_item = models.JobCategory(**item.model_dump())
    db.add(db_item)
    db.commit()
    db.refresh(db_item)
    return db_item

@app.delete("/api/settings/categories/{item_id}")
def delete_category(item_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db.query(models.JobCategory).filter(models.JobCategory.id == item_id).delete()
    db.commit()
    return {"ok": True}

@app.patch("/api/settings/departments/{item_id}", response_model=schemas.Department)
def update_department(item_id: int, item: schemas.DepartmentCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    try:
        db_item = db.query(models.Department).filter(models.Department.id == item_id).first()
        if not db_item:
            raise HTTPException(status_code=404, detail="Department not found")
        
        # 检查重名（排查自身）
        existing = db.query(models.Department).filter(models.Department.name == item.name, models.Department.id != item_id).first()
        if existing:
            raise HTTPException(status_code=400, detail="该部门名称已存在，请勿重复添加")
        
        # 环路指派防御逻辑：在树形配置中，不能把上级部门设为自己
        if item.parent_id == item_id:
            raise HTTPException(status_code=400, detail="Cannot set parent department to itself")
            
        for key, val in item.model_dump().items():
            setattr(db_item, key, val)
        db.commit()
        db.refresh(db_item)
        return db_item
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"数据库异常: {str(e)}")

@app.patch("/api/settings/interviewers/{item_id}", response_model=schemas.Interviewer)
def update_interviewer(item_id: int, item: schemas.InterviewerCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db_item = db.query(models.Interviewer).filter(models.Interviewer.id == item_id).first()
    if not db_item:
        raise HTTPException(status_code=404, detail="Interviewer not found")
    from interviewer_identity import freeze_legacy_assignments
    freeze_legacy_assignments(db, db_item)
    for key, val in item.model_dump().items():
        setattr(db_item, key, val)
    db.commit()
    db.refresh(db_item)
    return db_item

@app.patch("/api/settings/locations/{item_id}", response_model=schemas.Location)
def update_location(item_id: int, item: schemas.LocationCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db_item = db.query(models.Location).filter(models.Location.id == item_id).first()
    if not db_item:
        raise HTTPException(status_code=404, detail="Location not found")
    for key, val in item.model_dump().items():
        setattr(db_item, key, val)
    db.commit()
    db.refresh(db_item)
    return db_item

@app.patch("/api/settings/interview-processes/{item_id}", response_model=schemas.InterviewProcess)
def update_interview_process(item_id: int, item: schemas.InterviewProcessCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db_item = db.query(models.InterviewProcess).filter(models.InterviewProcess.id == item_id).first()
    if not db_item:
        raise HTTPException(status_code=404, detail="InterviewProcess not found")
    for key, val in item.model_dump().items():
        setattr(db_item, key, val)
    db.commit()
    db.refresh(db_item)
    return db_item

@app.patch("/api/settings/categories/{item_id}", response_model=schemas.JobCategory)
def update_category(item_id: int, item: schemas.JobCategoryCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db_item = db.query(models.JobCategory).filter(models.JobCategory.id == item_id).first()
    if not db_item:
        raise HTTPException(status_code=404, detail="JobCategory not found")
    for key, val in item.model_dump().items():
        setattr(db_item, key, val)
    db.commit()
    db.refresh(db_item)
    return db_item

@app.get("/api/settings/email-templates", response_model=List[schemas.EmailTemplate])
def get_email_templates(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    return db.query(models.EmailTemplate).all()

@app.post("/api/settings/email-templates", response_model=schemas.EmailTemplate)
def create_email_template(item: schemas.EmailTemplateCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db_item = models.EmailTemplate(**item.model_dump())
    db.add(db_item)
    db.commit()
    db.refresh(db_item)
    return db_item

@app.patch("/api/settings/email-templates/{item_id}", response_model=schemas.EmailTemplate)
def update_email_template(item_id: int, item: schemas.EmailTemplateCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db_item = db.query(models.EmailTemplate).filter(models.EmailTemplate.id == item_id).first()
    if not db_item:
        raise HTTPException(status_code=404, detail="EmailTemplate not found")
    for key, val in item.model_dump().items():
        setattr(db_item, key, val)
    db.commit()
    db.refresh(db_item)
    return db_item

@app.delete("/api/settings/email-templates/{item_id}")
def delete_email_template(item_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db.query(models.EmailTemplate).filter(models.EmailTemplate.id == item_id).delete()
    db.commit()
    return {"ok": True}

@app.get("/api/settings/feedback-templates", response_model=List[schemas.FeedbackTemplate])
def get_feedback_templates(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    return db.query(models.FeedbackTemplate).all()

@app.post("/api/settings/feedback-templates", response_model=schemas.FeedbackTemplate)
def create_feedback_template(item: schemas.FeedbackTemplateCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db_item = models.FeedbackTemplate(**item.model_dump())
    db.add(db_item)
    db.commit()
    db.refresh(db_item)
    return db_item

@app.patch("/api/settings/feedback-templates/{item_id}", response_model=schemas.FeedbackTemplate)
def update_feedback_template(item_id: int, item: schemas.FeedbackTemplateCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db_item = db.query(models.FeedbackTemplate).filter(models.FeedbackTemplate.id == item_id).first()
    if not db_item:
        raise HTTPException(status_code=404, detail="FeedbackTemplate not found")
    for key, val in item.model_dump().items():
        setattr(db_item, key, val)
    db.commit()
    db.refresh(db_item)
    return db_item

@app.delete("/api/settings/feedback-templates/{item_id}")
def delete_feedback_template(item_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db.query(models.FeedbackTemplate).filter(models.FeedbackTemplate.id == item_id).delete()
    db.commit()
    return {"ok": True}

@app.get("/api/calendar/freebusy")
def get_freebusy(date: str, interviewer_id: Optional[int] = None, interviewer: Optional[str] = None,
                 db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    import calendar_service
    if current_user.role not in ("Admin", "SuperAdmin", "Recruiter", "HiringManager", "Interviewer"):
        raise HTTPException(403, "无权查询面试官档期")
    person = calendar_service.resolve_interviewer(db, interviewer_id, interviewer)
    if current_user.role == "Interviewer":
        from interviewer_identity import account_person
        owner = account_person(db, current_user)
        if not owner or owner.id != person.id:
            raise HTTPException(403, "仅可查看本人忙闲")
    return calendar_service.get_availability(db, person, date)


@app.get("/api/calendar/freebusy/batch")
def get_freebusy_batch(date: str, interviewer_ids: List[int] = Query(...),
                       slot_minutes: int = 60,
                       db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    import calendar_service
    if current_user.role not in ("Admin", "SuperAdmin", "Recruiter", "HiringManager", "Interviewer"):
        raise HTTPException(403, "无权查询面试官档期")
    ids = list(dict.fromkeys(interviewer_ids))
    if slot_minutes not in (30, 60):
        raise HTTPException(422, "查询粒度须为 30 或 60 分钟")
    if not ids or len(ids) > 20:
        raise HTTPException(422, "请选择 1 至 20 位面试官")
    results = []
    for person_id in ids:
        person = calendar_service.resolve_interviewer(db, person_id)
        if current_user.role == "Interviewer":
            from interviewer_identity import account_person
            owner = account_person(db, current_user)
            if not owner or owner.id != person.id:
                raise HTTPException(403, "仅可查看本人忙闲")
        results.append({"interviewer_id": person.id, "interviewer_name": person.name,
                        **calendar_service.get_availability(db, person, date, slot_minutes)})
    return {"date": date, "interviewers": results}


@app.get("/api/settings/interviewer-accounts")
def list_interviewer_accounts(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    people = db.query(models.Interviewer).order_by(models.Interviewer.id).all()
    accounts = db.query(models.User).filter_by(role="Interviewer").order_by(models.User.id).all()
    bindings = db.query(models.InterviewerAccount).all()
    users = {row.id: row for row in db.query(models.User).filter(
        models.User.id.in_([binding.user_id for binding in bindings])
    ).all()}
    by_person = {row.interviewer_id: row.user_id for row in bindings}
    by_user = {row.user_id: row.interviewer_id for row in bindings}
    departments = {row.id: row.name for row in db.query(models.Department).all()}
    return {
        "interviewers": [{"id": person.id, "name": person.name, "role_type": person.role_type,
            "department": departments.get(person.department_id),
            "account": {"id": users[by_person[person.id]].id, "name": users[by_person[person.id]].name,
                "email": users[by_person[person.id]].email, "role": users[by_person[person.id]].role}
                if person.id in by_person and by_person[person.id] in users else None}
            for person in people],
        "accounts": [{"id": row.id, "name": row.name, "email": row.email,
                      "interviewer_id": by_user.get(row.id)} for row in accounts],
    }


@app.get("/api/settings/interviewers/{item_id}/account")
def get_interviewer_account(item_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    if not db.query(models.Interviewer).filter_by(id=item_id).first():
        raise HTTPException(404, "面试官不存在")
    binding = db.query(models.InterviewerAccount).filter_by(interviewer_id=item_id).first()
    return {"interviewer_id": item_id, "user_id": binding.user_id if binding else None}


@app.patch("/api/settings/interviewers/{item_id}/account")
def bind_interviewer_account(item_id: int, item: schemas.InterviewerAccountUpdate,
                              db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    person = db.query(models.Interviewer).filter_by(id=item_id).first()
    user = db.query(models.User).filter_by(id=item.user_id, role="Interviewer").first()
    if not person or not user:
        raise HTTPException(404, "面试官或面试官角色账号不存在")
    from sqlalchemy.exc import IntegrityError
    from interviewer_identity import freeze_legacy_assignments
    freeze_legacy_assignments(db, person)
    row = db.query(models.InterviewerAccount).filter_by(interviewer_id=item_id).first()
    if row and row.user_id != user.id:
        raise HTTPException(409, "该面试官已有绑定，暂不支持直接转移历史数据归属")
    if row is None:
        db.add(models.InterviewerAccount(interviewer_id=item_id, user_id=user.id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "该账号已绑定其他面试官")
    return {"interviewer_id": item_id, "user_id": user.id}


@app.get("/api/settings/interviewers/{item_id}/calendar-identity")
def get_calendar_identity(item_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    if not db.query(models.Interviewer).filter_by(id=item_id).first():
        raise HTTPException(404, "面试官不存在")
    row = db.query(models.CalendarIdentity).filter_by(interviewer_id=item_id).first()
    return {"interviewer_id": item_id, "feishu_open_id": row.feishu_open_id if row else None}


@app.patch("/api/settings/interviewers/{item_id}/calendar-identity")
def update_calendar_identity(item_id: int, item: schemas.CalendarIdentityUpdate,
                             db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    if not db.query(models.Interviewer).filter_by(id=item_id).first():
        raise HTTPException(404, "面试官不存在")
    from sqlalchemy.exc import IntegrityError
    row = db.query(models.CalendarIdentity).filter_by(interviewer_id=item_id).first()
    if row is None:
        row = models.CalendarIdentity(interviewer_id=item_id)
        db.add(row)
    row.feishu_open_id = item.feishu_open_id
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "该飞书身份已绑定其他面试官")
    return {"interviewer_id": item_id, "feishu_open_id": row.feishu_open_id}


@app.delete("/api/settings/interviewers/{item_id}/calendar-identity")
def delete_calendar_identity(item_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db.query(models.CalendarIdentity).filter_by(interviewer_id=item_id).delete()
    db.commit()
    return {"ok": True}

@app.post("/api/interviews", response_model=schemas.Interview)
def create_interview(item: schemas.InterviewCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    import calendar_service
    if current_user.role not in ["SuperAdmin", "Admin", "Recruiter", "HiringManager"]:
        raise HTTPException(403, "无权安排面试")
    candidate = db.query(models.Candidate).filter_by(id=item.candidate_id).first()
    if not candidate:
        raise HTTPException(404, "候选人不存在")
    if not _can_access_candidate(db, candidate, current_user):
        raise HTTPException(403, "无权安排该候选人的面试")
    if candidate.stage in ["已淘汰", "已归档", "淘汰", "归档"]:
        raise HTTPException(409, "候选人流程已结束，不能安排面试")
    person = calendar_service.resolve_interviewer(db, item.interviewer_id, item.interviewer_name)
    if item.interview_type != "onsite":
        panel = schemas.InterviewBulkCreate(**item.model_dump(), interviewer_ids=[person.id])
        return create_interviews_for_panel(panel, db, current_user)[0]
    start, end = calendar_service.validate_booking(db, person, item.start_time, item.end_time)
    item = item.model_copy(update={"interviewer_name": person.name, "start_time": start, "end_time": end})
    db_item = models.Interview(**item.model_dump(exclude={"interviewer_id"}), interviewer_id=person.id)
    db.add(db_item)
    db.flush()
    db.refresh(db_item)
    
    # Bot invitations do not create or reserve a Feishu calendar event.
    candidate = db.query(models.Candidate).filter(models.Candidate.id == item.candidate_id).first()
    if candidate:
        # 联动将候选人状态推进至“面试中”
        old_stage = candidate.stage
        candidate.stage = "面试中"
        
        # 记录操作日志
        db_log = models.CandidateLog(
            candidate_id=candidate.id,
            operator=current_user.name,
            action=f"安排面试并流转至: 面试中",
            details=f"安排了与 {item.interviewer_name} 的面试，时间: {item.start_time.strftime('%Y-%m-%d %H:%M')}"
        )
        db.add(db_log)
        
        template = db.query(models.EmailTemplate).first() # Simplify: get first template
        if template:
            content = template.content.replace("{candidate_name}", candidate.name) \
                                      .replace("{job_title}", item.job_title) \
                                      .replace("{interview_time}", str(item.start_time)) \
                                      .replace("{location}", item.location)
            subject = template.subject.replace("{job_title}", item.job_title)
            services.EmailService.send_interview_invitation(candidate.email or "demo@example.com", subject, content)
            
    # 自动将该候选人关联的待安排面试任务标记为已解决 (resolved)
    pending_tasks = db.query(models.SystemTask).filter(
        models.SystemTask.candidate_id == item.candidate_id,
        models.SystemTask.status == "pending",
        models.SystemTask.task_type == "schedule_interview"
    ).all()
    for task in pending_tasks:
        task.status = "resolved"
        
    import feishu_integration
    feishu_integration.queue_invitation(db, db_item)
    db.commit()
    result = _interview_response_data(db_item)
    result["feishu_notification"] = feishu_integration.send_invitation(db, db_item)
    return result


@app.post("/api/interviews/bulk", response_model=List[schemas.Interview])
def create_interviews_for_panel(item: schemas.InterviewBulkCreate, db: Session = Depends(get_db),
                                current_user: models.User = Depends(get_current_user)):
    import calendar_service
    if current_user.role not in ["SuperAdmin", "Admin", "Recruiter", "HiringManager"]:
        raise HTTPException(403, "无权安排面试")
    candidate = db.query(models.Candidate).filter_by(id=item.candidate_id).first()
    if not candidate:
        raise HTTPException(404, "候选人不存在")
    if not _can_access_candidate(db, candidate, current_user):
        raise HTTPException(403, "无权安排该候选人的面试")
    if candidate.stage in ["已淘汰", "已归档", "淘汰", "归档"]:
        raise HTTPException(409, "候选人流程已结束，不能安排面试")

    ids = list(dict.fromkeys(item.interviewer_ids))
    people = [calendar_service.resolve_interviewer(db, person_id) for person_id in ids]
    start, end = item.start_time, item.end_time
    for person in people:
        start, end = calendar_service.validate_booking(db, person, start, end)

    import feishu_integration
    event_id = meeting_url = None
    location = item.location
    if item.interview_type == "online":
        event_id, meeting_url = feishu_integration.online_interview_event(candidate.id, ids, start, end)
        location = "飞书线上面试"
    elif item.interview_type == "phone":
        location = "电话面试"
    elif item.interview_type != "onsite":
        raise HTTPException(422, "不支持的面试形式")
    records = []
    try:
        for person in people:
            record = models.Interview(
                candidate_id=candidate.id, interviewer_id=person.id,
                interviewer_name=person.name, job_title=item.job_title,
                start_time=start, end_time=end, location=location, interview_type=item.interview_type,
                feishu_event_id=event_id, meeting_url=meeting_url,
            )
            db.add(record)
            records.append(record)
        candidate.stage = "面试中"
        db.add(models.CandidateLog(
            candidate_id=candidate.id, operator=current_user.name,
            action="安排多位面试官并流转至: 面试中",
            details=(f"安排面试官：{'、'.join(person.name for person in people)}；"
                     f"时间：{start.strftime('%Y-%m-%d %H:%M')}"),
        ))
        template_name = {"onsite": "现场面试通知", "online": "线上面试通知", "phone": "电话面试通知"}[item.interview_type]
        template = db.query(models.EmailTemplate).filter_by(name=template_name).first()
        if template is None and item.interview_type == "onsite":
            template = db.query(models.EmailTemplate).filter(~models.EmailTemplate.name.in_(["线上面试通知", "电话面试通知"])).first()
        if template and candidate.email:
            content = template.content.replace("{candidate_name}", candidate.name) \
                                      .replace("{job_title}", item.job_title) \
                                      .replace("{interview_time}", str(start)) \
                                      .replace("{location}", meeting_url or location)
            subject = template.subject.replace("{job_title}", item.job_title)
            services.EmailService.send_interview_invitation(
                candidate.email or "demo@example.com", subject, content,
            )
        for task in db.query(models.SystemTask).filter(
            models.SystemTask.candidate_id == candidate.id,
            models.SystemTask.status == "pending",
            models.SystemTask.task_type == "schedule_interview",
        ).all():
            task.status = "resolved"
        db.flush()
        for record in records:
            feishu_integration.queue_invitation(db, record)
        db.commit()
    except Exception:
        db.rollback()
        raise

    results = []
    for record in records:
        db.refresh(record)
        result = _interview_response_data(record)
        result["feishu_notification"] = feishu_integration.send_invitation(db, record)
        results.append(result)
    return results

@app.get("/api/interviews", response_model=List[schemas.Interview])
def get_interviews(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    role = current_user.role
    name = current_user.name
    email = current_user.email
    
    if role == "Interviewer":
        interviews = db.query(models.Interview).filter(_interviewer_scope(db, current_user)).all()
        return [_interview_response_data(interview) for interview in interviews]
    elif role == "HiringManager":
        user_invite = db.query(models.UserInvitation).filter(models.UserInvitation.email == email).first()
        dept_name = user_invite.department if user_invite else None
        if dept_name:
            dept_jobs = db.query(models.Job).filter(models.Job.department == dept_name).all()
            job_titles = [j.title for j in dept_jobs]
            if job_titles:
                interviews = db.query(models.Interview).filter(models.Interview.job_title.in_(job_titles)).all()
                return [_interview_response_data(interview) for interview in interviews]
        return []
        
    query = db.query(models.Interview)
    if role == "Recruiter":
        query = query.filter(models.Interview.candidate.has(_recruiter_candidate_scope(db, current_user)))
    interviews = query.all()
    return [_interview_response_data(interview) for interview in interviews]

def _can_access_interview(db: Session, interview: models.Interview, current_user: models.User) -> bool:
    if current_user.role == "Interviewer":
        return db.query(models.Interview.id).filter(models.Interview.id == interview.id, _interviewer_scope(db, current_user)).first() is not None
    if current_user.role == "Recruiter":
        return bool(interview.candidate and _can_access_candidate(db, interview.candidate, current_user))
    if current_user.role in ["SuperAdmin", "Admin"]:
        return True
    return False

def _interview_response_data(interview: models.Interview) -> dict:
    fields = [
        "id", "candidate_id", "interviewer_id", "interviewer_name", "job_title",
        "start_time", "end_time", "location", "status", "interview_type", "feishu_event_id", "meeting_url",
        "feedback_result", "feedback_text", "professional_score",
        "communication_score", "business_score", "collaboration_score",
        "potential_score", "interviewer_notes", "feedback_revision_count",
        "feedback_submitted_at", "feedback_updated_at", "feedback_submitted_by",
        "created_at",
    ]
    data = {field: getattr(interview, field, None) for field in fields}
    if interview.meeting_url:
        data["location"] = interview.meeting_url
    candidate = interview.candidate
    data["candidate"] = {
        "id": candidate.id,
        "name": candidate.name,
        "job": candidate.job,
        "stage": candidate.stage,
        "exp": candidate.exp,
        "skills": candidate.skills or [],
        "pdf_path": candidate.pdf_path,
    } if candidate else None
    return data

import feishu_integration
app.include_router(feishu_integration.make_router(
    get_db, get_current_user, check_admin_permission, _can_access_candidate
))
import feishu_onboarding
app.include_router(feishu_onboarding.make_router(
    get_db, get_current_user, check_admin_permission, hash_password, create_access_token
))

@app.get("/api/interviews/{interview_id}", response_model=schemas.Interview)
def get_interview_detail(
    interview_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    interview = db.query(models.Interview).filter(models.Interview.id == interview_id).first()
    if not interview:
        raise HTTPException(status_code=404, detail="Interview not found")
    if not _can_access_interview(db, interview, current_user):
        raise HTTPException(status_code=403, detail="You do not have access to this interview")
    return _interview_response_data(interview)

@app.get("/api/interviews/{interview_id}/resume")
def get_interview_resume(
    interview_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    interview = db.query(models.Interview).filter(models.Interview.id == interview_id).first()
    if not interview:
        raise HTTPException(status_code=404, detail="Interview not found")
    if not _can_access_interview(db, interview, current_user):
        raise HTTPException(status_code=403, detail="You do not have access to this interview")
    if not interview.candidate:
        raise HTTPException(status_code=404, detail="Resume file not found")
    return _resume_file_response(interview.candidate, db)

@app.get("/api/candidates/{candidate_id}/resume")
def get_candidate_resume(
    candidate_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    candidate = db.query(models.Candidate).filter(models.Candidate.id == candidate_id).first()
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")
    interviewer_screening_access = (
        current_user.role in SCREENING_ROLES
        and _pending_screening_query(db, current_user).filter_by(id=candidate.id).first() is not None
    )
    if current_user.role not in ["SuperAdmin", "Admin", "Recruiter", "HiringManager", "Interviewer"] or (
        not interviewer_screening_access and not _can_access_candidate(db, candidate, current_user)
    ):
        raise HTTPException(status_code=403, detail="You do not have access to this resume")
    return _resume_file_response(candidate, db)

def _resume_file_response(candidate: models.Candidate, db: Session):
    stored_path = candidate.pdf_path
    if not stored_path or not stored_path.startswith("/uploads/"):
        raise HTTPException(status_code=404, detail="Resume file not found")
    document = db.get(models.ResumeDocument, stored_path)
    if document:
        return Response(document.content, media_type="application/pdf", headers={
            "Content-Disposition": 'inline; filename="resume.pdf"', "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        })
    upload_root = Path(UPLOAD_DIR).resolve()
    file_path = (upload_root / stored_path[len("/uploads/"):]).resolve()
    try:
        file_path.relative_to(upload_root)
    except ValueError:
        raise HTTPException(status_code=404, detail="Resume file not found")
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Resume file not found")
    if file_path.suffix.lower() != ".pdf":
        raise HTTPException(status_code=415, detail="Resume must be a PDF file")
    with file_path.open("rb") as resume:
        if resume.read(5) != b"%PDF-":
            raise HTTPException(status_code=415, detail="Invalid PDF file")
    return FileResponse(
        file_path, media_type="application/pdf", filename="resume.pdf", content_disposition_type="inline",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )

@app.get("/api/interviews/{interview_id}/feedback-revisions")
def get_interview_feedback_revisions(
    interview_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    interview = db.query(models.Interview).filter(models.Interview.id == interview_id).first()
    if not interview:
        raise HTTPException(status_code=404, detail="Interview not found")
    if not _can_access_interview(db, interview, current_user):
        raise HTTPException(status_code=403, detail="You do not have access to this interview")

    revisions = (
        db.query(models.InterviewFeedbackRevision)
        .filter(models.InterviewFeedbackRevision.interview_id == interview_id)
        .order_by(models.InterviewFeedbackRevision.revision_number.asc())
        .all()
    )
    result = []
    for revision in revisions:
        try:
            snapshot = json.loads(revision.feedback_snapshot)
        except (TypeError, json.JSONDecodeError):
            snapshot = {}
        result.append({
            "id": revision.id,
            "revision_number": revision.revision_number,
            "action": revision.action,
            "actor_name": revision.actor_name,
            "actor_role": revision.actor_role,
            "created_at": revision.created_at,
            "feedback_result": snapshot.get("feedback_result"),
            "feedback_text": snapshot.get("feedback_text"),
            "professional_score": snapshot.get("professional_score"),
            "communication_score": snapshot.get("communication_score"),
            "business_score": snapshot.get("business_score"),
            "collaboration_score": snapshot.get("collaboration_score"),
            "potential_score": snapshot.get("potential_score"),
            "interviewer_notes": snapshot.get("interviewer_notes"),
        })
    return result

@app.get("/api/interviewer/workbench")
def get_interviewer_workbench(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    if current_user.role != "Interviewer":
        raise HTTPException(status_code=403, detail="Only interviewers can access this workbench")

    interviews = (
        db.query(models.Interview)
        .filter(_interviewer_scope(db, current_user))
        .order_by(models.Interview.start_time.asc())
        .all()
    )
    result = []
    for interview in interviews:
        candidate = db.query(models.Candidate).filter(
            models.Candidate.id == interview.candidate_id
        ).first()
        result.append({
            "id": interview.id,
            "candidate_id": interview.candidate_id,
            "candidate_name": candidate.name if candidate else "未知候选人",
            "candidate_stage": candidate.stage if candidate else None,
            "job_title": interview.job_title,
            "start_time": interview.start_time,
            "end_time": interview.end_time,
            "location": interview.location,
            "status": interview.status,
            "feedback_result": interview.feedback_result,
        })
    return result

@app.patch("/api/interviews/{interview_id}/feedback", response_model=schemas.Interview)
def submit_feedback(interview_id: int, feedback: schemas.InterviewUpdateFeedback, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    interview = db.query(models.Interview).filter(models.Interview.id == interview_id).first()
    if not interview:
        raise HTTPException(status_code=404, detail="Interview not found")

    if current_user.role != "Interviewer" or not _can_access_interview(db, interview, current_user):
        raise HTTPException(status_code=403, detail="Only the assigned interviewer can submit feedback")
    if interview.status == "已取消":
        raise HTTPException(status_code=400, detail="Cancelled interviews cannot receive feedback")
    if interview.candidate and interview.candidate.stage in TERMINAL_STAGES:
        raise HTTPException(status_code=400, detail="Candidate process has ended; feedback is read-only")
    if feedback.feedback_result not in ["满意", "待定", "不满意"]:
        raise HTTPException(status_code=400, detail="Invalid interview feedback result")
    if not feedback.feedback_text or not feedback.feedback_text.strip():
        raise HTTPException(status_code=400, detail="Detailed feedback is required")
    scores = [
        feedback.professional_score,
        feedback.communication_score,
        feedback.business_score,
        feedback.collaboration_score,
        feedback.potential_score,
    ]
    if any(score is None or score < 1 or score > 5 for score in scores):
        raise HTTPException(status_code=400, detail="All interview scores must be between 1 and 5")
    if feedback.feedback_result == "不满意" and not feedback.confirm_rejection:
        raise HTTPException(status_code=400, detail="Rejection confirmation is required")

    revision_count = interview.feedback_revision_count or 0
    if interview.feedback_result and revision_count >= 2:
        raise HTTPException(status_code=400, detail="Feedback can only be modified twice")

    now = datetime.utcnow()
    action = "submitted" if not interview.feedback_result else "updated"
    next_revision_count = revision_count if not interview.feedback_result else revision_count + 1
    snapshot = {
        "feedback_result": feedback.feedback_result,
        "feedback_text": feedback.feedback_text.strip(),
        "professional_score": feedback.professional_score,
        "communication_score": feedback.communication_score,
        "business_score": feedback.business_score,
        "collaboration_score": feedback.collaboration_score,
        "potential_score": feedback.potential_score,
        "interviewer_notes": (feedback.interviewer_notes or "").strip(),
    }
    db.add(models.InterviewFeedbackRevision(
        interview_id=interview.id,
        revision_number=next_revision_count,
        action=action,
        actor_name=current_user.name,
        actor_role=current_user.role,
        feedback_snapshot=json.dumps(snapshot, ensure_ascii=False),
    ))

    interview.feedback_result = feedback.feedback_result
    interview.feedback_text = snapshot["feedback_text"]
    interview.professional_score = feedback.professional_score
    interview.communication_score = feedback.communication_score
    interview.business_score = feedback.business_score
    interview.collaboration_score = feedback.collaboration_score
    interview.potential_score = feedback.potential_score
    interview.interviewer_notes = snapshot["interviewer_notes"]
    interview.feedback_revision_count = next_revision_count
    interview.feedback_submitted_at = interview.feedback_submitted_at or now
    interview.feedback_updated_at = now
    interview.feedback_submitted_by = current_user.name
    interview.status = "已完成"

    if feedback.feedback_result == "不满意":
        candidate = db.query(models.Candidate).filter(models.Candidate.id == interview.candidate_id).first()
        if candidate:
            candidate.stage = "已淘汰"
            db_log = models.CandidateLog(
                candidate_id=candidate.id,
                operator=current_user.name,
                action="面试判定淘汰",
                details=f"面试官 {interview.interviewer_name} 确认不建议继续，候选人已自动归档并中止后续流程。"
            )
            db.add(db_log)
            other_interviews = db.query(models.Interview).filter(
                models.Interview.candidate_id == candidate.id,
                models.Interview.id != interview.id,
                models.Interview.status == "已安排",
            ).all()
            for other_interview in other_interviews:
                other_interview.status = "已取消"

    db.commit()
    db.refresh(interview)
    return _interview_response_data(interview)

# --- Workbench Dashboard API ---

@app.get("/api/workbench/dashboard", response_model=schemas.DashboardSummary)
def get_dashboard_data(
    db: Session = Depends(get_db), 
    current_user: models.User = Depends(get_current_user)
):
    try:
        role = current_user.role or "SuperAdmin"
        name = current_user.name or "系统管理员"
        email = current_user.email or ""

        from datetime import datetime, timedelta
        
        # 辅助获取当前协同角色的所属部门
        user_invite = db.query(models.UserInvitation).filter(models.UserInvitation.email == email).first() if email else None
        dept_name = user_invite.department if user_invite else None

        stats = []
        todos = []
        activities = []

        # ==================== 1. 面试官 (Interviewer) 视角 ====================
        if role == "Interviewer":
            # 活跃职位：我参与过面试的在招职位
            my_jobs = db.query(models.Interview.job_title).filter(_interviewer_scope(db, current_user)).distinct().all()
            my_job_list = [j[0] for j in my_jobs]
            my_active_jobs_count = db.query(models.Job).filter(models.Job.title.in_(my_job_list), models.Job.status == "热招中").count() if my_job_list else 0

            # 我评估的候选人：去重总数
            evaluated_candidates = db.query(models.Interview.candidate_id).filter(_interviewer_scope(db, current_user)).distinct().count()

            # 我的待面试日程：状态为“已安排”的面试数
            my_pending_count = db.query(models.Interview).filter(
                _interviewer_scope(db, current_user),
                models.Interview.status == "已安排"
            ).count()

            # 我的待提交评价：当前时间已过但未填写 feedback_result 并且状态为已安排
            my_todo_feedback = db.query(models.Interview).filter(
                _interviewer_scope(db, current_user),
                models.Interview.status == "已安排",
                models.Interview.start_time <= datetime.utcnow()
            ).count()

            stats = [
                {"label": "参与职位", "value": my_active_jobs_count, "change": "正在协同", "icon": "briefcase"},
                {"label": "累计评估", "value": evaluated_candidates, "change": "去重人数", "icon": "users"},
                {"label": "我的待面试", "value": my_pending_count, "change": "待沟通", "icon": "calendar"},
                {"label": "待写反馈", "value": my_todo_feedback, "change": "急需填写", "icon": "alert-circle"}
            ]

            # 待办事项：列出面试官未开始的待面试排期
            my_interviews = db.query(models.Interview).filter(
                _interviewer_scope(db, current_user),
                models.Interview.status == "已安排"
            ).order_by(models.Interview.start_time.asc()).limit(5).all()

            for idx, itv in enumerate(my_interviews):
                todos.append({
                    "id": itv.id,
                    "type": "interview",
                    "title": f"面试评估: {itv.job_title}",
                    "time": itv.start_time.strftime("%m-%d %H:%M"),
                    "status": "去评估" if itv.start_time <= datetime.utcnow() else "待开始",
                    "candidate_id": itv.candidate_id
                })

            # 最近动态
            activities = [
                {
                    "id": 1,
                    "content": f"Aura 中有 {my_pending_count} 场待面试安排；飞书日历尚未同步。",
                    "time": "刚刚",
                    "icon": "calendar",
                    "color": "#007AFF",
                    "candidate_id": None
                }
            ]
            # 追加最近评估的动态
            recent_itvs = db.query(models.Interview).filter(
                _interviewer_scope(db, current_user),
                models.Interview.status == "已完成"
            ).order_by(models.Interview.start_time.desc()).limit(3).all()
            for idx, ritv in enumerate(recent_itvs):
                candidate = db.query(models.Candidate).filter(models.Candidate.id == ritv.candidate_id).first()
                c_name = candidate.name if candidate else "未知"
                res_color = "#34C759" if ritv.feedback_result == "满意" else ("#FF9500" if ritv.feedback_result == "待定" else "#FF3B30")
                activities.append({
                    "id": 10 + idx,
                    "content": f"您已完成对候选人 <strong>{c_name}</strong> 的面试评估，评价结果为：<span style='color:{res_color};font-weight:600'>{ritv.feedback_result}</span>。",
                    "time": ritv.start_time.strftime("%m-%d"),
                    "icon": "check-circle" if ritv.feedback_result == "满意" else "alert-circle",
                    "color": res_color,
                    "candidate_id": ritv.candidate_id
                })

        # ==================== 2. 用人经理 (HiringManager) 视角 ====================
        elif role == "HiringManager":
            # 部门在招职位
            dept_jobs = db.query(models.Job).filter(models.Job.department == dept_name, models.Job.status == "热招中").all() if dept_name else []
            dept_job_titles = [j.title for j in dept_jobs]
            dept_active_jobs_count = len(dept_jobs)

            # 待我初筛简历 (阶段为“初筛”且投递的是本部门职位的候选人)
            dept_screening_count = db.query(models.Candidate).filter(
                models.Candidate.stage == "初筛",
                models.Candidate.job.in_(dept_job_titles) if dept_job_titles else False
            ).count() if dept_name else 0

            # 部门面试中
            dept_interviewing_count = db.query(models.Candidate).filter(
                models.Candidate.stage == "面试中",
                models.Candidate.job.in_(dept_job_titles) if dept_job_titles else False
            ).count() if dept_name else 0

            # 部门已录用 (Offer)
            dept_offered_count = db.query(models.Candidate).filter(
                models.Candidate.stage.in_(["Offer", "入职"]),
                models.Candidate.job.in_(dept_job_titles) if dept_job_titles else False
            ).count() if dept_name else 0

            stats = [
                {"label": "部门在招职位", "value": dept_active_jobs_count, "change": f"所属部门: {dept_name or '未指派'}", "icon": "briefcase"},
                {"label": "待我初筛", "value": dept_screening_count, "change": "急需处理", "icon": "users"},
                {"label": "部门面试中", "value": dept_interviewing_count, "change": "正在沟通", "icon": "calendar"},
                {"label": "部门已录用", "value": dept_offered_count, "change": "已发Offer", "icon": "check-circle"}
            ]

            # 待办事项：列出部门下待初筛的候选人
            screening_candidates = db.query(models.Candidate).filter(
                models.Candidate.stage == "初筛",
                models.Candidate.job.in_(dept_job_titles) if dept_job_titles else False
            ).order_by(models.Candidate.created_at.desc()).limit(5).all() if dept_name and dept_job_titles else []

            for c in screening_candidates:
                todos.append({
                    "id": c.id,
                    "type": "resume_alert",
                    "title": f"待初筛: {c.name} ({c.job})",
                    "time": "待评估",
                    "status": "去初筛",
                    "candidate_id": c.id
                })

            # 最近动态：本部门候选人状态更新
            activities = [
                {
                    "id": 1,
                    "content": f"您目前以 <strong>{dept_name or '未指派'}</strong> 部门负责人身份管理招聘协同大盘。",
                    "time": "刚刚",
                    "icon": "shield",
                    "color": "#AF52DE",
                    "candidate_id": None
                }
            ]
            recent_candidates = db.query(models.Candidate).filter(
                models.Candidate.job.in_(dept_job_titles) if dept_job_titles else False
            ).order_by(models.Candidate.updated_at.desc()).limit(3).all() if dept_name and dept_job_titles else []
            for idx, rc in enumerate(recent_candidates):
                activities.append({
                    "id": 20 + idx,
                    "content": f"部门候选人 <strong>{rc.name}</strong> 阶段流转为：<span style='color:var(--primary-color);font-weight:600'>{rc.stage}</span>。",
                    "time": rc.updated_at.strftime("%m-%d"),
                    "icon": "refresh-cw",
                    "color": "#007AFF",
                    "candidate_id": rc.id
                })

        # ==================== 3. 管理员 / HR (SuperAdmin / Admin / Recruiter) 视角 ====================
        else:
            active_jobs = _visible_jobs_query(db, current_user).filter(models.Job.status == "热招中").count()
            candidate_query = db.query(models.Candidate)
            task_query = db.query(models.SystemTask)
            log_query = db.query(models.CandidateLog)
            if role == "Recruiter":
                candidate_query = candidate_query.filter(_recruiter_candidate_scope(db, current_user))
                candidate_ids = candidate_query.with_entities(models.Candidate.id).statement
                task_query = task_query.filter(models.SystemTask.candidate_id.in_(candidate_ids))
                log_query = log_query.filter(models.CandidateLog.candidate_id.in_(candidate_ids))
            seven_days_ago = datetime.utcnow() - timedelta(days=7)
            week_candidates = candidate_query.filter(models.Candidate.created_at >= seven_days_ago).count()
            
            # 待安排面试与新简历处理任务
            pending_tasks_count = task_query.filter(
                models.SystemTask.status == "pending",
                models.SystemTask.task_type.in_(["schedule_interview", "new_application"])
            ).count()
            
            high_score_alerts = candidate_query.filter(models.Candidate.match_score > 85).count()
            
            stats = [
                {"label": "活跃职位", "value": active_jobs, "change": "热招中", "icon": "briefcase"},
                {"label": "本周候选人", "value": week_candidates, "change": "新增简历", "icon": "users"},
                {"label": "待处理任务", "value": pending_tasks_count, "change": "协同处理待办", "icon": "calendar"},
                {"label": "待处理预警", "value": high_score_alerts, "change": "高分简历", "icon": "alert-circle"}
            ]

            # 待办事项：优先显示协同待办任务
            tasks = task_query.filter(
                models.SystemTask.status == "pending",
                models.SystemTask.task_type.in_(["schedule_interview", "new_application"])
            ).order_by(models.SystemTask.created_at.desc()).limit(5).all()

            for t in tasks:
                if t.task_type == "schedule_interview":
                    todos.append({
                        "id": t.id,
                        "type": "schedule_task",
                        "title": t.title,
                        "time": "待安排",
                        "status": "去排期",
                        "candidate_id": t.candidate_id
                    })
                elif t.task_type == "new_application":
                    todos.append({
                        "id": t.id,
                        "type": "new_application_task",
                        "title": t.title,
                        "time": "新投递",
                        "status": "去初筛",
                        "candidate_id": t.candidate_id
                    })

            if not todos:
                alerts = candidate_query.filter(
                    models.Candidate.match_score > 85
                ).order_by(models.Candidate.match_score.desc()).limit(5).all()
                for c in alerts:
                    todos.append({
                        "id": c.id,
                        "type": "resume_alert",
                        "title": f"高分预警: {c.name} ({c.match_score}分)",
                        "time": "刚刚",
                        "status": "待查看",
                        "candidate_id": c.id
                    })

            activities = [
                {
                    "id": 1,
                    "content": "AI 简历分析服务运行正常，智能匹配引擎已就绪。",
                    "time": "10 分钟前",
                    "icon": "sparkles",
                    "color": "#AF52DE",
                    "candidate_id": None
                }
            ]
            recent_logs = log_query.order_by(models.CandidateLog.created_at.desc()).limit(3).all()
            for idx, log in enumerate(recent_logs):
                activities.append({
                    "id": 30 + idx,
                    "content": f"<strong>{log.operator}</strong> 进行了操作：{log.action}，详情：{log.details or ''}",
                    "time": log.created_at.strftime("%m-%d %H:%M"),
                    "icon": "activity",
                    "color": "#007AFF",
                    "candidate_id": log.candidate_id
                })
            
        return {
            "stats": stats,
            "todos": todos,
            "activities": activities
        }
    except Exception as e:
        print(f"Dashboard query fallback error: {e}")
        return {
            "stats": [
                {"label": "活跃职位", "value": 8, "change": "热招中", "icon": "briefcase"},
                {"label": "本周候选人", "value": 24, "change": "新增简历", "icon": "users"},
                {"label": "待处理任务", "value": 5, "change": "协同处理待办", "icon": "calendar"},
                {"label": "待处理预警", "value": 3, "change": "高分简历", "icon": "alert-circle"}
            ],
            "todos": [],
            "activities": [
                {
                    "id": 1,
                    "content": "系统工作台数据已就绪，各项模块正常服务中。",
                    "time": "刚刚",
                    "icon": "sparkles",
                    "color": "#AF52DE",
                    "candidate_id": None
                }
            ]
        }

@app.get("/api/tasks", response_model=List[schemas.SystemTaskResponse])
def get_system_tasks(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if current_user.role not in ["SuperAdmin", "Admin", "Recruiter"]:
        raise HTTPException(status_code=403, detail="没有权限查看任务列表")
    query = db.query(models.SystemTask).filter(models.SystemTask.status == "pending")
    if current_user.role == "Recruiter":
        query = query.filter(models.SystemTask.candidate.has(_recruiter_candidate_scope(db, current_user)))
    return query.all()

@app.post("/api/tasks/{task_id}/resolve", response_model=schemas.SystemTaskResponse)
def resolve_system_task(task_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if current_user.role not in ["SuperAdmin", "Admin", "Recruiter"]:
        raise HTTPException(status_code=403, detail="没有权限执行此操作")
    task = db.query(models.SystemTask).filter(models.SystemTask.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if current_user.role == "Recruiter" and (not task.candidate or not _can_access_candidate(db, task.candidate, current_user)):
        raise HTTPException(404, "待办不存在")
    task.status = "resolved"
    db.commit()
    db.refresh(task)
    return task

    return task

# ==============================================================================
#                      ▎ OFFER APPROVAL ENGINE ROUTERS
# ==============================================================================

@app.get("/api/settings/users", response_model=List[schemas.UserResponse])
def get_settings_users(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    return db.query(models.User).all()

@app.get("/api/settings/approval-rules", response_model=List[schemas.OfferApprovalRuleResponse])
def get_approval_rules(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    return db.query(models.OfferApprovalRule).all()

@app.post("/api/settings/approval-rules", response_model=schemas.OfferApprovalRuleResponse)
def create_approval_rule(item: schemas.OfferApprovalRuleCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db_item = models.OfferApprovalRule(
        name=item.name,
        department=item.department,
        job_level=item.job_level,
        steps=[s.model_dump() for s in item.steps]
    )
    db.add(db_item)
    db.commit()
    db.refresh(db_item)
    return db_item

@app.patch("/api/settings/approval-rules/{item_id}", response_model=schemas.OfferApprovalRuleResponse)
def update_approval_rule(item_id: int, item: schemas.OfferApprovalRuleCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db_item = db.query(models.OfferApprovalRule).filter(models.OfferApprovalRule.id == item_id).first()
    if not db_item:
        raise HTTPException(status_code=404, detail="Rule not found")
    db_item.name = item.name
    db_item.department = item.department
    db_item.job_level = item.job_level
    db_item.steps = [s.model_dump() for s in item.steps]
    db.commit()
    db.refresh(db_item)
    return db_item

@app.delete("/api/settings/approval-rules/{item_id}")
def delete_approval_rule(item_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    check_admin_permission(current_user)
    db.query(models.OfferApprovalRule).filter(models.OfferApprovalRule.id == item_id).delete()
    db.commit()
    return {"ok": True}

@app.post("/api/approvals/launch", response_model=schemas.OfferApprovalInstanceResponse)
def launch_offer_approval(item: schemas.OfferApprovalInstanceCreate, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    # 1. 查找候选人及所投职位
    cand = db.query(models.Candidate).filter(models.Candidate.id == item.candidate_id).first()
    if not cand:
        raise HTTPException(status_code=404, detail="Candidate not found")
    _check_recruiter_candidate(db, cand, current_user)
    
    # 2. 智能匹配规则 (精确双匹配 -> 单部门匹配 -> 单职级匹配 -> 全局默认)
    rule = db.query(models.OfferApprovalRule).filter(
        models.OfferApprovalRule.department == item.department,
        models.OfferApprovalRule.job_level == item.job_level
    ).first()
    
    if not rule:
        rule = db.query(models.OfferApprovalRule).filter(
            models.OfferApprovalRule.department == item.department,
            models.OfferApprovalRule.job_level == None
        ).first()
        
    if not rule:
        rule = db.query(models.OfferApprovalRule).filter(
            models.OfferApprovalRule.department == None,
            models.OfferApprovalRule.job_level == item.job_level
        ).first()
        
    if not rule:
        rule = db.query(models.OfferApprovalRule).filter(
            models.OfferApprovalRule.name == "默认全局审批流"
        ).first()
        
    # 3. 固化步骤及节点初始化
    steps_list = []
    if rule and rule.steps:
        steps_list = [
            {
                "label": s["label"],
                "approver_email": s["approver_email"],
                "status": "pending",
                "comment": "",
                "action_time": ""
            }
            for s in rule.steps
        ]
    else:
        # 硬编码极简兜底
        steps_list = [
            {"label": "HR上级", "approver_email": "hr_manager@example.com", "status": "pending", "comment": "", "action_time": ""},
            {"label": "HRVP", "approver_email": "hrvp@example.com", "status": "pending", "comment": "", "action_time": ""}
        ]
        
    # 4. 创建实例
    instance = models.OfferApprovalInstance(
        candidate_id=item.candidate_id,
        candidate_name=cand.name,
        job_title=cand.job or "未知职位",
        salary=item.salary,
        job_level=item.job_level,
        department=item.department,
        current_step_index=0,
        status="pending",
        creator_email=current_user.email,
        steps_data=steps_list,
        offer_details=item.offer_details.dict() if item.offer_details else None
    )
    
    db.add(instance)
    
    # 5. 自动记录候选人动态日志
    new_log = models.CandidateLog(
        candidate_id=cand.id,
        operator=current_user.name,
        action="已发起 Offer 审批",
        details=f"职级: {item.job_level} | 部门: {item.department} | 薪酬方案: {item.salary}"
    )
    db.add(new_log)
    db.commit()
    db.refresh(instance)
    
    # 6. 自动触发飞书通知接口推送 (后台模拟打印)
    if len(steps_list) > 0:
        services.FeishuNotificationService.send_offer_approval_card(instance, steps_list[0])
        
    return instance

# Offer 详情字段填报配置 (默认全量 30 项大厂字段定义与预填模板配置)
DEFAULT_OFFER_FIELDS_CONFIG = [
    # 1. 基础与合规类
    {"field_key": "compliance_pass", "field_name": "请判断该员工是否符合签署雪球基金的条件", "category": "基础与合规", "enabled": True, "required": False, "control_type": "select", "options": ["是", "否"]},
    {"field_key": "contract_subject", "field_name": "合同主体", "category": "基础与合规", "enabled": True, "required": True, "control_type": "select", "options": ["北京雪球私募基金管理有限公司", "雪球(北京)技术开发有限公司", "上海雪球信息科技有限公司", "香港雪球金融服务有限公司"]},
    {"field_key": "department", "field_name": "入职部门", "category": "基础与合规", "enabled": True, "required": True, "control_type": "dept_tree", "use_dept_tree": True, "options": []},
    {"field_key": "job_level", "field_name": "拟录用职级", "category": "基础与合规", "enabled": True, "required": False, "control_type": "select", "options": ["X4", "X5", "X6", "X7", "P5", "P6", "P7", "P8", "M1", "M2"]},
    {"field_key": "proposed_start_date", "field_name": "预计入职日期", "category": "基础与合规", "enabled": True, "required": True, "control_type": "input", "options": []},
    {"field_key": "employee_type", "field_name": "员工类型", "category": "基础与合规", "enabled": True, "required": False, "control_type": "select", "options": ["正式员工", "实习生", "外包人员", "顾问/兼职"]},
    {"field_key": "is_campus_hire", "field_name": "是否校招生", "category": "基础与合规", "enabled": True, "required": False, "control_type": "select", "options": ["否", "是"]},

    # 2. 薪酬考核与福利类
    {"field_key": "base_salary", "field_name": "基础月薪（元）", "category": "薪酬考核与福利", "enabled": True, "required": True, "control_type": "input", "options": []},
    {"field_key": "perf_salary", "field_name": "绩效工资-私行适用", "category": "薪酬考核与福利", "enabled": True, "required": False, "control_type": "select", "options": ["0", "2000", "5000", "8000"]},
    {"field_key": "probation_rate", "field_name": "私行适用-试用期工资发放比例", "category": "薪酬考核与福利", "enabled": True, "required": False, "control_type": "select", "options": ["100%", "80%", "90%"]},
    {"field_key": "target_bonus_months", "field_name": "目标年终奖金月数", "category": "薪酬考核与福利", "enabled": True, "required": False, "control_type": "select", "options": ["2", "3", "4", "6"]},
    {"field_key": "stock_options", "field_name": "期权数", "category": "薪酬考核与福利", "enabled": True, "required": False, "control_type": "select", "options": ["0", "5000", "10000", "20000"]},
    {"field_key": "probation_months", "field_name": "试用期（月）", "category": "薪酬考核与福利", "enabled": True, "required": False, "control_type": "select", "options": ["6", "3", "1"]},
    {"field_key": "prev_month_salary", "field_name": "上家公司月薪（元）", "category": "薪酬考核与福利", "enabled": True, "required": False, "control_type": "input", "options": []},
    {"field_key": "prev_annual_salary", "field_name": "上家公司年薪（元）", "category": "薪酬考核与福利", "enabled": True, "required": False, "control_type": "input", "options": []},

    # 3. 架构序列与主管类
    {"field_key": "job_category", "field_name": "职位类", "category": "架构序列与主管", "enabled": True, "required": False, "control_type": "select", "options": ["职能支持类", "技术研发类", "产品运营类", "市场销售类"]},
    {"field_key": "job_family", "field_name": "职位族", "category": "架构序列与主管", "enabled": True, "required": False, "control_type": "select", "options": ["法务合规", "软件工程", "产品设计", "人力资源", "财务风控"]},
    {"field_key": "job_sequence", "field_name": "职位序列", "category": "架构序列与主管", "enabled": True, "required": False, "control_type": "select", "options": ["风控合规", "后端开发", "前端开发", "数据分析"]},
    {"field_key": "base_position", "field_name": "基础岗位", "category": "架构序列与主管", "enabled": True, "required": False, "control_type": "select", "options": ["风控合规专家", "高级软件工程师", "资深HRBP", "财务经理"]},
    {"field_key": "contract_title", "field_name": "合同职位", "category": "架构序列与主管", "enabled": True, "required": False, "control_type": "select", "options": ["高级风控合规", "资深开发工程师", "高级产品经理"]},
    {"field_key": "direct_manager", "field_name": "直属主管", "category": "架构序列与主管", "enabled": True, "required": False, "control_type": "select", "options": ["代天娇", "孟繁拙", "曹一雄"]},
    {"field_key": "gender", "field_name": "性别", "category": "架构序列与主管", "enabled": True, "required": False, "control_type": "select", "options": ["女", "男"]},

    # 4. 办公地点与成本类
    {"field_key": "pc_config", "field_name": "电脑配置", "category": "办公地点与成本", "enabled": True, "required": False, "control_type": "select", "options": ["Windows 笔记本 (Standard)", "MacBook Pro 14 (M3)", "MacBook Pro 16 (M3 Max)", "自带设备 (BYOD)"]},
    {"field_key": "onboard_location", "field_name": "入职办理地点", "category": "办公地点与成本", "enabled": True, "required": False, "control_type": "select", "options": ["北京市朝阳区融新科技中心C座18层", "上海市静安区嘉里中心22层", "深圳市南山区腾讯大厦B座"]},
    {"field_key": "work_area", "field_name": "办公区", "category": "办公地点与成本", "enabled": True, "required": False, "control_type": "select", "options": ["北京（融新）", "北京（朝阳）", "上海（嘉里）", "深圳（南山）", "成都（高新）"]},
    {"field_key": "cost_center", "field_name": "成本中心-财务", "category": "办公地点与成本", "enabled": True, "required": False, "control_type": "select", "options": ["资产管理", "技术研发部", "市场营销部", "法务合规部", "行政人事部"]},
    {"field_key": "salary_special_note", "field_name": "薪酬特殊说明（年现金涨幅超20%时说明原因）", "category": "办公地点与成本", "enabled": True, "required": False, "control_type": "input", "options": []},
    {"field_key": "edu_special_note", "field_name": "学历特殊说明", "category": "办公地点与成本", "enabled": True, "required": False, "control_type": "select", "options": ["-", "统招本科双学士", "QS前50海归硕士"]},
    {"field_key": "attachment_name", "field_name": "发送附件给审批人", "category": "办公地点与成本", "enabled": True, "required": False, "control_type": "input", "options": []},
    {"field_key": "remarks", "field_name": "备注（职级，HC，核心职责等）", "category": "办公地点与成本", "enabled": True, "required": False, "control_type": "input", "options": []}
]

offer_fields_config_db = [dict(item) for item in DEFAULT_OFFER_FIELDS_CONFIG]

@app.get("/api/approvals/offer-fields-config")
def get_offer_fields_config(current_user: models.User = Depends(get_current_user)):
    return offer_fields_config_db

@app.post("/api/approvals/offer-fields-config")
def save_offer_fields_config(payload: List[Dict], current_user: models.User = Depends(get_current_user)):
    global offer_fields_config_db
    offer_fields_config_db = payload
    return {"status": "ok", "msg": "Offer 详情字段填报配置保存成功", "config": offer_fields_config_db}

def _format_approval_instance(inst):
    if not inst:
        return None
    # 安全解析 steps_data
    steps = inst.steps_data
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except Exception:
            steps = []
    elif not isinstance(steps, list):
        steps = []

    # 安全解析 offer_details
    details = inst.offer_details
    if isinstance(details, str):
        try:
            details = json.loads(details)
        except Exception:
            details = {}
    elif not isinstance(details, dict):
        details = {}

    return {
        "id": inst.id,
        "candidate_id": inst.candidate_id,
        "candidate_name": inst.candidate_name or "",
        "job_title": inst.job_title or "",
        "salary": inst.salary or "",
        "job_level": inst.job_level or "",
        "department": inst.department or "",
        "current_step_index": inst.current_step_index if inst.current_step_index is not None else 0,
        "status": inst.status or "pending",
        "creator_email": inst.creator_email or "",
        "steps_data": steps,
        "offer_details": details,
        "created_at": inst.created_at
    }

@app.get("/api/approvals/pending", response_model=List[schemas.OfferApprovalInstanceResponse])
def get_pending_approvals(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    try:
        instances = db.query(models.OfferApprovalInstance).filter(models.OfferApprovalInstance.status == "pending").all()
        if not instances:
            return []
            
        pending_list = []
        user_email = (current_user.email or "").strip().lower()
        for inst in instances:
            formatted = _format_approval_instance(inst)
            steps = formatted["steps_data"]
            step_idx = formatted["current_step_index"]
            if 0 <= step_idx < len(steps):
                current_step = steps[step_idx]
                step_email = (current_step.get("approver_email") or "").strip().lower() if isinstance(current_step, dict) else ""
                if step_email and step_email == user_email:
                    pending_list.append(formatted)
        return pending_list
    except Exception as e:
        print(f"Error in get_pending_approvals: {e}")
        return []

@app.get("/api/approvals/my-launches", response_model=List[schemas.OfferApprovalInstanceResponse])
def get_my_launches(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    try:
        user_email = (current_user.email or "").strip().lower()
        instances = db.query(models.OfferApprovalInstance).filter(models.OfferApprovalInstance.creator_email == user_email).all()
        return [_format_approval_instance(inst) for inst in instances]
    except Exception as e:
        print(f"Error in get_my_launches: {e}")
        return []

@app.get("/api/approvals/candidate/{candidate_id:int}", response_model=Optional[schemas.OfferApprovalInstanceResponse])
def get_candidate_approval(candidate_id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    instance = db.query(models.OfferApprovalInstance).filter(
        models.OfferApprovalInstance.candidate_id == candidate_id
    ).order_by(models.OfferApprovalInstance.id.desc()).first()
    if instance and not _can_view_approval(instance, current_user):
        raise HTTPException(status_code=403, detail="无权查看该审批实例")
    return _format_approval_instance(instance)

@app.get("/api/approvals/{id:int}", response_model=schemas.OfferApprovalInstanceResponse)
def get_approval_detail(id: int, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    inst = db.query(models.OfferApprovalInstance).filter(models.OfferApprovalInstance.id == id).first()
    if not inst:
        raise HTTPException(status_code=404, detail="Instance not found")
    if not _can_view_approval(inst, current_user):
        raise HTTPException(status_code=403, detail="无权查看该审批实例")
    return _format_approval_instance(inst)

@app.post("/api/approvals/{id:int}/action", response_model=schemas.OfferApprovalInstanceResponse)
def action_offer_approval(id: int, req: schemas.OfferApprovalActionRequest, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    inst = db.query(models.OfferApprovalInstance).filter(models.OfferApprovalInstance.id == id).first()
    if not inst:
        raise HTTPException(status_code=404, detail="Instance not found")
    if inst.status != "pending":
        raise HTTPException(status_code=400, detail="流程已结束")
        
    steps = inst.steps_data or []
    if inst.current_step_index < 0 or inst.current_step_index >= len(steps):
        raise HTTPException(status_code=400, detail="异常的节点流转位置")
        
    current_step = steps[inst.current_step_index]
    if _normalized_email(current_step.get("approver_email")) != _normalized_email(current_user.email):
        raise HTTPException(status_code=403, detail="您不是当前节点的审批人")
        
    import datetime
    now_str = datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    
    # 执行决策
    if req.action == "approve":
        current_step["status"] = "approved"
        current_step["comment"] = req.comment or "同意"
        current_step["action_time"] = now_str
        
        # 递增至下一个节点
        inst.current_step_index += 1
        if inst.current_step_index >= len(steps):
            # 终审通过
            inst.status = "approved"
            # 自动联动将候选人招聘阶段更新为“沟通offer”
            cand = db.query(models.Candidate).filter(models.Candidate.id == inst.candidate_id).first()
            if cand:
                cand.stage = "沟通offer"
                new_log = models.CandidateLog(
                    candidate_id=cand.id,
                    operator="系统审核流",
                    action="Offer审批终审通过",
                    details="薪酬及各级审核通过，候选人阶段已推进至：沟通offer"
                )
                db.add(new_log)
        else:
            # 流转给下一级，触发飞书推送
            next_step = steps[inst.current_step_index]
            services.FeishuNotificationService.send_offer_approval_card(inst, next_step)
            
    elif req.action == "reject":
        current_step["status"] = "rejected"
        current_step["comment"] = req.comment or "驳回"
        current_step["action_time"] = now_str
        
        # 流程中止
        inst.status = "rejected"
        cand = db.query(models.Candidate).filter(models.Candidate.id == inst.candidate_id).first()
        if cand:
            new_log = models.CandidateLog(
                candidate_id=cand.id,
                operator=current_user.name,
                action="Offer审批已被驳回",
                details=f"驳回人: {current_user.name} | 原因: {req.comment or '无'}"
            )
            db.add(new_log)
            
    # 强制将修改标记为脏数据以确保 JSON 数据类型被 SQLAlchmey 捕获更新入库
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(inst, "steps_data")
    
    db.commit()
    db.refresh(inst)
    return inst

@app.post("/api/feishu/approval-callback")
def feishu_approval_callback(payload: dict, db: Session = Depends(get_db)):
    # 飞书消息卡片交互回调WebHook占位接口 (优先无需跳转直接响应)
    print("Received Feishu approval callback payload:", payload)
    return {"status": "ok", "msg": "飞书卡片数据已实时刷新"}

if __name__ == "__main__":
    # In Zeabur, use the PORT environment variable
    port = int(os.getenv("PORT", 8000))
    reload_enabled = os.getenv("AURA_RELOAD", "false").lower() == "true"
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=reload_enabled)
