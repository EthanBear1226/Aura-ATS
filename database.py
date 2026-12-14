from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
import os
from dotenv import load_dotenv

# KMS 解密须先于 DATABASE_URL 等敏感配置的读取（kms_setup 内部自带 load_dotenv）
import kms_setup

load_dotenv()

raw_url = os.getenv("DATABASE_URL")

# 如果没有配置 DATABASE_URL，尝试读取 Zeabur 原生注入的 MySQL 环境变量
if not raw_url and os.getenv("MYSQL_HOST"):
    mysql_user = os.getenv("MYSQL_USER", "root")
    mysql_password = os.getenv("MYSQL_PASSWORD", "")
    mysql_host = os.getenv("MYSQL_HOST")
    mysql_port = os.getenv("MYSQL_PORT", "3306")
    mysql_db = os.getenv("MYSQL_DATABASE", "aura_db")
    if os.getenv("CONTAINER_ENV") == "sep" and any(
        not value or value.startswith("ENC(")
        for value in (os.getenv("MYSQL_USER"), mysql_password)
    ):
        raise RuntimeError("SEP MySQL credentials missing or unresolved; check KMS authorization.")
    raw_url = URL.create(
        "mysql+pymysql", username=mysql_user, password=mysql_password, host=mysql_host,
        port=int(mysql_port), database=mysql_db, query={"charset": "utf8mb4"},
    ).render_as_string(hide_password=False)

# 兜底使用本地 SQLite
if not raw_url:
    raw_url = "sqlite:///./aura_db.db"

# 处理 Zeabur 提供的默认 MySQL 连接串 (mysql:// 替换为 mysql+pymysql://)
if raw_url.startswith("mysql://"):
    raw_url = raw_url.replace("mysql://", "mysql+pymysql://", 1)
# 处理可能的 Postgres 协议
elif raw_url.startswith("postgres://"):
    raw_url = raw_url.replace("postgres://", "postgresql://", 1)

SQLALCHEMY_DATABASE_URL = raw_url

