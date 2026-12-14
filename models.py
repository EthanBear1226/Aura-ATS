from sqlalchemy import Column, Integer, String, Text, DateTime, JSON, Boolean, UniqueConstraint
from sqlalchemy.orm import foreign, relationship, remote
from database import Base
from sqlalchemy import LargeBinary
from sqlalchemy.dialects.mysql import MEDIUMBLOB
import datetime

# Cross-table IDs are checked by application logic. Do not declare SQL foreign keys.
class ResumeDocument(Base):
    __tablename__ = "resume_documents"
    path = Column(String(255), primary_key=True)
    content = Column(LargeBinary().with_variant(MEDIUMBLOB(), "mysql"), nullable=False)


class Candidate(Base):
    __tablename__ = "candidates"
    screening_user_id = Column(Integer, nullable=True, index=True)
    job_id = Column(Integer, nullable=True, index=True)

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), index=True)
    job = Column(String(100))
    stage = Column(String(50), default="初筛")
    exp = Column(String(100))
    phone = Column(String(50))
    email = Column(String(255))
    skills = Column(JSON)
    raw_text = Column(Text)
    ai_summary = Column(Text)
    ai_analysis = Column(Text)
    match_score = Column(Integer, nullable=True) # 0-100 系统推荐匹配分
    match_reason = Column(Text, nullable=True) # 匹配维度点评
    pdf_path = Column(String(255))
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)

    # Relationships
    logs = relationship("CandidateLog", back_populates="candidate", cascade="all, delete-orphan", order_by="desc(CandidateLog.created_at)", primaryjoin=lambda: Candidate.id == foreign(CandidateLog.candidate_id))
    applications = relationship("JobApplication", back_populates="candidate", cascade="all, delete-orphan", order_by="desc(JobApplication.created_at)", primaryjoin=lambda: Candidate.id == foreign(JobApplication.candidate_id))
    interviews = relationship("Interview", back_populates="candidate", cascade="all, delete-orphan", order_by="desc(Interview.created_at)", primaryjoin=lambda: Candidate.id == foreign(Interview.candidate_id))

class CandidateLog(Base):
    __tablename__ = "candidate_logs"

    id = Column(Integer, primary_key=True, index=True)
    candidate_id = Column(Integer, index=True)
    operator = Column(String(100)) # The user who performed the action
    action = Column(String(200))   # Describe the action (e.g., "入库成功", "状态推进至: 初筛")
    details = Column(Text, nullable=True) # Optional details
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    candidate = relationship("Candidate", back_populates="logs", primaryjoin=lambda: foreign(CandidateLog.candidate_id) == Candidate.id)

class Job(Base):
    __tablename__ = "jobs"
    screening_user_id = Column(Integer, nullable=True)
    created_by_user_id = Column(Integer, nullable=True, index=True)

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(100), index=True)
    department = Column(String(100))
    location = Column(String(100))
    status = Column(String(50), default="热招中") # 热招中 / 已停招
    is_key_position = Column(Boolean, default=False, nullable=False)
    hr_name = Column(String(50))
    interview_process = Column(String(200), default="标准面试流程")
    description = Column(Text, nullable=True) # 富文本职位介绍
    job_type = Column(String(50), default="全职") # 职位性质
    category = Column(String(100), nullable=True) # 职位类别
    experience = Column(String(50), default="不限") # 工作经验
    job_level = Column(String(50), nullable=True) # 职级
    headcount = Column(Integer, default=1) # 招聘人数
    salary_range = Column(String(50), nullable=True) # 薪资区间
    salary_months = Column(Integer, default=12) # 薪资月数
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)

class JobRecruiterShare(Base):
    __tablename__ = "job_recruiter_shares"
    id = Column(Integer, primary_key=True)
    job_id = Column(Integer, nullable=False, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    __table_args__ = (UniqueConstraint("job_id", "user_id", name="uq_job_recruiter_share"),)

class Department(Base):
    __tablename__ = "departments"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, index=True)
    parent_id = Column(Integer, nullable=True)
    status = Column(String(50), default="active")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    parent = relationship("Department", primaryjoin=lambda: foreign(Department.parent_id) == remote(Department.id), remote_side=lambda: [Department.id], back_populates="children")
    children = relationship("Department", primaryjoin=lambda: Department.id == foreign(Department.parent_id), back_populates="parent")

class Interviewer(Base):
    __tablename__ = "interviewers"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), index=True)
    role_type = Column(String(50)) # HR, Manager, Interviewer
    department_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

class InterviewerAccount(Base):
    __tablename__ = "interviewer_accounts"
    id = Column(Integer, primary_key=True)
    interviewer_id = Column(Integer, unique=True, nullable=False)
    user_id = Column(Integer, unique=True, nullable=False)

