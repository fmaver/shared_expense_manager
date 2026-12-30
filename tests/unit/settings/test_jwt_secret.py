"""The JWT signing key comes from the environment and is never a guessable value."""

import subprocess
import sys

import pytest
from fastapi import HTTPException
from jose import jwt

from template.service_layer import auth_service
from template.settings.jwt_settings import load_jwt_secret_key

STRONG_KEY = "k" * 64


def test_uses_the_configured_key(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", f" {STRONG_KEY}\n")
    assert load_jwt_secret_key() == STRONG_KEY


@pytest.mark.parametrize("value", [None, "", "your-secret-key", "k" * 31])
def test_a_missing_or_weak_key_is_replaced_by_a_random_one(monkeypatch, caplog, value):
    if value is None:
        monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    else:
        monkeypatch.setenv("JWT_SECRET_KEY", value)

    first, second = load_jwt_secret_key(), load_jwt_secret_key()

    assert first != second
    assert len(first) >= 32
    assert "JWT_SECRET_KEY" in caplog.text
    assert first not in caplog.text


def test_a_token_signed_with_the_old_public_key_is_rejected():
    forged = jwt.encode({"sub": "someone@example.com"}, "your-secret-key", algorithm="HS256")
    with pytest.raises(HTTPException) as error:
        auth_service.get_current_member(token=forged, db=None)
    assert error.value.status_code == 401


def test_the_app_signs_with_the_configured_key():
    code = "from template.service_layer import auth_service; print(auth_service.SECRET_KEY)"
    env = {
        "JWT_SECRET_KEY": STRONG_KEY,
        "DATABASE_ENV": "PROD",
        "DATABASE_URL": "postgresql://postgres:postgres@localhost:5432/unused",
    }
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == STRONG_KEY
