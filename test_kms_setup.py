import sys
import types

import pytest


pytestmark = pytest.mark.no_db

_KMS_MODULE_NAMES = (
    "xueqiu_infra_kms_client",
    "xueqiu_infra_kms_client.encryptor",
    "xueqiu_infra_kms_client.encryptor.auto_decryptor",
)


def _isolate_env(monkeypatch):
    """屏蔽本地 .env（可能已启用 KMS），让用例只受 monkeypatch 显式控制。"""
    import kms_setup

    monkeypatch.setattr(kms_setup, "load_dotenv", lambda *args, **kwargs: None)


def _block_kms_package(monkeypatch):
    # sys.modules 中置 None 是标准语法：后续 from-import 抛 ImportError；
    # 整条模块链都要屏蔽，否则先前真实加载的子模块缓存会绕过顶层拦截
    for name in _KMS_MODULE_NAMES:
        monkeypatch.setitem(sys.modules, name, None)


def _install_fake_kms(monkeypatch, hook):
    package = types.ModuleType("xueqiu_infra_kms_client")
    encryptor = types.ModuleType("xueqiu_infra_kms_client.encryptor")
    auto_decryptor = types.ModuleType("xueqiu_infra_kms_client.encryptor.auto_decryptor")
    auto_decryptor.init_auto_decryptor = hook
    package.encryptor = encryptor
    encryptor.auto_decryptor = auto_decryptor
    for name, module in zip(_KMS_MODULE_NAMES, (package, encryptor, auto_decryptor)):
        monkeypatch.setitem(sys.modules, name, module)


def test_init_kms_disabled_by_default(monkeypatch):
    import kms_setup

    _isolate_env(monkeypatch)
    monkeypatch.delenv("KMS_ENABLE", raising=False)
    assert kms_setup.init_kms() is False


def test_init_kms_loads_container_specific_env_file(monkeypatch):
    import kms_setup

    loaded = []
    monkeypatch.setattr(kms_setup, "load_dotenv", lambda path, **kwargs: loaded.append(path))
    monkeypatch.setattr(kms_setup.Path, "cwd", lambda: kms_setup.Path("workspace"))
    monkeypatch.setenv("CONTAINER_ENV", "sep")
    monkeypatch.delenv("KMS_ENABLE", raising=False)
    assert kms_setup.init_kms() is False
    assert loaded == [kms_setup.Path("workspace/.env.sep")]


def test_init_kms_missing_package(monkeypatch):
    import kms_setup

    _isolate_env(monkeypatch)
    monkeypatch.setenv("KMS_ENABLE", "true")
    _block_kms_package(monkeypatch)
    assert kms_setup.init_kms() is False


def test_init_kms_calls_auto_decryptor(monkeypatch):
    import kms_setup

    _isolate_env(monkeypatch)
    calls = []
    monkeypatch.setenv("KMS_ENABLE", "true")
    _install_fake_kms(monkeypatch, lambda: calls.append(1))
    assert kms_setup.init_kms() is True
    assert len(calls) == 1


def test_init_kms_swallows_client_failure(monkeypatch):
    import kms_setup

    _isolate_env(monkeypatch)

    def boom():
        raise RuntimeError("kms unreachable")

    monkeypatch.setenv("KMS_ENABLE", "true")
    _install_fake_kms(monkeypatch, boom)
    assert kms_setup.init_kms() is False


def test_sep_feishu_kms_references(monkeypatch):
    import os
    import feishu_integration as feishu
    import kms_setup

    _isolate_env(monkeypatch)
    for name in ("1345_secret_key", "1345_secret_value", "FEISHU_APP_ID", "FEISHU_APP_SECRET"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("KMS_ENABLE", "true")
    monkeypatch.setenv("KMS_ENVIRONMENT", "sep")

    def decrypt():
        assert os.environ["FEISHU_APP_ID"] == "ENC(1345_secret_key)"
        assert os.environ["FEISHU_APP_SECRET"] == "ENC(1345_secret_value)"
        assert not feishu.configured()
        os.environ.update(FEISHU_APP_ID="cli_example", FEISHU_APP_SECRET="sample")

    _install_fake_kms(monkeypatch, decrypt)
    assert kms_setup.init_kms()
    assert feishu.app_credentials() == ("cli_example", "sample")