class CalendarIdentity(Base):
    __tablename__ = "calendar_identities"
    id = Column(Integer, primary_key=True)
    interviewer_id = Column(Integer, unique=True, nullable=False)
    feishu_open_id = Column(String(255), unique=True, nullable=False)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)

class FeishuAccount(Base):
    __tablename__ = "feishu_accounts"
    __table_args__ = (UniqueConstraint("app_id", "open_id"),)
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, unique=True, nullable=False)
    app_id = Column(String(100), nullable=False)
    open_id = Column(String(255), nullable=False)
    email = Column(String(255), nullable=False)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)

class FeishuDelivery(Base):
    __tablename__ = "feishu_deliveries"
    id = Column(Integer, primary_key=True)
    interview_id = Column(Integer, unique=True, nullable=False)
    app_id = Column(String(100), nullable=False)
    open_id = Column(String(255), nullable=False)
    uuid = Column(String(50), unique=True, nullable=False)
    content = Column(Text, nullable=False)
    status = Column(String(30), nullable=False, default="pending")
    message_id = Column(String(255), nullable=True)
    error = Column(String(255), nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    first_attempt_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)
    interview = relationship("Interview", back_populates="feishu_delivery", primaryjoin=lambda: foreign(FeishuDelivery.interview_id) == Interview.id)

class FeishuOnboarding(Base):
    __tablename__ = "feishu_onboarding"
    id = Column(Integer, primary_key=True)
    email = Column(String(255), unique=True, nullable=False)
    name = Column(String(100), nullable=False)
    role = Column(String(50), nullable=False, default="Interviewer", server_default="Interviewer")
    department_id = Column(Integer, nullable=True)
    interviewer_id = Column(Integer, unique=True, nullable=True)
    company = Column(String(100), nullable=True)
    app_id = Column(String(100), nullable=False)
    open_id = Column(String(255), nullable=False)
    token_hash = Column(String(64), unique=True, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    status = Column(String(30), default="pending", nullable=False)
    delivery_status = Column(String(30), default="pending", nullable=False)
    message_id = Column(String(255), nullable=True)
    error = Column(String(255), nullable=True)
    last_sent_at = Column(DateTime, nullable=False, default=datetime.datetime.utcnow)
    activated_at = Column(DateTime, nullable=True)

class FeishuOAuthFlow(Base):
    __tablename__ = "feishu_oauth_flows"
    id = Column(Integer, primary_key=True)
    state_hash = Column(String(64), unique=True, nullable=False)
    browser_hash = Column(String(64), nullable=False)
    verifier = Column(String(128), nullable=False)
    app_id = Column(String(100), nullable=False)
    redirect_uri = Column(String(500), nullable=False)
    onboarding_id = Column(Integer, nullable=True)
    invitation_hash = Column(String(64), nullable=True)
    expires_at = Column(DateTime, nullable=False)
    consumed_at = Column(DateTime, nullable=True)
    user_id = Column(Integer, nullable=True)
    ticket_hash = Column(String(64), unique=True, nullable=True)
    ticket_expires_at = Column(DateTime, nullable=True)

class FeishuUserGrant(Base):
    __tablename__ = "feishu_user_grants"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, unique=True, nullable=False)
    app_id = Column(String(100), nullable=False)
    open_id = Column(String(255), nullable=False)
    scope = Column(Text, nullable=False)
    access_token = Column(Text, nullable=False)
    refresh_token = Column(Text, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    refresh_expires_at = Column(DateTime, nullable=False)
    refresh_claim = Column(String(64), nullable=True)
    refresh_claimed_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)

class Location(Base):
    __tablename__ = "locations"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100))
    type = Column(String(50), default="线下") # 线上, 线下
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

class InterviewProcess(Base):
    __tablename__ = "interview_processes"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100))
    stages = Column(String(200))
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

class JobCategory(Base):
    __tablename__ = "job_categories"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100))
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

class EmailTemplate(Base):
    __tablename__ = "email_templates"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100))
    subject = Column(String(200))
    content = Column(Text)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

class FeedbackTemplate(Base):
    __tablename__ = "feedback_templates"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100))
    content = Column(Text)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

