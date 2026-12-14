"""Enterprise Feishu account verification, free/busy and durable interview delivery."""

import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import object_session

from httpx_compat import httpx
import models


API_ROOT = "https://open.feishu.cn/open-apis"
OPEN_ID = re.compile(r"^ou_[A-Za-z0-9_-]+$")
_tokens = {}
_token_lock = threading.Lock()


def enabled(name):
    return os.getenv(name, "false").lower() in ("true", "1")


def app_credentials():
    snow_secret = (os.getenv("1345_secret_key", "").strip(),
                  os.getenv("1345_secret_value", "").strip())
    pair = snow_secret if any(snow_secret) else (
        os.getenv("FEISHU_APP_ID", "").strip(), os.getenv("FEISHU_APP_SECRET", "").strip()
    )
    if any(value.startswith("ENC(") for value in pair):
        return "", ""
    return pair


def app_id():
    return app_credentials()[0]


def configured():
    return all(app_credentials())


class FeishuError(Exception):
    def __init__(self, message, uncertain=False):
        super().__init__(message)
        self.uncertain = uncertain


def error_hint(code):
    if code == 230013:
        return "目标成员不在飞书应用可用范围内、已被禁用或已离职。请把成员加入应用可用范围并发布版本后重发。"
    return "请核对应用凭据及接口权限。"


class FeishuClient:
    def _post(self, path, body, token=None, params=None, delivery=False):
        operation = {
            "/auth/v3/tenant_access_token/internal": "获取飞书应用令牌",
            "/contact/v3/users/batch_get_id": "按企业邮箱查询飞书成员",
            "/im/v1/messages": "发送飞书通知",
        }.get(path, "调用飞书服务")
        headers = {"Authorization": "Bearer " + token} if token else {}
        try:
            response = httpx.post(
                API_ROOT + path, json=body, params=params, headers=headers,
                timeout=httpx.Timeout(10.0, connect=4.0), follow_redirects=False,
            )
        except Exception:
            raise FeishuError(f"{operation}时连接失败，请检查服务端网络。", uncertain=delivery)
        try:
            data = response.json()
        except ValueError:
            data = None
        if response.status_code != 200 or not isinstance(data, dict):
            code = data.get("code") if isinstance(data, dict) else None
            detail = f"，飞书错误码 {code}" if type(code) is int else ""
            hint = error_hint(code) if type(code) is int else "请核对飞书接口状态。"
            raise FeishuError(f"{operation}失败（HTTP {response.status_code}{detail}）。{hint}",
                              uncertain=delivery and response.status_code >= 500)
        if type(data.get("code")) is not int:
            raise FeishuError("飞书返回格式异常。", uncertain=delivery)
        if data["code"] != 0:
            # Upstream errors can contain tokens or personal information.
            raise FeishuError(f"{operation}失败（飞书错误码 {data['code']}）。{error_hint(data['code'])}")
        return data

    def token(self):
        key = app_credentials()
        if not all(key):
            raise FeishuError("飞书企业应用尚未配置。")
        with _token_lock:
            cached = _tokens.get(key)
            if cached and cached[1] > time.monotonic():
                return cached[0]
            result = self._post("/auth/v3/tenant_access_token/internal",
                                {"app_id": key[0], "app_secret": key[1]})
            token, expiry = result.get("tenant_access_token"), result.get("expire")
            if not isinstance(token, str) or not token or type(expiry) is not int or expiry < 120:
                raise FeishuError("飞书应用令牌响应无效。")
            _tokens.clear()
            _tokens[key] = (token, time.monotonic() + expiry - 90)
            return token

    def request(self, path, body, delivery=False, user_token=None):
        return self._post(path, body, user_token or self.token(), {"user_id_type": "open_id"}
                          if path != "/im/v1/messages" else {"receive_id_type": "open_id"},
                          delivery=delivery).get("data")

    def lookup(self, email):
        result = self.request("/contact/v3/users/batch_get_id", {"emails": [email]})
        users = result.get("user_list") if isinstance(result, dict) else None
        if not isinstance(users, list) or len(users) != 1:
            raise FeishuError("未匹配到唯一飞书成员，请检查企业邮箱及应用可见范围。")
        user = users[0]
        if (not isinstance(user, dict) or
                str(user.get("email", "")).strip().lower() != email.strip().lower() or
                not OPEN_ID.fullmatch(str(user.get("user_id", "")))):
            raise FeishuError("飞书成员身份校验失败，未建立关联。")
        status = user.get("status") or {}
        if not isinstance(status, dict):
            raise FeishuError("飞书成员状态无效，未建立关联。")
        if status.get("is_resigned") or status.get("is_frozen") or status.get("is_exited"):
            raise FeishuError("该飞书成员已离职或停用，无法关联。")
        return user["user_id"]


