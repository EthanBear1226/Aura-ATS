"""Email invitations followed by recipient-verified Feishu OAuth activation."""

import hashlib
import hmac
import json
import os
import re
import secrets
from base64 import urlsafe_b64encode
from datetime import datetime, timedelta
from typing import Literal, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from oauthlib.oauth2 import WebApplicationClient
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

import models
from feishu_integration import API_ROOT, FeishuClient, FeishuError, app_credentials, app_id, configured
from httpx_compat import httpx


AUTHORIZE_URL = "https://accounts.feishu.cn/open-apis/authen/v1/authorize"
PKCE_TOKEN_URL = "https://open.feishu.cn/open-apis/authen/v2/oauth/token"
REFRESH_TOKEN_URL = "https://accounts.feishu.cn/oauth/v3/token"
SCOPES = ("calendar:calendar.free_busy:read", "offline_access")
ROLE_NAMES = {"Interviewer": "面试官", "HiringManager": "用人经理", "Recruiter": "招聘HR"}
COOKIE = "aura_feishu_browser"
TICKET_COOKIE = "aura_feishu_login"
CALLBACK_PATH = "/api/auth/feishu/callback"
EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def cipher():
    explicit_key = os.getenv("FEISHU_TOKEN_ENCRYPTION_KEY", "").strip()
    if explicit_key:
        try:
            return Fernet(explicit_key.encode("ascii"))
        except (ValueError, UnicodeError):
            raise FeishuError("服务端配置的飞书授权加密密钥无效。")

    application_id, application_secret = app_credentials()
    if not application_id or not application_secret:
        raise FeishuError("服务端尚未配置有效的飞书授权加密密钥。")
    try:
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=hashlib.sha256(("aura-feishu:" + application_id).encode("utf-8")).digest(),
            info=b"aura-feishu-user-token-encryption-v1",
        ).derive(application_secret.encode("utf-8"))
        return Fernet(urlsafe_b64encode(key))
    except (ValueError, UnicodeError):
        raise FeishuError("服务端尚未配置有效的飞书授权加密密钥。")


def public_url():
    value = os.getenv("AURA_PUBLIC_URL", "").strip().rstrip("/")
    parts = urlsplit(value)
    if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
            or parts.path or parts.query or parts.fragment):
        raise FeishuError("请先在服务端配置本站 HTTPS 地址 AURA_PUBLIC_URL。")
    return value


def readiness():
    try:
        if not configured():
            raise FeishuError("飞书企业应用尚未配置。")
        origin = public_url()
        cipher()
        return {"ready": True, "message": "", "redirect_uri": origin + CALLBACK_PATH}
    except FeishuError as error:
        return {"ready": False, "message": str(error), "redirect_uri": ""}


def oauth_request(body):
    try:
        options = {"timeout": httpx.Timeout(10.0, connect=4.0), "follow_redirects": False}
        # Feishu documents the v2 JSON exchange for PKCE on the v1 authorize endpoint.
        if body.get("grant_type") == "authorization_code":
            response = httpx.post(PKCE_TOKEN_URL, json=body, **options)
        else:
            response = httpx.post(REFRESH_TOKEN_URL, data=body, **options)
    except Exception:
        raise FeishuError("飞书授权服务连接失败，请从激活通知重新进入。")
    try:
        result = response.json()
    except ValueError:
        result = None
    if (response.status_code != 200 or not isinstance(result, dict)
            or result.get("error") or result.get("code", 0) != 0):
        code = result.get("code") if isinstance(result, dict) else None
        stage = "续期" if body.get("grant_type") == "refresh_token" else "换取"
        detail = f"，飞书错误码 {code}" if type(code) is int else ""
        hint = {
            20002: "请管理员核对应用凭据。",
            20003: "请从最新激活通知重新发起授权。",
            20004: "授权码已过期，请重新发起授权。",
            20010: "请管理员核对飞书应用的成员使用范围。",
            20024: "请管理员核对授权和回调使用的应用 ID。",
            20049: "授权校验失败，请从最新激活通知重新进入。",
            20065: "授权码已使用，请重新发起授权。",
            20071: "请管理员核对授权与换取令牌时的回调地址。",
        }.get(code if type(code) is int else None, "请根据错误码核对飞书接口调用记录。")
        raise FeishuError(f"飞书日历授权凭据{stage}失败（HTTP {response.status_code}{detail}）。{hint}")
    return result


