import ast
from pathlib import Path

import pytest


ROOT = Path(__file__).parent
pytestmark = pytest.mark.no_db
RUNTIME_MODULES = (
    "main.py",
    "database.py",
    "models.py",
    "schemas.py",
    "services.py",
    "calendar_service.py",
    "feishu_integration.py",
    "feishu_onboarding.py",
    "interviewer_identity.py",
    "resume_profile.py",
    "university_profile.py",
    "gemini_client.py",
    "httpx_compat.py",
    "kms_setup.py",
    "dev_server.py",
    "run_tests.py",
)


def test_runtime_modules_parse_as_python_38_and_avoid_builtin_generics():
    builtin_generic_annotations = []
    for name in RUNTIME_MODULES:
        source = (ROOT / name).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=name, feature_version=(3, 8))
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
                if node.value.id in {"list", "dict", "set", "tuple"}:
                    builtin_generic_annotations.append((name, node.lineno, node.value.id))
    assert not builtin_generic_annotations


def test_deployment_artifacts_target_python_38():
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "httpx==0.28.1" in requirements
    assert 'import httpx2 as httpx' in (ROOT / "httpx_compat.py").read_text(encoding="utf-8")
    assert "google-generativeai" not in requirements
    assert "FROM python:3.8-slim" in (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "3.8+" in (ROOT / "bin/start_server.sh").read_text(encoding="utf-8")
    assert "(3, 8)" in (ROOT / "build.sh").read_text(encoding="utf-8")


def test_runtime_has_no_python_39_only_path_api():
    for name in RUNTIME_MODULES:
        source = (ROOT / name).read_text(encoding="utf-8")
        assert ".is_relative_to(" not in source, name