def local_account(db, person_id):
    owner = db.query(models.InterviewerAccount).filter_by(interviewer_id=person_id).first()
    user = db.query(models.User).filter_by(id=owner.user_id).first() if owner else None
    if not user or user.role not in ("Interviewer", "Recruiter"):
        raise FeishuError("请先绑定有效的面试官登录账号。")
    return user


def verified_account(db, person_id):
    user = local_account(db, person_id)
    row = db.query(models.FeishuAccount).filter_by(user_id=user.id).first()
    if (not row or row.app_id != app_id() or
            row.email.strip().lower() != (user.email or "").strip().lower()):
        raise FeishuError("飞书账号未关联或企业应用、邮箱已变更，请重新确认关联。")
    return row


def online_interview_event(candidate_id, person_ids, start, end):
    from calendar_service import SHANGHAI
    from urllib.parse import quote, urlsplit
    calendar = os.getenv("FEISHU_INTERVIEW_CALENDAR_ID", "").strip()
    if not calendar:
        raise HTTPException(503, "请先配置招聘日历 FEISHU_INTERVIEW_CALENDAR_ID 并授予应用日程写权限。")
    key = uuid.uuid5(uuid.NAMESPACE_URL, f"{app_id()}:{calendar}:{candidate_id}:{sorted(person_ids)}:{start}:{end}")
    def stamp(value):
        return {"timestamp": str(int(value.replace(tzinfo=SHANGHAI).timestamp())), "timezone": "Asia/Shanghai"}
    client = FeishuClient()
    try:
        response = client._post("/calendar/v4/calendars/" + quote(calendar, safe="") + "/events",
            {"summary": "招聘面试", "start_time": stamp(start), "end_time": stamp(end),
             "visibility": "private", "vchat": {"vc_type": "vc"}},
            client.token(), {"idempotency_key": str(key)}, delivery=True)
    except FeishuError as error:
        raise HTTPException(503, "飞书日程结果待核对，请先查看招聘日历。" if error.uncertain else str(error))
    event = (response.get("data") or {}).get("event") or {}
    link = (event.get("vchat") or {}).get("meeting_url") or ""
    if not event.get("event_id") or urlsplit(link).scheme != "https" or not urlsplit(link).hostname:
        raise HTTPException(502, "飞书未返回完整会议链接，请先核对招聘日历，勿重复安排。")
    return event["event_id"], link


class FeishuCalendarProvider:
    @staticmethod
    def _parse_time(value):
        if not isinstance(value, str):
            raise ValueError("Invalid time")
        value = re.sub(r"([.,]\d{6})\d+(?=Z|[+-]\d\d:\d\d$)", r"\1", value)
        return datetime.fromisoformat(value.replace("Z", "+00:00"))

    def busy_intervals(self, identity, start, end):
        from calendar_service import BusyInterval
        db = object_session(identity)
        account = verified_account(db, identity.interviewer_id)
        if account.open_id != identity.feishu_open_id:
            raise FeishuError("飞书日历身份与已确认账号不一致。")
        from feishu_onboarding import calendar_token
        token = calendar_token(db, account)
        def query(window_start):
            result = FeishuClient().request("/calendar/v4/freebusy/list", {
                "user_id": account.open_id, "time_min": window_start.isoformat(), "time_max": end.isoformat(),
            }, user_token=token)
            return result.get("freebusy_list") if isinstance(result, dict) else None

        rows = query(start)
        if rows is None:
            rows = query(start - timedelta(days=3))
        if not isinstance(rows, list):
            raise FeishuError("飞书忙闲列表缺失或格式异常（类型 %s）。" % type(rows).__name__)
        intervals = []
        for row in rows:
            try:
                first = self._parse_time(row["start_time"])
                last = self._parse_time(row["end_time"])
                if first.tzinfo is None or last.tzinfo is None or last <= first:
                    raise ValueError()
            except (KeyError, TypeError, ValueError, AttributeError):
                raise FeishuError("飞书忙闲时间格式无效。")
            if first < end and last > start:
                intervals.append(BusyInterval(first, last))
        return intervals