def validate_tokens(data):
    scopes = data.get("scope", "")
    if not isinstance(scopes, str) or not set(SCOPES).issubset(scopes.split()):
        raise FeishuError("尚未授予日历忙闲及持续访问权限，请重新授权。")
    for key in ("access_token", "refresh_token"):
        if not isinstance(data.get(key), str) or not data[key]:
            raise FeishuError("飞书未返回完整授权凭证，请重新授权。")
    for key in ("expires_in", "refresh_token_expires_in"):
        if type(data.get(key)) is not int or data[key] < 120:
            raise FeishuError("飞书授权有效期异常，请重新授权。")
    return data


def user_info(token):
    try:
        response = httpx.get(
            API_ROOT + "/authen/v1/user_info", headers={"Authorization": "Bearer " + token},
            timeout=httpx.Timeout(10.0, connect=4.0), follow_redirects=False,
        )
        result = response.json()
    except Exception:
        raise FeishuError("未能确认当前飞书账号，请重新授权。")
    data = result.get("data") if isinstance(result, dict) else None
    if (response.status_code != 200 or not isinstance(result, dict) or result.get("code") != 0 or not isinstance(data, dict)
            or not re.fullmatch(r"ou_[A-Za-z0-9_-]+", str(data.get("open_id", "")))):
        raise FeishuError("未能确认当前飞书账号，请重新授权。")
    return data


def save_grant(row, tokens):
    validate_tokens(tokens)
    key = cipher()
    row.access_token = key.encrypt(tokens["access_token"].encode()).decode()
    row.refresh_token = key.encrypt(tokens["refresh_token"].encode()).decode()
    row.scope = tokens["scope"]
    row.expires_at = datetime.utcnow() + timedelta(seconds=tokens["expires_in"])
    row.refresh_expires_at = datetime.utcnow() + timedelta(seconds=tokens["refresh_token_expires_in"])
    row.refresh_claim = row.refresh_claimed_at = None


def calendar_token(db, account):
    """Refresh tokens are single use: claim persistently before external I/O."""
    row = db.query(models.FeishuUserGrant).filter_by(user_id=account.user_id).first()
    if not row or (row.app_id, row.open_id) != (app_id(), account.open_id):
        raise FeishuError("面试官尚未本人激活并授权日历。")
    if not set(SCOPES).issubset(row.scope.split()):
        raise FeishuError("日历授权范围不足，请面试官重新授权。")
    key = cipher()
    try:
        if row.expires_at > datetime.utcnow() + timedelta(seconds=90):
            return key.decrypt(row.access_token.encode()).decode()
        if row.refresh_expires_at <= datetime.utcnow():
            raise FeishuError("面试官的日历授权已过期，请重新授权。")
        refresh = key.decrypt(row.refresh_token.encode()).decode()
    except (InvalidToken, UnicodeError):
        raise FeishuError("日历授权凭证不可用，请重新授权。")
    claim = secrets.token_hex(24)
    claimed = db.query(models.FeishuUserGrant).filter(
        models.FeishuUserGrant.id == row.id,
        models.FeishuUserGrant.refresh_claim.is_(None),
        models.FeishuUserGrant.access_token == row.access_token,
    ).update({"refresh_claim": claim, "refresh_claimed_at": datetime.utcnow()},
             synchronize_session=False)
    db.commit()
    if not claimed:
        raise FeishuError("日历授权正在刷新或刷新结果待核对，请稍后再试或重新授权。")
    # Never replay a refresh token after an uncertain request.
    tokens = validate_tokens(oauth_request({
        "grant_type": "refresh_token", "client_id": app_id(),
        "client_secret": app_credentials()[1], "refresh_token": refresh,
    }))
    db.refresh(row)
    if row.refresh_claim != claim or (row.app_id, row.open_id) != (app_id(), account.open_id):
        raise FeishuError("授权状态已变更，请重试。")
    save_grant(row, tokens)
    db.commit()
    return tokens["access_token"]