class Interview(Base):
    __tablename__ = "interviews"
    id = Column(Integer, primary_key=True, index=True)
    feishu_delivery = relationship("FeishuDelivery", back_populates="interview",
                                  uselist=False, cascade="all, delete-orphan",
                                  primaryjoin=lambda: Interview.id == foreign(FeishuDelivery.interview_id))
    candidate_id = Column(Integer)
    interviewer_id = Column(Integer, nullable=True, index=True)
    interviewer_name = Column(String(100))
    job_title = Column(String(100))
    start_time = Column(DateTime)
    end_time = Column(DateTime)
    location = Column(String(100))
    interview_type = Column(String(30), nullable=False, default="onsite")
    feishu_event_id = Column(String(255), nullable=True)
    meeting_url = Column(Text, nullable=True)
    status = Column(String(50), default="已安排") # 已安排, 已完成, 已取消
    feedback_result = Column(String(50), nullable=True) # 满意, 待定, 不满意
    feedback_text = Column(Text, nullable=True)
    professional_score = Column(Integer, nullable=True)
    communication_score = Column(Integer, nullable=True)
    business_score = Column(Integer, nullable=True)
    collaboration_score = Column(Integer, nullable=True)
    potential_score = Column(Integer, nullable=True)
    interviewer_notes = Column(Text, nullable=True)
    feedback_revision_count = Column(Integer, default=0, nullable=False)
    feedback_submitted_at = Column(DateTime, nullable=True)
    feedback_updated_at = Column(DateTime, nullable=True)
    feedback_submitted_by = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    
    candidate = relationship("Candidate", back_populates="interviews", primaryjoin=lambda: foreign(Interview.candidate_id) == Candidate.id)

class InterviewFeedbackRevision(Base):
    __tablename__ = "interview_feedback_revisions"
    id = Column(Integer, primary_key=True, index=True)
    interview_id = Column(Integer, index=True)
    revision_number = Column(Integer, nullable=False)
    action = Column(String(50), nullable=False)
    actor_name = Column(String(100), nullable=False)
    actor_role = Column(String(50), nullable=False)
    feedback_snapshot = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    company = Column(String(100), nullable=True)
    email = Column(String(255), unique=True, index=True)
    hashed_password = Column(String(255))
    password_login_enabled = Column(Boolean, nullable=False, default=True, server_default="1")
    name = Column(String(100))
    role = Column(String(50), default="Admin") # SuperAdmin, Admin, Recruiter, HiringManager, Interviewer
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

class UserInvitation(Base):
    __tablename__ = "user_invitations"
    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, index=True)
    name = Column(String(100))
    department = Column(String(100), nullable=True)
    role = Column(String(50))
    token = Column(String(100), unique=True, index=True)
    status = Column(String(50), default="pending")  # pending / accepted
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

class SystemTask(Base):
    __tablename__ = "system_tasks"
    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(255))
    content = Column(Text, nullable=True)
    status = Column(String(50), default="pending")  # pending / resolved
    task_type = Column(String(50))  # e.g., "schedule_interview"
    candidate_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    candidate = relationship("Candidate", primaryjoin=lambda: foreign(SystemTask.candidate_id) == Candidate.id)

class JobApplication(Base):
    __tablename__ = "job_applications"

    id = Column(Integer, primary_key=True, index=True)
    candidate_id = Column(Integer, index=True)
    job_title = Column(String(100))
    stage = Column(String(50), default="初筛")
    pdf_path = Column(String(255))
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    candidate = relationship("Candidate", back_populates="applications", primaryjoin=lambda: foreign(JobApplication.candidate_id) == Candidate.id)

class UserLoginLog(Base):
    __tablename__ = "user_login_logs"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), index=True)
    user_id = Column(Integer, nullable=True, index=True)
    login_time = Column(DateTime, default=datetime.datetime.utcnow, index=True)
    event_type = Column(String(30), default="login", nullable=False, index=True)
    result = Column(String(20), default="success", nullable=False, index=True)
    auth_method = Column(String(30), default="password", nullable=False)
    source_ip = Column(String(64), nullable=True)
    user_agent = Column(String(512), nullable=True)
    detail = Column(String(255), nullable=True)
    is_online = Column(Boolean, nullable=True)

class OfferApprovalRule(Base):
    __tablename__ = "offer_approval_rules"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), index=True)
    department = Column(String(100), nullable=True)
    job_level = Column(String(50), nullable=True)
    steps = Column(JSON)  # [{"label": "HR上级", "approver_email": "hr_mgr@aura.com"}, ...]
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

class OfferApprovalInstance(Base):
    __tablename__ = "offer_approval_instances"

    id = Column(Integer, primary_key=True, index=True)
    candidate_id = Column(Integer, index=True)
    candidate_name = Column(String(100))
    job_title = Column(String(100))
    salary = Column(String(100))
    job_level = Column(String(50))
    department = Column(String(100))
    current_step_index = Column(Integer, default=0)
    status = Column(String(50), default="pending")  # pending / approved / rejected
    creator_email = Column(String(255))
    steps_data = Column(JSON)  # [{"label": "HR上级", "approver_email": "...", "status": "approved"/"rejected"/"pending", "comment": "...", "action_time": "..."}]
    offer_details = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    candidate = relationship("Candidate", primaryjoin=lambda: foreign(OfferApprovalInstance.candidate_id) == Candidate.id)