# 如果是 MySQL，在创建主引擎前，先确保数据库本身存在
if SQLALCHEMY_DATABASE_URL.startswith("mysql+pymysql://") and os.getenv("CONTAINER_ENV") != "sep":
    try:
        from sqlalchemy.engine import make_url
        import pymysql

        parsed_url = make_url(SQLALCHEMY_DATABASE_URL)
        database_name = parsed_url.database
        if database_name:
            connection = pymysql.connect(
                host=parsed_url.host or "localhost",
                port=parsed_url.port or 3306,
                user=parsed_url.username or "root",
                password=parsed_url.password or "",
                charset="utf8mb4",
                autocommit=True,
            )
            try:
                with connection.cursor() as cursor:
                    safe_database_name = database_name.replace("`", "``")
                    cursor.execute(
                        f"CREATE DATABASE IF NOT EXISTS `{safe_database_name}` "
                        "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                    )
                print("Successfully ensured MySQL database exists.")
            finally:
                connection.close()
    except Exception as e:
        print(f"Warning: Failed to ensure MySQL database exists: {e}")

engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    # sqlite 需要 check_same_thread=False
    connect_args={"check_same_thread": False} if "sqlite" in SQLALCHEMY_DATABASE_URL else {}
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def auto_migrate_columns():
    """自动检测并补齐新版本迭代中增加的数据库字段并升级演示数据质量"""
    from sqlalchemy import text
    from sqlalchemy import inspect
    with engine.connect() as conn:
        inspector = inspect(conn)
        if inspector.has_table("interviews"):
            interview_columns = {column["name"] for column in inspector.get_columns("interviews")}
            if "interview_type" not in interview_columns:
                conn.execute(text("ALTER TABLE interviews ADD COLUMN interview_type VARCHAR(30) NOT NULL DEFAULT 'onsite'"))
                conn.commit()
            if "meeting_url" not in interview_columns:
                conn.execute(text("ALTER TABLE interviews ADD COLUMN meeting_url TEXT NULL"))
                conn.commit()
            if "feishu_event_id" not in interview_columns:
                conn.execute(text("ALTER TABLE interviews ADD COLUMN feishu_event_id VARCHAR(255) NULL"))
                conn.commit()
        if inspector.has_table("feishu_onboarding") and not any(
            column["name"] == "role" for column in inspector.get_columns("feishu_onboarding")
        ):
            conn.execute(text(
                "ALTER TABLE feishu_onboarding ADD COLUMN role VARCHAR(50) NOT NULL DEFAULT 'Interviewer'"
            ))
            conn.commit()
        if inspector.has_table("jobs") and not any(
            column["name"] == "created_by_user_id" for column in inspector.get_columns("jobs")
        ):
            conn.execute(text("ALTER TABLE jobs ADD COLUMN created_by_user_id INTEGER NULL"))
            conn.commit()
        if inspector.has_table("users") and not any(
            column["name"] == "password_login_enabled" for column in inspector.get_columns("users")
        ):
            conn.execute(text("ALTER TABLE users ADD COLUMN password_login_enabled BOOLEAN NOT NULL DEFAULT TRUE"))
            conn.commit()
        if inspector.has_table("candidates") and not any(
            column["name"] == "job_id" for column in inspector.get_columns("candidates")
        ):
            conn.execute(text("ALTER TABLE candidates ADD COLUMN job_id INTEGER NULL"))
            if inspector.has_table("jobs"):
                conn.execute(text(
                    "UPDATE candidates SET job_id = (SELECT MIN(jobs.id) FROM jobs "
                    "WHERE jobs.title = candidates.job HAVING COUNT(*) = 1)"
                ))
            conn.commit()
        try:
            existing_tables = set(inspect(conn).get_table_names())
            if "user_login_logs" in existing_tables:
                login_columns = {column["name"] for column in inspect(conn).get_columns("user_login_logs")}
                login_migrations = (
                    ("user_id", "INTEGER NULL"),
                    ("event_type", "VARCHAR(30) NOT NULL DEFAULT 'legacy'"),
                    ("result", "VARCHAR(20) NOT NULL DEFAULT 'unknown'"),
                    ("auth_method", "VARCHAR(30) NOT NULL DEFAULT 'unknown'"),
                    ("source_ip", "VARCHAR(64) NULL"),
                    ("user_agent", "VARCHAR(512) NULL"),
                    ("detail", "VARCHAR(255) NULL"),
                )
                for column_name, column_type in login_migrations:
                    if column_name not in login_columns:
                        conn.execute(text(
                            "ALTER TABLE user_login_logs ADD COLUMN " + column_name + " " + column_type
                        ))
                        conn.commit()
                        login_columns.add(column_name)
                        print("Auto migration: added user_login_logs." + column_name)
                existing_indexes = {index["name"] for index in inspect(conn).get_indexes("user_login_logs")}
                for index_name, column_name in (
                    ("ix_user_login_logs_user_id", "user_id"),
                    ("ix_user_login_logs_login_time", "login_time"),
                    ("ix_user_login_logs_event_type", "event_type"),
                    ("ix_user_login_logs_result", "result"),
                ):
                    if index_name not in existing_indexes:
                        conn.execute(text(
                            "CREATE INDEX " + index_name + " ON user_login_logs (" + column_name + ")"
                        ))
                        conn.commit()
        except Exception as exc:
            print(f"Warning: login audit migration skipped: {exc}")

        # 1. 补齐 offer_approval_instances.offer_details 字段
        try:
            conn.execute(text("ALTER TABLE offer_approval_instances ADD COLUMN offer_details JSON"))
            conn.commit()
            print("Auto migration: added offer_details to offer_approval_instances")
        except Exception:
            pass

        interview_columns = [
            ("professional_score", "INTEGER"),
            ("communication_score", "INTEGER"),
            ("business_score", "INTEGER"),
            ("collaboration_score", "INTEGER"),
            ("potential_score", "INTEGER"),
            ("interviewer_notes", "TEXT"),
            ("feedback_revision_count", "INTEGER DEFAULT 0 NOT NULL"),
            ("feedback_submitted_at", "DATETIME"),
            ("feedback_updated_at", "DATETIME"),
            ("feedback_submitted_by", "VARCHAR(100)"),
        ]
        for column_name, column_type in interview_columns:
            try:
                conn.execute(text(f"ALTER TABLE interviews ADD COLUMN {column_name} {column_type}"))
                conn.commit()
                print(f"Auto migration: added interviews.{column_name}")
            except Exception:
                pass

        # 2. 升级公开演示职位的完整高保真 JD (岗位职责、任职要求、团队介绍、薪资福利、投递说明)
        try:
            full_jd = """<div class="job-rich-detail">
<div style="margin-bottom: 20px;">
    <h3 style="font-size: 16px; font-weight: 700; color: #1f2329; margin-bottom: 8px;">🌟 关于团队与业务</h3>
    <p style="color: #4e5969; line-height: 1.8; font-size: 14px;">我们是核心技术研发团队，致力于构建下一代企业级智能化招聘管理系统 (ATS) 与人才大模型基础设施。团队技术氛围浓厚，鼓励创新与极客精神，提供广阔的业务成长空间与极具竞争力的薪酬回报。</p>
</div>

<div style="margin-bottom: 20px;">
    <h3 style="font-size: 16px; font-weight: 700; color: #1f2329; margin-bottom: 8px;">📋 岗位职责</h3>
    <ul style="color: #4e5969; line-height: 1.8; font-size: 14px; padding-left: 20px;">
        <li>负责企业级招聘工作台核心业务模块的设计、核心代码编写与架构持续演进；</li>
        <li>深度参与大语言模型 (LLM) 在候选人履历深度解析、智能人岗匹配、AI 面试试卷生成等前沿场景的落地应用；</li>
        <li>主导复杂业务流转系统的性能优化与高可用治理，保障系统在高并发场景下的极致响应与数据安全；</li>
        <li>与产品、算法、HR 业务专家深度协同，持续打磨用户体验，推进工程交付的高质量落地。</li>
    </ul>
</div>

<div style="margin-bottom: 20px;">
    <h3 style="font-size: 16px; font-weight: 700; color: #1f2329; margin-bottom: 8px;">🎯 任职要求</h3>
    <ul style="color: #4e5969; line-height: 1.8; font-size: 14px; padding-left: 20px;">
        <li>本科及以上学历，计算机、软件工程或相关理工科专业背景；</li>
        <li>熟练掌握 Python / FastAPI 或现代后端开发技术栈，具备扎实的计算机基础、数据结构与算法功底；</li>
        <li>熟悉关系型数据库 (MySQL / PostgreSQL / SQLite) 及常用 NoSQL，具备优秀的 SQL 调优与架构设计能力；</li>
        <li>熟悉常用分布式组件与微服务架构，对高并发、高可用系统设计有深刻理解与实战经验；</li>
        <li>具备强烈的责任心、优秀的沟通协作能力与自驱力，对 AI 与新技术保持敏锐好奇心。</li>
    </ul>
</div>

<div style="margin-bottom: 20px;">
    <h3 style="font-size: 16px; font-weight: 700; color: #1f2329; margin-bottom: 8px;">🎁 福利待遇</h3>
    <ul style="color: #4e5969; line-height: 1.8; font-size: 14px; padding-left: 20px;">
        <li>全额六险一金 + 补充商业医疗保险；</li>
        <li>标配 MacBook Pro + 4K 超清显示器；</li>
        <li>弹性工作制，年度带薪年假，定期高品质体检，丰富节日礼品与下午茶。</li>
    </ul>
</div>

<div style="margin-bottom: 12px;">
    <h3 style="font-size: 16px; font-weight: 700; color: #1f2329; margin-bottom: 8px;">📮 投递说明</h3>
    <p style="color: #4e5969; line-height: 1.8; font-size: 14px;">请直接在下方上传您的 PDF 格式简历附件，系统将在 0 秒内完成履历安全接收与智能解析，HR 团队将在 1-3 个工作日内给予明确反馈。</p>
</div>
</div>"""
            # 检查是否有脏数据或者空描述的 job，自动为其补充完整大厂 JD
            conn.execute(
                text("UPDATE jobs SET description = :jd, title = CASE WHEN title = '1' OR title = 'asd' THEN '高级全栈开发工程师' ELSE title END, location = CASE WHEN location IS NULL OR location = '' THEN '北京' ELSE location END, salary_range = CASE WHEN salary_range IS NULL OR salary_range = '' THEN '25k-40k' ELSE salary_range END, experience = CASE WHEN experience IS NULL OR experience = '' THEN '3-5年' ELSE experience END WHERE description IS NULL OR description = 'asd' OR LENGTH(description) < 30"),
                {"jd": full_jd}
            )
            conn.commit()
            print("Auto seeding: initialized high quality JD for demo jobs")
        except Exception as e:
            if "no such table" not in str(e).lower():
                print(f"Auto seeding skipped: {e}")

# 立即执行一次自动平滑迁移与数据初始化
try:
    auto_migrate_columns()
except Exception as e:
    print(f"Warning: auto migration skipped: {e}")