class InviteInput(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    name: str = Field(default="", max_length=100)
    role: Literal["Interviewer", "HiringManager", "Recruiter"] = "Interviewer"
    department_id: Optional[int] = Field(default=None, gt=0)
    interviewer_id: Optional[int] = Field(default=None, gt=0)

    @field_validator("email")
    @classmethod
    def email_valid(cls, value):
        value = value.strip().lower()
        if not EMAIL.fullmatch(value):
            raise ValueError("请输入有效的企业邮箱")
        return value

    @field_validator("name")
    @classmethod
    def name_valid(cls, value):
        return value.strip()

class ActivationInput(BaseModel):
    token: str = Field(min_length=20, max_length=200)


def existing_user(db, email):
    return db.query(models.User).filter(func.lower(models.User.email) == email.lower()).first()


def existing_membership(db, email):
    return db.query(models.UserInvitation).filter(func.lower(models.UserInvitation.email) == email.lower()).first()


def expire_invitation(db, email):
    db.query(models.FeishuOnboarding).filter_by(email=email.lower()).update(
        {"status": "revoked", "expires_at": datetime.utcnow()}, synchronize_session=False)


def revoke_account(db, user):
    """Remove credentials and outstanding login tickets, preserving interview history."""
    people = [row.interviewer_id for row in db.query(models.InterviewerAccount).filter_by(user_id=user.id).all()]
    db.query(models.FeishuUserGrant).filter_by(user_id=user.id).delete()
    db.query(models.FeishuAccount).filter_by(user_id=user.id).delete()
    db.query(models.FeishuOAuthFlow).filter_by(user_id=user.id).update(
        {"user_id": None, "ticket_hash": None}, synchronize_session=False)
    expire_invitation(db, user.email)
    db.query(models.CalendarIdentity).filter(models.CalendarIdentity.interviewer_id.in_(people)).delete(synchronize_session=False)
    db.query(models.InterviewerAccount).filter_by(user_id=user.id).delete()


def target_person(db, item, user):
    person = db.query(models.Interviewer).filter_by(id=item.interviewer_id).first() if item.interviewer_id else None
    if item.interviewer_id and not person:
        raise HTTPException(404, "面试官不存在")
    owner = db.query(models.InterviewerAccount).filter_by(user_id=user.id).first() if user else None
    if owner and person and owner.interviewer_id != person.id:
        raise HTTPException(409, "该企业邮箱已有其他面试官记录，不能转移历史数据。")
    if not person and owner:
        person = db.query(models.Interviewer).filter_by(id=owner.interviewer_id).first()
    binding = db.query(models.InterviewerAccount).filter_by(interviewer_id=person.id).first() if person else None
    if binding and (not user or binding.user_id != user.id):
        raise HTTPException(409, "该面试官已属于其他账号，不能重新指定企业邮箱。")
    return person


def invite(db, item, admin):
    ready = readiness()
    if not ready["ready"]:
        raise HTTPException(503, ready["message"])
    user = existing_user(db, item.email)
    membership = existing_membership(db, item.email)
    if (user and user.role != item.role) or (membership and membership.role != item.role):
        raise HTTPException(409, "该邮箱已有不同角色的账号或邀请，请先核对账号归属。")
    hr_calendar = item.role == "Recruiter" and user is not None
    if item.interviewer_id and item.role != "Interviewer" and not hr_calendar:
        raise HTTPException(400, "只有面试官邀请可以关联面试官记录。")
    person = target_person(db, item, user) if item.role == "Interviewer" else None
    if hr_calendar:
        from interviewer_identity import recruiter_person
        person = recruiter_person(db, user, item.department_id)
        if not person or (item.interviewer_id and item.interviewer_id != person.id):
            raise HTTPException(409, "招聘 HR 账号与面试官记录不一致")
    if item.department_id and not db.query(models.Department).filter_by(id=item.department_id).first():
        raise HTTPException(400, "所选部门不存在")
    row = db.query(models.FeishuOnboarding).filter_by(email=item.email).first()
    if row and datetime.utcnow() - row.last_sent_at < timedelta(seconds=60):
        raise HTTPException(429, "通知刚刚发送，请稍后再试。")
    if row and row.status != "revoked" and row.role != item.role:
        raise HTTPException(409, "该邮箱已有不同角色的飞书邀请，请先撤销原邀请。")
    if person:
        other = db.query(models.FeishuOnboarding).filter(
            models.FeishuOnboarding.interviewer_id == person.id,
            models.FeishuOnboarding.email != item.email,
        ).first()
        if other:
            raise HTTPException(409, "该面试官已有其他邮箱的激活记录，请先核对账号归属。")
    try:
        open_id = FeishuClient().lookup(item.email)
    except FeishuError as error:
        raise HTTPException(503, str(error))
    token = secrets.token_urlsafe(32)
    if not row:
        row = models.FeishuOnboarding(email=item.email)
        db.add(row)
    elif row.status == "revoked":
        row.activated_at = None
    row.name = person.name if person else user.name if user else item.name or item.email.split("@")[0]
    row.role = item.role
    if person:
        row.department_id = person.department_id
    elif membership:
        department = db.query(models.Department).filter_by(name=membership.department).first() if membership.department else None
        row.department_id = department.id if department else None
    elif user:
        row.department_id = None
    else:
        row.department_id = item.department_id
    row.interviewer_id = person.id if person else None
    row.company = user.company if user else admin.company
    row.app_id, row.open_id = app_id(), open_id
    row.token_hash, row.expires_at = digest(token), datetime.utcnow() + timedelta(hours=48)
    row.status, row.delivery_status = "pending", "sending"
    row.last_sent_at, row.message_id, row.error = datetime.utcnow(), None, None
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "已有相同的账号激活请求，请刷新核对。")
    link = public_url() + "/feishu-activate.html#token=" + token
    needs_calendar = item.role == "Interviewer" or hr_calendar
    if not needs_calendar:
        link += "&activation=account"
    action = "激活账号并授权日历忙闲" if needs_calendar else "激活账号"
    text = (f"你收到了 Aura {ROLE_NAMES[item.role]}账号邀请。\n企业邮箱：{item.email}"
            f"\n点击{action}：\n{link}\n链接 48 小时有效，仅限收件人本人完成。")
    if needs_calendar:
        text += "只查询忙闲，不读取日程内容。"
    try:
        result = FeishuClient()._post("/im/v1/messages", {
            "receive_id": open_id, "msg_type": "text",
            "content": json.dumps({"text": text}, ensure_ascii=False), "uuid": secrets.token_hex(16),
        }, FeishuClient().token(), {"receive_id_type": "open_id"}, delivery=True)
        message = result.get("data")
        if not isinstance(message, dict) or not message.get("message_id"):
            raise FeishuError("通知发送结果待确认。", uncertain=True)
        row.delivery_status, row.message_id = "sent", message["message_id"]
    except FeishuError as error:
        row.delivery_status = "unknown" if error.uncertain else "failed"
        row.error = str(error)
    db.commit()
    return {"id": row.id, "status": row.status, "delivery_status": row.delivery_status,
            "message": "飞书激活通知已发送。" if row.delivery_status == "sent" else
            "邀请已保留，通知发送失败或结果待确认，请核对后重发。"}


