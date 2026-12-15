import base64
import hashlib
import json

import pytest

from app.config import Settings
from tests.conftest import make_meter, make_object, make_period


# --- SEC-01: fail-fast on insecure production config ---
def test_config_rejects_default_secrets_in_production():
    cfg = Settings(
        environment="production",
        session_secret="dev-session-secret-change-me",
        service_token="dev-service-token-change-me",
        dev_auth_enabled=False,
        cookie_secure=True,
    )
    with pytest.raises(RuntimeError) as exc:
        cfg.validate_for_environment()
    assert "SESSION_SECRET" in str(exc.value)


def test_config_rejects_dev_auth_and_insecure_cookie_in_production():
    cfg = Settings(
        environment="production",
        session_secret="x" * 40,
        service_token="y" * 40,
        dev_auth_enabled=True,
        cookie_secure=False,
    )
    with pytest.raises(RuntimeError):
        cfg.validate_for_environment()


def test_config_ok_in_production_with_overrides():
    cfg = Settings(
        environment="production",
        session_secret="x" * 40,
        service_token="y" * 40,
        dev_auth_enabled=False,
        cookie_secure=True,
    )
    cfg.validate_for_environment()  # no raise


def test_config_development_is_lenient():
    Settings(environment="development").validate_for_environment()  # no raise


def test_config_defaults_to_production(monkeypatch):
    """A12-P3-01: без явного RESOURCE_ENVIRONMENT — прод-проверки. Раньше
    дефолт был development, и прод держался только на значении в compose."""
    monkeypatch.delenv("RESOURCE_ENVIRONMENT", raising=False)
    cfg = Settings(_env_file=None)
    assert cfg.environment == "production"
    with pytest.raises(RuntimeError):
        cfg.validate_for_environment()  # встроенные dev-секреты не пройдут


# --- SEC-05: CSRF Origin-check ---
def test_foreign_origin_rejected_on_mutation(admin):
    resp = admin.post(
        "/v1/objects",
        json={"name": "CSRF-объект"},
        headers={"Origin": "https://evil.example"},
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "csrf_origin"


def test_allowed_origin_passes(admin):
    resp = admin.post(
        "/v1/objects",
        json={"name": "Origin-ок"},
        headers={"Origin": "http://localhost:5273"},
    )
    assert resp.status_code == 201


def test_missing_origin_passes(admin):
    # non-browser client (no Origin header) is allowed through
    assert admin.post("/v1/objects", json={"name": "Без-Origin"}).status_code == 201


# --- SEC-07: security headers present ---
def test_security_headers_present(client):
    resp = client.get("/health")
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert "frame-ancestors" in resp.headers["Content-Security-Policy"]
    assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"


# --- SEC-03: forged commit_token cannot bypass validation / write foreign meters ---
def _forge_token(rows: list[dict]) -> str:
    """Токен старой схемы (base64(sha256[:12]+payload)) — атакующий собирал такой сам."""
    source = json.dumps(rows, default=str, sort_keys=True).encode()
    return base64.b64encode(hashlib.sha256(source).digest()[:12] + source).decode()


def _sign_token(rows: list[dict], month: str) -> str:
    """Валидно подписанный (и привязанный к admin/месяцу, A9-P3-3) токен с произвольным содержимым."""
    from sqlalchemy import select

    from app.api.imports import issue_commit_token
    from app.db import SessionLocal
    from app.models import User

    with SessionLocal() as db:
        user = db.execute(select(User).where(User.external_id == "user-resource_admin")).scalar_one()
    return issue_commit_token(user, month, json.loads(json.dumps(rows, default=str)))


def test_forged_commit_token_is_rederived_server_side(admin):
    obj = make_object(admin, "SEC03-объект")
    make_meter(admin, "SEC03-REAL", obj["id"])
    # Период УНИКАЛЬНЫЙ для этого теста: сьют делит одну session-scoped БД, и
    # ассерт «во всём периоде пусто» ниже честен только пока никакой другой
    # тест не пишет показания в тот же месяц (на "2030-01" сюда протекало
    # показание из test_exports_analytics — падало только в полном прогоне).
    make_period(admin, "2035-01")

    # Attacker forges a row: unknown meter_number, errors=[] (claims valid), bogus meter_id.
    forged = [{
        "line": 2,
        "meter_number": "SEC03-GHOST",
        "period": "2035-01",
        "reading_value": "999",
        "read_at": "",
        "note": "",
        "meter_id": "00000000-0000-0000-0000-000000000000",
        "parsed_value": "999",
        "parsed_read_at": None,
        "previous_value": None,
        "consumption": "999",
        "errors": [],
    }]
    # (а) AUD6-P2-16(в): токен старой checksum-схемы клиент собирал сам —
    # теперь он отбивается на подписи, не доходя до разбора.
    resp = admin.post("/v1/imports/readings/commit", json={
        "month": "2035-01", "commit_token": _forge_token(forged),
    })
    assert resp.status_code == 400

    # (б) SEC-03 в силе и для ВАЛИДНО подписанного токена (реплей протухшего
    # preview): сервер пере-выводит строки сам — фантомный счётчик не пишется.
    resp = admin.post("/v1/imports/readings/commit", json={
        "month": "2035-01", "commit_token": _sign_token(forged, "2035-01"),
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["saved"] == 0

    ws = admin.get("/v1/periods/2035-01/worksheet").json()["data"]
    assert all(r["reading"] is None for r in ws["rows"])
