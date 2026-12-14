"""Bootstrap KMS auto-decryption before any module reads secrets from env.

Import this module before touching os.environ for secrets (database.py does
so ahead of reading DATABASE_URL). CONTAINER_ENV selects .env.<environment>
for deployment. ENC(...) entries are decrypted when KMS is enabled; with KMS
disabled or the client missing, local development remains side-effect free.
"""

import os
import re
from pathlib import Path

from dotenv import load_dotenv


def _kms_enabled():
    return os.getenv("KMS_ENABLE", "").strip().lower() == "true"


def init_kms():
    """Load the selected environment file and decrypt ENC(...) values.

    Returns True when decryption ran. A missing package or a KMS outage only
    logs a warning: startup stays alive and healthz keeps reporting the
    degraded dependency, mirroring the database bootstrap behaviour.
    """
    container_env = os.getenv("CONTAINER_ENV", "").strip()
    if container_env:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", container_env):
            raise ValueError("CONTAINER_ENV must be a simple environment name.")
        load_dotenv(Path.cwd() / (".env." + container_env), override=False)
    else:
        load_dotenv(Path.cwd() / ".env.local", override=False)
        load_dotenv(Path.cwd() / ".env", override=False)

    if not _kms_enabled():
        return False

    if os.getenv("KMS_ENVIRONMENT", "").strip().lower() == "sep" and not any(
        os.getenv(name, "").strip() for name in ("FEISHU_APP_ID", "FEISHU_APP_SECRET")
    ):
        os.environ["FEISHU_APP_ID"] = "ENC(1345_secret_key)"
        os.environ["FEISHU_APP_SECRET"] = "ENC(1345_secret_value)"

    try:
        from xueqiu_infra_kms_client.encryptor.auto_decryptor import init_auto_decryptor
    except ImportError:
        print("Warning: xueqiu_infra_kms_client is not installed; skipping KMS decryption.")
        return False

    try:
        init_auto_decryptor()
    except Exception as exc:
        print(f"Warning: KMS auto decryption skipped ({type(exc).__name__}).")
        return False

    print("KMS auto decryption enabled.")
    return True


initialized = init_kms()