def start_flow(db, invitation=None):
    ready = readiness()
    if not ready["ready"]:
        raise HTTPException(503, ready["message"])
    state, browser_secret = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    client = WebApplicationClient(app_id())
    verifier = client.create_code_verifier(64)
    challenge = client.create_code_challenge(verifier, "S256")
    flow = models.FeishuOAuthFlow(
        state_hash=digest(state), browser_hash=digest(browser_secret), verifier=verifier,
        app_id=app_id(), redirect_uri=ready["redirect_uri"],
        onboarding_id=invitation.id if invitation else None,
        invitation_hash=invitation.token_hash if invitation else None,
        expires_at=datetime.utcnow() + timedelta(minutes=10),
    )
    db.add(flow)
    db.commit()
    url = client.prepare_request_uri(
        AUTHORIZE_URL, redirect_uri=flow.redirect_uri,
        scope=SCOPES if invitation and needs_calendar_grant(invitation) else None, state=state,
        code_challenge=challenge, code_challenge_method="S256",
        **({"prompt": "consent"} if invitation is not None else {}),
    )
    return url, browser_secret


def needs_calendar_grant(invitation):
    return invitation.role == "Interviewer" or (
        invitation.role == "Recruiter" and invitation.interviewer_id is not None)


def valid_invitation(db, token):
    if not token or len(token) > 200:
        raise HTTPException(400, "激活链接无效或已过期，请联系管理员重新邀请。")
    row = db.query(models.FeishuOnboarding).filter_by(token_hash=digest(token)).first()
    if not row or row.status != "pending" or row.expires_at <= datetime.utcnow() or row.app_id != app_id():
        raise HTTPException(400, "激活链接无效或已过期，请联系管理员重新邀请。")
    return row


