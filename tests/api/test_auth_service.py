from datetime import timedelta
from uk_management_bot.api.auth.service import (
    create_access_token, verify_access_token,
    create_mfa_token, verify_mfa_token,
    hash_password, verify_password,
    verify_twa_init_data,
)


def test_access_token_roundtrip():
    token = create_access_token(user_id=42, roles=["manager"])
    payload = verify_access_token(token)
    assert payload["sub"] == "42"
    assert payload["roles"] == ["manager"]


def test_expired_token_returns_none():
    token = create_access_token(user_id=1, roles=["applicant"], expires_delta=timedelta(seconds=-1))
    assert verify_access_token(token) is None


def test_password_hash_and_verify():
    hashed = hash_password("MySecret123")
    assert verify_password("MySecret123", hashed) is True
    assert verify_password("WrongPassword", hashed) is False


def test_verify_password_handles_malformed_hash():
    """A corrupted password_hash in DB (shell-escape strip, manual edit, bad
    seed migration) must produce a failed-credential result, NOT a 500 from
    leaked bcrypt ValueError. Found during INT-120 prod smoke 2026-05-25:
    psql -c with shell-escaped $ stripped the prefix, leaving "b2.WVBA..."
    instead of "$2b$12$Y4Xb.WVBA..." — login_password then 500'd on every
    attempt."""
    # No prefix → bcrypt raises ValueError("Invalid salt")
    assert verify_password("anything", "b2.WVBA.no.prefix") is False
    # Empty string → bcrypt raises ValueError
    assert verify_password("anything", "") is False
    # Random garbage
    assert verify_password("anything", "not-a-bcrypt-hash-at-all") is False


def test_mfa_token_rejected_as_access_token():
    """SEC-01 (audit #4): mfa_token is signed with the same SECRET_KEY and
    carries `sub`, so before the fix verify_access_token accepted it as a full
    access token — /login returns mfa_token BEFORE the Telegram OTP step,
    letting a password-only attacker call any API for 5 minutes and bypass
    the second factor entirely. Purpose-scoped tokens must be rejected."""
    mfa_token = create_mfa_token(user_id=42)
    assert verify_access_token(mfa_token) is None


def test_mfa_token_still_valid_for_mfa_verification():
    """The purpose check must not break the legitimate MFA flow."""
    mfa_token = create_mfa_token(user_id=42)
    assert verify_mfa_token(mfa_token) == 42


def test_access_token_still_accepted_after_purpose_check():
    """Regular access tokens carry no `purpose` claim and must keep working."""
    token = create_access_token(user_id=7, roles=["applicant"])
    payload = verify_access_token(token)
    assert payload is not None
    assert payload["sub"] == "7"


def test_twa_init_data_invalid_hash():
    result = verify_twa_init_data("user=%7B%22id%22%3A123%7D&hash=badhash", "fake_bot_token")
    assert result is None


# ── A14-04: свежесть и состав данных входа через Telegram ──────────────────

_BOT = "123456:test-bot-token"


def _twa_init_data(*, age: int = 0, with_user: bool = True, extra: dict | None = None) -> str:
    """initData, подписанная как это делает Telegram для Mini App."""
    import hmac
    import json
    import time
    from urllib.parse import urlencode

    fields = {"auth_date": str(int(time.time()) - age), "query_id": "q"}
    if with_user:
        fields["user"] = json.dumps({"id": 555, "first_name": "T"})
    fields.update(extra or {})
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.digest(b"WebAppData", _BOT.encode(), "sha256")
    fields["hash"] = hmac.digest(secret, check.encode(), "sha256").hex()
    return urlencode(fields)


def test_twa_init_data_valid_returns_user():
    assert verify_twa_init_data(_twa_init_data(), _BOT)["id"] == 555


def test_twa_init_data_small_clock_skew_is_tolerated():
    """Часы сервера могут отставать от Telegram на секунды — это не отказ."""
    assert verify_twa_init_data(_twa_init_data(age=-30), _BOT) is not None


def test_twa_init_data_from_future_is_rejected():
    """Проверялось только «не старше»: дата из будущего жила бы неограниченно."""
    assert verify_twa_init_data(_twa_init_data(age=-86400), _BOT) is None


def test_twa_init_data_stale_is_rejected():
    assert verify_twa_init_data(_twa_init_data(age=3600), _BOT) is None


def test_twa_init_data_without_user_is_rejected():
    """Без поля `user` разбирался корень строки, и `id` брался оттуда."""
    assert verify_twa_init_data(_twa_init_data(with_user=False, extra={"id": "555"}), _BOT) is None


def test_widget_data_from_future_is_rejected():
    import hashlib
    import hmac
    import time

    from uk_management_bot.api.auth.service import verify_telegram_widget
    from uk_management_bot.config.settings import settings

    def signed(auth_date: int) -> dict:
        payload = {"id": 555, "first_name": "T", "auth_date": auth_date}
        check = "\n".join(f"{k}={v}" for k, v in sorted(payload.items()))
        key = hashlib.sha256(settings.BOT_TOKEN.encode()).digest()
        return {**payload, "hash": hmac.digest(key, check.encode(), "sha256").hex()}

    now = int(time.time())
    assert verify_telegram_widget(signed(now)) is True
    assert verify_telegram_widget(signed(now + 86400)) is False