def queue_invitation(db, interview):
    if not enabled("FEISHU_NOTIFICATIONS_ENABLED"):
        return
    try:
        account = verified_account(db, interview.interviewer_id)
    except FeishuError:
        return
    text = (
        "面试邀约\n候选人：{name}\n职位：{job}\n面试官：{person}\n"
        "时间：{start} - {end}（北京时间）\n地点：{location}\n"
        "请在 Aura 查看面试详情。本消息不代表已创建飞书日程。"
    ).format(name=interview.candidate.name, job=interview.job_title,
             person=interview.interviewer_name,
             start=interview.start_time.strftime("%Y-%m-%d %H:%M"),
             end=interview.end_time.strftime("%Y-%m-%d %H:%M"), location=interview.meeting_url or interview.location)
    db.add(models.FeishuDelivery(
        interview_id=interview.id, app_id=account.app_id, open_id=account.open_id,
        uuid=str(uuid.uuid4()), content=json.dumps({"text": text}, ensure_ascii=False),
        status="pending",
    ))


def delivery_status(db, interview):
    row = db.query(models.FeishuDelivery).filter_by(interview_id=interview.id).first()
    if not row:
        can_send = False
        if enabled("FEISHU_NOTIFICATIONS_ENABLED") and configured() and interview.status == "已安排":
            try:
                verified_account(db, interview.interviewer_id)
                can_send = True
            except FeishuError:
                pass
        can_send = can_send and interview.candidate and interview.candidate.stage not in ("已淘汰", "已归档", "淘汰", "归档")
        return {"status": "not_sent", "message": "尚未推送飞书邀约，请核对通知开关及账号关联。", "can_retry": bool(can_send)}
    messages = {
        "pending": "飞书邀约待发送。", "sending": "飞书邀约正在发送或结果待核对，请勿重复安排面试。",
        "sent": "飞书邀约已发送；未创建飞书日程。",
        "failed": row.error or "飞书邀约发送失败，面试已保留。",
        "unknown": "发送结果待确认，请先核对面试官飞书消息。",
    }
    retry = row.status in ("pending", "failed", "unknown")
    if row.status == "unknown" and row.first_attempt_at:
        retry = datetime.utcnow() - row.first_attempt_at < timedelta(minutes=50)
    retry = retry and interview.status == "已安排" and enabled("FEISHU_NOTIFICATIONS_ENABLED")
    retry = retry and interview.candidate and interview.candidate.stage not in ("已淘汰", "已归档", "淘汰", "归档")
    return {"status": row.status, "message": messages.get(row.status, "发送状态待确认。"),
            "can_retry": bool(retry), "message_id": row.message_id,
            "attempts": row.attempts}


def send_invitation(db, interview):
    state = delivery_status(db, interview)
    if state["status"] == "sent":
        return state
    if not state["can_retry"]:
        return state
    row = db.query(models.FeishuDelivery).filter_by(interview_id=interview.id).first()
    if not row:
        return state
    original_status = row.status
    try:
        account = verified_account(db, interview.interviewer_id)
        if (account.app_id, account.open_id) != (row.app_id, row.open_id):
            raise FeishuError("关联账号已变更，原收件人待管理员核对，未重发。")
        # Resolve the token before claiming; a token failure cannot have delivered a message.
        token = FeishuClient().token()
    except FeishuError as error:
        db.query(models.FeishuDelivery).filter_by(id=row.id, status=original_status).update({
            "status": "unknown" if original_status == "unknown" else "failed", "error": str(error),
        }, synchronize_session=False)
        db.commit()
        db.expire_all()
        return delivery_status(db, interview)
    claimed = db.query(models.FeishuDelivery).filter_by(id=row.id, status=original_status).update({
        "status": "sending", "attempts": models.FeishuDelivery.attempts + 1,
        "first_attempt_at": row.first_attempt_at or datetime.utcnow(),
    }, synchronize_session=False)
    db.commit()
    if not claimed:
        db.expire_all()
        return delivery_status(db, interview)
    db.refresh(row)
    try:
        result = FeishuClient()._post("/im/v1/messages", {
            "receive_id": row.open_id, "msg_type": "text", "content": row.content, "uuid": row.uuid,
        }, token, {"receive_id_type": "open_id"}, delivery=True)
        message = result.get("data")
        message_id = message.get("message_id") if isinstance(message, dict) else None
        if not isinstance(message_id, str) or not message_id:
            raise FeishuError("飞书未返回消息编号，结果待核对。", uncertain=True)
        row.status, row.message_id, row.error = "sent", message_id, None
    except FeishuError as error:
        row.status = "unknown" if error.uncertain or original_status == "unknown" else "failed"
        row.error = str(error)
    db.commit()
    return delivery_status(db, interview)


class BindingConfirm(BaseModel):
    user_id: int = Field(gt=0)
    open_id: str = Field(min_length=4, max_length=255, pattern=r"^ou_[A-Za-z0-9_-]+$")
    app_id: str = Field(min_length=1, max_length=100)
    email: str = Field(min_length=3, max_length=255)