def finish_account(db, flow, info, tokens, hash_password):
    open_id = info["open_id"]
    if flow.onboarding_id:
        invitation = db.query(models.FeishuOnboarding).filter_by(id=flow.onboarding_id).first()
        if (not invitation or invitation.status != "pending" or invitation.expires_at <= datetime.utcnow()
                or invitation.app_id != app_id() or invitation.token_hash != flow.invitation_hash):
            raise FeishuError("邀请已失效，请使用最新的飞书激活通知。")
        if open_id != invitation.open_id or FeishuClient().lookup(invitation.email) != open_id:
            raise FeishuError("当前飞书账号与受邀人不符，请切换到收到通知的账号。")
        role = invitation.role
        if role not in ROLE_NAMES:
            raise FeishuError("邀请角色无效，请联系管理员。")
        if needs_calendar_grant(invitation):
            validate_tokens(tokens)
        user = existing_user(db, invitation.email)
        membership = existing_membership(db, invitation.email)
        if (user and user.role != role) or (membership and membership.role != role):
            raise FeishuError("该邮箱账号角色已变更，请联系管理员。")
        person = target_person(db, InviteInput(
            email=invitation.email, interviewer_id=invitation.interviewer_id,
        ), user) if needs_calendar_grant(invitation) else None
        if role == "Recruiter" and person and (not user or not db.query(
                models.InterviewerAccount).filter_by(user_id=user.id, interviewer_id=person.id).first()):
            raise FeishuError("招聘 HR 账号关联已变更，请重新邀请。")
        keep_department = bool(user and membership and membership.status == "accepted")
        if not user:
            user = models.User(email=invitation.email, name=invitation.name,
                               role=role, company=invitation.company,
                               hashed_password=hash_password(secrets.token_urlsafe(48)),
                               password_login_enabled=False)
            db.add(user)
            db.flush()
        if role == "Interviewer" and not person:
            person = models.Interviewer(name=invitation.name, role_type="Interviewer",
                                        department_id=invitation.department_id)
            db.add(person)
            db.flush()
        if person:
            owner = db.query(models.InterviewerAccount).filter_by(user_id=user.id).first()
            if not owner:
                db.add(models.InterviewerAccount(interviewer_id=person.id, user_id=user.id))
            identity = db.query(models.CalendarIdentity).filter_by(interviewer_id=person.id).first()
            if not identity:
                db.add(models.CalendarIdentity(interviewer_id=person.id, feishu_open_id=open_id))
            elif identity.feishu_open_id != open_id:
                raise FeishuError("该面试官已有其他日历身份，请联系管理员核对。")
            grant = db.query(models.FeishuUserGrant).filter_by(user_id=user.id).first()
            if not grant:
                grant = models.FeishuUserGrant(user_id=user.id)
                db.add(grant)
            grant.app_id, grant.open_id = app_id(), open_id
            save_grant(grant, tokens)
        if not membership:
            membership = models.UserInvitation(email=user.email)
            db.add(membership)
        if not keep_department:
            department_id = person.department_id if person else invitation.department_id
            department = db.query(models.Department).filter_by(id=department_id).first() if department_id else None
            membership.department = department.name if department else None
        membership.name, membership.role, membership.status = user.name, role, "accepted"
        membership.token = secrets.token_hex(24)
        binding = db.query(models.FeishuAccount).filter_by(user_id=user.id).first()
        if not binding:
            binding = models.FeishuAccount(user_id=user.id)
            db.add(binding)
        elif (binding.app_id, binding.open_id) != (app_id(), open_id):
            raise FeishuError("该账号已有其他飞书身份，请联系管理员核对。")
        binding.app_id, binding.open_id, binding.email = app_id(), open_id, user.email
        claimed = db.query(models.FeishuOnboarding).filter_by(
            id=invitation.id, status="pending", token_hash=flow.invitation_hash,
        ).update({"status": "activated", "activated_at": datetime.utcnow(),
                  "interviewer_id": person.id if person else None}, synchronize_session=False)
        if not claimed:
            raise FeishuError("邀请已被使用，请通过飞书登录。")
    else:
        binding = db.query(models.FeishuAccount).filter_by(app_id=app_id(), open_id=open_id).first()
        user = linked_user(db, binding)
        if not user:
            raise FeishuError("该飞书账号尚未激活，请联系管理员发送邀请。")
        if FeishuClient().lookup(user.email) != open_id:
            raise FeishuError("企业邮箱对应的飞书成员已变更，请联系管理员核对。")
    return user


def linked_user(db, binding):
    if not binding:
        return None
    user = db.query(models.User).filter_by(id=binding.user_id).first()
    if not user or user.role not in ROLE_NAMES or binding.email.lower() != (user.email or "").lower():
        return None
    activated = db.query(models.FeishuOnboarding).filter_by(
        email=user.email.lower(), role=user.role, app_id=binding.app_id, open_id=binding.open_id,
    ).filter(models.FeishuOnboarding.activated_at.isnot(None),
             models.FeishuOnboarding.status != "revoked").first()
    if not activated:
        return None
    if user.role == "Interviewer" and not db.query(models.InterviewerAccount).filter_by(user_id=user.id).first():
        return None
    return user


def no_store(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def check_origin(request):
    origin = request.headers.get("origin")
    if origin:
        try:
            expected = public_url()
        except FeishuError as error:
            raise HTTPException(503, str(error))
        if origin != expected:
            raise HTTPException(403, "请从本站页面完成飞书激活和登录。")


def make_router(get_db, get_current_user, check_admin, hash_password, create_access_token):
    router = APIRouter()

    @router.get("/feishu-activate.html")
    def activation_page():
        return no_store(FileResponse("feishu-activate.html"))

    @router.get("/api/settings/feishu/onboarding")
    def directory(db=Depends(get_db), user=Depends(get_current_user)):
        check_admin(user)
        ready = readiness()
        invites = db.query(models.FeishuOnboarding).order_by(models.FeishuOnboarding.id.desc()).all()
        memberships = {row.email.lower(): row for row in db.query(models.UserInvitation).filter(
            models.UserInvitation.role.in_(ROLE_NAMES)).all() if row.email}
        included = set()
        rows = []
        for item in invites:
            account = existing_user(db, item.email)
            grant = db.query(models.FeishuUserGrant).filter_by(user_id=account.id).first() if account else None
            binding = db.query(models.FeishuAccount).filter_by(user_id=account.id).first() if account else None
            identity = db.query(models.CalendarIdentity).filter_by(
                interviewer_id=item.interviewer_id, feishu_open_id=item.open_id
            ).first() if item.interviewer_id else None
            authorized = bool(account and account.role in ("Interviewer", "Recruiter") and binding
                              and identity
                              and binding.app_id == app_id() and binding.open_id == item.open_id
                              and binding.email.lower() == account.email.lower()
                              and grant and grant.app_id == app_id() and grant.open_id == item.open_id
                              and grant.refresh_expires_at > datetime.utcnow() and not grant.refresh_claim
                              and set(SCOPES).issubset(grant.scope.split()))
            if authorized:
                try:
                    key = cipher()
                    key.decrypt(grant.access_token.encode())
                    key.decrypt(grant.refresh_token.encode())
                except (FeishuError, InvalidToken, UnicodeError):
                    authorized = False
            membership = memberships.pop(item.email, None)
            rows.append({"id": item.id, "interviewer_id": item.interviewer_id, "name": item.name,
                         "role": item.role, "membership_id": membership.id if membership else None,
                         "email": item.email, "status": item.status, "delivery_status": item.delivery_status,
                         "calendar_authorized": authorized, "expired": item.expires_at <= datetime.utcnow(),
                         "previously_activated": bool(item.activated_at),
                         "department_id": item.department_id, "error": item.error})
            if item.interviewer_id:
                included.add(item.interviewer_id)
        for person in db.query(models.Interviewer).order_by(models.Interviewer.id).all():
            if person.id in included or person.role_type != "Interviewer":
                continue
            owner = db.query(models.InterviewerAccount).filter_by(interviewer_id=person.id).first()
            account = db.query(models.User).filter_by(id=owner.user_id).first() if owner else None
            membership = memberships.pop(account.email.lower(), None) if account and account.email else None
            rows.append({"id": None, "interviewer_id": person.id, "name": person.name,
                         "role": "Interviewer", "membership_id": membership.id if membership else None,
                         "email": account.email if account else "", "status": "needs_invite",
                         "delivery_status": None, "calendar_authorized": False, "expired": False,
                         "department_id": person.department_id, "error": None})
        departments = [{"id": row.id, "name": row.name, "parent_id": row.parent_id}
                       for row in db.query(models.Department).all()]
        for membership in memberships.values():
            rows.append({"id": None, "interviewer_id": None, "name": membership.name,
                         "email": membership.email, "role": membership.role,
                         "membership_id": membership.id, "status": "needs_invite",
                         "department_id": next((dept["id"] for dept in departments
                                                if dept["name"] == membership.department), None)})
        return no_store(JSONResponse(dict(ready, interviewers=rows, departments=departments,
            configured=configured(), calendar_enabled=os.getenv("FEISHU_CALENDAR_ENABLED", "false").lower() in ("true", "1"),
            notifications_enabled=os.getenv("FEISHU_NOTIFICATIONS_ENABLED", "false").lower() in ("true", "1"))))

    @router.post("/api/settings/feishu/onboarding")
    def create_invitation(item: InviteInput, db=Depends(get_db), user=Depends(get_current_user)):
        check_admin(user)
        return no_store(JSONResponse(invite(db, item, user)))

    @router.post("/api/settings/feishu/onboarding/{item_id}/resend")
    def resend(item_id: int, db=Depends(get_db), user=Depends(get_current_user)):
        check_admin(user)
        row = db.query(models.FeishuOnboarding).filter_by(id=item_id).first()
        if not row:
            raise HTTPException(404, "邀请不存在")
        return no_store(JSONResponse(invite(db, InviteInput(
            email=row.email, name=row.name, department_id=row.department_id,
            interviewer_id=row.interviewer_id, role=row.role,
        ), user)))

    @router.delete("/api/settings/feishu/onboarding/{item_id}")
    def cancel(item_id: int, db=Depends(get_db), user=Depends(get_current_user)):
        check_admin(user)
        updated = db.query(models.FeishuOnboarding).filter_by(
            id=item_id, status="pending", activated_at=None,
        ).update({"status": "revoked", "expires_at": datetime.utcnow()}, synchronize_session=False)
        if not updated:
            raise HTTPException(409, "邀请状态已变更，请刷新后再试。")
        db.commit()
        return no_store(JSONResponse({"detail": "飞书邀请已撤销。"}))

    @router.post("/api/auth/feishu/activate")
    def activate(item: ActivationInput, request: Request, db=Depends(get_db)):
        check_origin(request)
        invitation = valid_invitation(db, item.token)
        url, browser_secret = start_flow(db, invitation)
        response = no_store(JSONResponse({"authorize_url": url}))
        response.set_cookie(COOKIE, browser_secret, max_age=600, secure=True, httponly=True,
                            samesite="lax", path="/api/auth/feishu")
        return response

    @router.get("/api/auth/feishu/login")
    def login(db=Depends(get_db)):
        url, browser_secret = start_flow(db)
        response = no_store(RedirectResponse(url, status_code=303))
        response.set_cookie(COOKIE, browser_secret, max_age=600, secure=True, httponly=True,
                            samesite="lax", path="/api/auth/feishu")
        return response

    @router.get(CALLBACK_PATH)
    def callback(request: Request, state: str = "", code: str = "", error: str = "",
                 db=Depends(get_db)):
        flow = None

        def failure(message):
            if flow and flow.onboarding_id:
                try:
                    invite = db.query(models.FeishuOnboarding).filter_by(id=flow.onboarding_id).first()
                    if invite:
                        account = db.query(models.User).filter_by(email=invite.email).first()
                        db.add(models.UserLoginLog(
                            email=invite.email, user_id=account.id if account else None,
                            event_type="login", result="failure", auth_method="feishu",
                            source_ip=request.client.host if request.client else None,
                            user_agent=request.headers.get("user-agent", "")[:512] or None,
                            detail="飞书 OAuth 授权未完成", is_online=None,
                        ))
                        db.commit()
                except Exception:
                    db.rollback()
            response = no_store(RedirectResponse(
                "/feishu-activate.html?" + urlencode({"error": message}), status_code=303))
            response.delete_cookie(COOKIE, path="/api/auth/feishu", secure=True, httponly=True, samesite="lax")
            return response

        flow = db.query(models.FeishuOAuthFlow).filter_by(state_hash=digest(state)).first() if state else None
        browser_secret = request.cookies.get(COOKIE, "")
        if (not flow or flow.consumed_at or flow.expires_at <= datetime.utcnow()
                or not browser_secret or not hmac.compare_digest(flow.browser_hash, digest(browser_secret))
                or flow.app_id != app_id()):
            return failure("授权会话无效或已过期，请从激活通知重新进入。")
        claimed = db.query(models.FeishuOAuthFlow).filter_by(id=flow.id, consumed_at=None).update(
            {"consumed_at": datetime.utcnow()}, synchronize_session=False)
        db.commit()
        if not claimed:
            return failure("授权会话已被使用，请重新进入。")
        if error or not code:
            return failure("你尚未完成授权，账号未激活；可从飞书通知重新进入。")
        try:
            client = WebApplicationClient(app_id())
            body = client.prepare_request_body(
                code=code, redirect_uri=flow.redirect_uri, code_verifier=flow.verifier,
                include_client_id=True,
            )
            params = dict(parse_qsl(body))
            params["client_secret"] = app_credentials()[1]
            tokens = oauth_request(params)
            if not isinstance(tokens.get("access_token"), str) or not tokens["access_token"]:
                raise FeishuError("飞书未返回身份验证凭证，请重新授权。")
            info = user_info(tokens["access_token"])
            user = finish_account(db, flow, info, tokens, hash_password)
            ticket = secrets.token_urlsafe(32)
            flow.user_id, flow.ticket_hash = user.id, digest(ticket)
            flow.ticket_expires_at = datetime.utcnow() + timedelta(minutes=2)
            db.commit()
        except (FeishuError, HTTPException, IntegrityError) as error:
            db.rollback()
            message = str(error) if isinstance(error, FeishuError) else (
                error.detail if isinstance(error, HTTPException) else "账号归属存在冲突，请联系管理员。")
            return failure(message)
        response = no_store(RedirectResponse("/feishu-activate.html?complete=1", status_code=303))
        response.delete_cookie(COOKIE, path="/api/auth/feishu", secure=True, httponly=True, samesite="lax")
        response.set_cookie(TICKET_COOKIE, ticket, max_age=120, secure=True, httponly=True,
                            samesite="strict", path="/api/auth/feishu/session")
        return response

    @router.post("/api/auth/feishu/session")
    def session(request: Request, db=Depends(get_db)):
        check_origin(request)
        ticket = request.cookies.get(TICKET_COOKIE, "")
        flow = db.query(models.FeishuOAuthFlow).filter_by(ticket_hash=digest(ticket)).first() if ticket else None
        if not flow or not flow.user_id or not flow.ticket_expires_at or flow.ticket_expires_at <= datetime.utcnow():
            raise HTTPException(401, "登录确认已过期，请通过飞书登录。")
        binding = db.query(models.FeishuAccount).filter_by(user_id=flow.user_id, app_id=app_id()).first()
        user = linked_user(db, binding)
        if not user:
            raise HTTPException(401, "账号不可用，请联系管理员。")
        claimed = db.query(models.FeishuOAuthFlow).filter_by(id=flow.id, ticket_hash=digest(ticket)).update(
            {"ticket_hash": None}, synchronize_session=False)
        if not claimed:
            db.rollback()
            raise HTTPException(401, "登录确认已使用，请重新登录。")
        db.add(models.UserLoginLog(
            email=user.email, user_id=user.id, event_type="login", result="success",
            auth_method="feishu", source_ip=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent", "")[:512] or None,
            detail="飞书授权登录成功", is_online=True,
        ))
        db.commit()
        response = no_store(JSONResponse({
            "access_token": create_access_token({"sub": user.email}), "token_type": "bearer",
            "calendar_authorized": bool(flow.onboarding_id and user.role in ("Interviewer", "Recruiter")
                                        and db.query(models.FeishuUserGrant).filter_by(user_id=user.id).first()),
            "password_setup_required": not user.password_login_enabled,
            "user": {"id": user.id, "name": user.name, "email": user.email, "role": user.role, "company": user.company},
        }))
        response.delete_cookie(TICKET_COOKIE, path="/api/auth/feishu/session", secure=True,
                               httponly=True, samesite="strict")
        return response

    return router