def make_router(get_db, get_current_user, check_admin, can_access_candidate):
    router = APIRouter()

    @router.get("/api/settings/feishu")
    def settings(db=Depends(get_db), user=Depends(get_current_user)):
        check_admin(user)
        rows = []
        for person in db.query(models.Interviewer).order_by(models.Interviewer.id).all():
            try:
                account = local_account(db, person.id)
            except FeishuError:
                account = None
            binding = db.query(models.FeishuAccount).filter_by(user_id=account.id).first() if account else None
            valid = bool(binding and binding.app_id == app_id() and
                         binding.email.lower() == (account.email or "").lower())
            rows.append({"id": person.id, "name": person.name,
                         "user_id": account.id if account else None,
                         "email": account.email if account else None,
                         "open_id": binding.open_id if binding else None,
                         "status": "bound" if valid else ("stale" if binding else "unbound")})
        return {"configured": configured(), "app_id": app_id(),
                "calendar_enabled": enabled("FEISHU_CALENDAR_ENABLED"),
                "notifications_enabled": enabled("FEISHU_NOTIFICATIONS_ENABLED"), "interviewers": rows}

    @router.post("/api/settings/interviewers/{person_id}/feishu/lookup")
    def lookup(person_id: int, db=Depends(get_db), user=Depends(get_current_user)):
        check_admin(user)
        try:
            account = local_account(db, person_id)
            identity = FeishuClient().lookup(account.email)
        except FeishuError as error:
            raise HTTPException(503, str(error))
        return {"user_id": account.id, "email": account.email, "open_id": identity, "app_id": app_id()}

    @router.put("/api/settings/interviewers/{person_id}/feishu")
    def bind(person_id: int, item: BindingConfirm, db=Depends(get_db), user=Depends(get_current_user)):
        check_admin(user)
        try:
            account = local_account(db, person_id)
            if item.user_id != account.id or item.app_id != app_id() or item.email != account.email:
                raise HTTPException(409, "账号或应用已变更，请重新查找。")
            if FeishuClient().lookup(account.email) != item.open_id:
                raise HTTPException(409, "飞书账号已变更，请重新查找并确认。")
        except FeishuError as error:
            raise HTTPException(503, str(error))
        row = db.query(models.FeishuAccount).filter_by(user_id=account.id).first()
        if not row:
            row = models.FeishuAccount(user_id=account.id)
            db.add(row)
        row.app_id, row.open_id, row.email = app_id(), item.open_id, account.email
        identity = db.query(models.CalendarIdentity).filter_by(interviewer_id=person_id).first()
        if not identity:
            identity = models.CalendarIdentity(interviewer_id=person_id)
            db.add(identity)
        identity.feishu_open_id = item.open_id
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "该飞书成员已关联其他账号，请先核对原关联。")
        return {"status": "bound"}

    @router.delete("/api/settings/interviewers/{person_id}/feishu")
    def unbind(person_id: int, db=Depends(get_db), user=Depends(get_current_user)):
        check_admin(user)
        try:
            account = local_account(db, person_id)
        except FeishuError as error:
            raise HTTPException(409, str(error))
        db.query(models.FeishuAccount).filter_by(user_id=account.id).delete()
        db.query(models.CalendarIdentity).filter_by(interviewer_id=person_id).delete()
        db.commit()
        return {"ok": True}

    def authorized_interview(db, user, interview_id, write=False):
        interview = db.query(models.Interview).filter_by(id=interview_id).first()
        if not interview:
            raise HTTPException(404, "面试不存在")
        allowed = user.role in ("Admin", "SuperAdmin", "Recruiter", "HiringManager")
        allowed = allowed and interview.candidate and can_access_candidate(db, interview.candidate, user)
        if not write and user.role == "Interviewer":
            owner = db.query(models.InterviewerAccount).filter_by(user_id=user.id).first()
            allowed = bool(owner and interview.interviewer_id == owner.interviewer_id)
        if not allowed:
            raise HTTPException(403, "无权查看或推送该面试的飞书邀约")
        return interview

    @router.get("/api/interviews/{interview_id}/feishu-notification")
    def notification(interview_id: int, db=Depends(get_db), user=Depends(get_current_user)):
        interview = authorized_interview(db, user, interview_id)
        return delivery_status(db, interview)

    @router.post("/api/interviews/{interview_id}/feishu-notification/retry")
    def retry(interview_id: int, db=Depends(get_db), user=Depends(get_current_user)):
        interview = authorized_interview(db, user, interview_id, write=True)
        if not delivery_status(db, interview)["can_retry"]:
            return delivery_status(db, interview)
        if not db.query(models.FeishuDelivery).filter_by(interview_id=interview.id).first():
            queue_invitation(db, interview)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
        return send_invitation(db, interview)

    return router
