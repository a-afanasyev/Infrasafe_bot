"""Юнит-матрица message-фазы Group Intake (handlers/group_intake.py).

Хендлер зовётся напрямую (канон AUD3-37: БД через ``_db``-seam на sqlite),
Redis-хелперы и LLM-классификатор подменяются AsyncMock'ами. Порядок guard'ов
проверяется через «что НЕ было вызвано»: отсев раньше по цепочке обязан не
доводить ни до БД, ни до LLM.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import uk_management_bot.handlers.group_intake as gi
from uk_management_bot.config.settings import settings
from uk_management_bot.database.session import Base
from uk_management_bot.database.models import (
    Apartment,
    Building,
    MonitoredGroup,
    UserApartment,
    Yard,
)
from uk_management_bot.database.models.user import User
from uk_management_bot.services.group_intake.classifier import (
    ClassificationResult,
    Outcome,
)

REQUEST_TEXT = "В подъезде не горит свет уже второй день, почините пожалуйста"


# ───────────────────────── фикстуры ─────────────────────────


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)


@pytest.fixture()
def env(monkeypatch):
    """Флаг включён + все внешние зависимости замоканы. Возвращает namespace
    с моками для ассертов."""
    monkeypatch.setattr(settings, "GROUP_INTAKE_ENABLED", True)
    monkeypatch.setattr(settings, "BOT_USERNAME", "test_bot")
    # автоудаление приглашений выключено: иначе после теста висят таймеры
    monkeypatch.setattr(settings, "GROUP_INTAKE_INVITE_TTL", 0)
    mocks = SimpleNamespace(
        mark_seen=AsyncMock(return_value=True),
        llm_allowed=AsyncMock(return_value=True),
        invite_allowed=AsyncMock(return_value=True),
        clear_invite=AsyncMock(),
        store_candidate=AsyncMock(return_value=True),
        classify=AsyncMock(
            return_value=ClassificationResult(
                outcome=Outcome.REQUEST,
                category="electricity",
                urgency="medium",
                confidence=0.9,
                location_scope="building",
                address_hint=None,
            )
        ),
    )
    monkeypatch.setattr(gi.pending, "mark_seen", mocks.mark_seen)
    monkeypatch.setattr(gi.pending, "llm_allowed", mocks.llm_allowed)
    monkeypatch.setattr(gi.pending, "invite_allowed", mocks.invite_allowed)
    monkeypatch.setattr(gi.pending, "clear_invite", mocks.clear_invite)
    monkeypatch.setattr(gi.pending, "store_candidate", mocks.store_candidate)
    monkeypatch.setattr(gi, "classify_message", mocks.classify)
    return mocks


def make_message(
    text=REQUEST_TEXT,
    *,
    chat_id=-100500,
    from_id=111,
    is_bot=False,
    via_bot=None,
    photo=None,
    caption=None,
    message_id=42,
):
    sent = SimpleNamespace(message_id=777, edit_reply_markup=AsyncMock())
    reply = AsyncMock(return_value=sent)
    return SimpleNamespace(
        chat=SimpleNamespace(id=chat_id, type="supergroup"),
        from_user=SimpleNamespace(id=from_id, is_bot=is_bot, language_code="ru"),
        via_bot=via_bot,
        text=text,
        caption=caption,
        photo=photo,
        message_id=message_id,
        reply=reply,
        _sent=sent,
    )


def seed_group(db, *, kind="residents", is_active=True, chat_id=-100500):
    db.add(MonitoredGroup(chat_id=chat_id, title="Дом 12", kind=kind, is_active=is_active))
    db.commit()


def seed_resident(db, *, telegram_id=111, phone="+998901112233", roles='["applicant"]',
                  status="approved", with_apartment=True, is_primary=True):
    yard = Yard(name="Двор Тестовый", is_active=True)
    building = Building(address="ул. Тестовая, 12", yard=yard, is_active=True)
    apartment = Apartment(apartment_number="7", building=building, is_active=True)
    user = User(
        telegram_id=telegram_id, roles=roles, active_role="applicant",
        status=status, phone=phone, language="ru",
    )
    db.add_all([yard, building, apartment, user])
    db.commit()
    if with_apartment:
        db.add(UserApartment(
            user_id=user.id, apartment_id=apartment.id,
            status="approved", is_primary=is_primary,
        ))
        db.commit()
    return user, apartment


async def run_entry(message, db):
    await gi.group_message_entry(message, bot=SimpleNamespace(), _db=db)


# ───────────────────────── отсев до БД/LLM ─────────────────────────


async def test_flag_off_is_full_silence(monkeypatch, env, db):
    monkeypatch.setattr(settings, "GROUP_INTAKE_ENABLED", False)
    message = make_message()
    await run_entry(message, db)
    message.reply.assert_not_awaited()
    env.classify.assert_not_awaited()
    env.mark_seen.assert_not_awaited()


@pytest.mark.parametrize("kwargs", [
    {"is_bot": True},
    {"via_bot": SimpleNamespace(id=1)},
    {"text": None},
    {"text": "   "},
    {"text": "/start"},
    {"text": "/start@test_bot смотри"},
    {"text": "привет"},  # префильтр: короче 10
])
async def test_early_guards_never_reach_db_or_llm(env, db, kwargs):
    message = make_message(**kwargs)
    await run_entry(message, db)
    message.reply.assert_not_awaited()
    env.classify.assert_not_awaited()
    env.mark_seen.assert_not_awaited()


async def test_unmonitored_group_is_silent_before_dedup(env, db):
    message = make_message()  # реестр пуст
    await run_entry(message, db)
    message.reply.assert_not_awaited()
    env.mark_seen.assert_not_awaited()
    env.classify.assert_not_awaited()


@pytest.mark.parametrize("kind,is_active", [("staff", True), ("residents", False)])
async def test_staff_or_inactive_group_is_silent(env, db, kind, is_active):
    seed_group(db, kind=kind, is_active=is_active)
    message = make_message()
    await run_entry(message, db)
    message.reply.assert_not_awaited()
    env.classify.assert_not_awaited()


async def test_duplicate_message_skips_llm(env, db):
    seed_group(db)
    env.mark_seen.return_value = False
    message = make_message()
    await run_entry(message, db)
    env.classify.assert_not_awaited()
    message.reply.assert_not_awaited()


async def test_rate_limited_skips_llm(env, db, caplog):
    seed_group(db)
    env.llm_allowed.return_value = False
    message = make_message()
    with caplog.at_level("WARNING"):
        await run_entry(message, db)
    env.classify.assert_not_awaited()
    message.reply.assert_not_awaited()
    assert any("group_intake.rate_limited" in r.message for r in caplog.records)


@pytest.mark.parametrize("outcome", [Outcome.NOT_REQUEST, Outcome.PROCESSING_ERROR])
async def test_not_request_and_error_are_equally_silent(env, db, outcome):
    seed_group(db)
    seed_resident(db)
    env.classify.return_value = ClassificationResult(outcome=outcome)
    message = make_message()
    await run_entry(message, db)
    message.reply.assert_not_awaited()


# ───────────────────────── гейт автора → приглашения ─────────────────────────


async def test_unknown_author_gets_register_invite_with_deeplink(env, db):
    seed_group(db)
    message = make_message()
    await run_entry(message, db)
    message.reply.assert_awaited_once()
    text = message.reply.await_args.args[0]
    assert "https://t.me/test_bot?start=group" in text
    assert "повторите сообщение" in text
    env.store_candidate.assert_not_awaited()


async def test_invite_respects_cooldown(env, db):
    seed_group(db)
    env.invite_allowed.return_value = False
    message = make_message()
    await run_entry(message, db)
    message.reply.assert_not_awaited()


async def test_no_applicant_role_gets_invite(env, db):
    seed_group(db)
    seed_resident(db, roles='["executor"]')
    message = make_message()
    await run_entry(message, db)
    text = message.reply.await_args.args[0]
    assert "https://t.me/test_bot?start=group" in text
    env.store_candidate.assert_not_awaited()


async def test_no_phone_gets_invite(env, db):
    seed_group(db)
    seed_resident(db, phone=None)
    message = make_message()
    await run_entry(message, db)
    assert message.reply.await_count == 1
    env.store_candidate.assert_not_awaited()


async def test_no_approved_apartment_gets_address_invite(env, db):
    seed_group(db)
    seed_resident(db, with_apartment=False)
    message = make_message()
    await run_entry(message, db)
    assert message.reply.await_count == 1
    env.store_candidate.assert_not_awaited()


# ───────────────────────── успешный промпт ─────────────────────────


async def test_ok_prompts_and_stores_candidate(env, db):
    seed_group(db)
    _user, apartment = seed_resident(db)
    message = make_message()
    await run_entry(message, db)

    message.reply.assert_awaited_once()
    prompt = message.reply.await_args.args[0]
    markup = message.reply.await_args.kwargs["reply_markup"]
    # building-scope: публичная форма = адрес дома, без номера квартиры
    assert "ул. Тестовая, 12" in prompt
    assert "кв." not in prompt
    buttons = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert buttons == ["gint:yes", "gint:no", "gint:other"]

    env.store_candidate.assert_awaited_once()
    chat_id, prompt_message_id = env.store_candidate.await_args.args[:2]
    payload = env.store_candidate.await_args.args[2]
    assert (chat_id, prompt_message_id) == (-100500, 777)
    assert payload["author_id"] == 111
    assert payload["source_message_id"] == 42
    assert payload["kind"] == "residents"
    assert payload["category"] == "electricity"
    assert payload["selected_address"]["type"] == "building"
    assert payload["selected_address"]["id"] == apartment.building_id
    assert payload["truncated"] is False


async def test_apartment_scope_hides_apartment_number(env, db):
    seed_group(db)
    _user, apartment = seed_resident(db)
    env.classify.return_value = ClassificationResult(
        outcome=Outcome.REQUEST, category="plumbing", urgency="high",
        confidence=0.9, location_scope="apartment", address_hint=None,
    )
    message = make_message()
    await run_entry(message, db)
    prompt = message.reply.await_args.args[0]
    assert "ваша квартира" in prompt
    assert "кв. 7" not in prompt
    payload = env.store_candidate.await_args.args[2]
    assert payload["selected_address"]["type"] == "apartment"
    assert payload["selected_address"]["id"] == apartment.id
    # полный адрес (с номером) — только внутри pending
    assert "кв. 7" in payload["selected_address"]["label_full"]


async def test_photo_caption_flow_stores_file_id(env, db):
    seed_group(db)
    seed_resident(db)
    message = make_message(
        text=None,
        caption=REQUEST_TEXT,
        photo=[SimpleNamespace(file_id="small"), SimpleNamespace(file_id="big")],
    )
    await run_entry(message, db)
    payload = env.store_candidate.await_args.args[2]
    assert payload["photo_file_id"] == "big"


async def test_long_text_truncated_with_note(env, db):
    seed_group(db)
    seed_resident(db)
    long_text = "Прорвало трубу! " + "х" * 2100
    message = make_message(text=long_text)
    await run_entry(message, db)
    prompt = message.reply.await_args.args[0]
    assert "2000" in prompt  # пометка об обрезке
    payload = env.store_candidate.await_args.args[2]
    assert len(payload["text"]) == 2000
    assert payload["truncated"] is True


async def test_store_failure_removes_keyboard(env, db):
    seed_group(db)
    seed_resident(db)
    env.store_candidate.return_value = False
    message = make_message()
    await run_entry(message, db)
    message._sent.edit_reply_markup.assert_awaited_once_with(reply_markup=None)


# ───────────────────────── выбор адреса ─────────────────────────


async def test_address_hint_picks_matching_apartment(env, db):
    seed_group(db)
    user, _apartment = seed_resident(db)
    # вторая approved-квартира в другом доме, НЕ primary
    yard2 = Yard(name="Двор Второй", is_active=True)
    building2 = Building(address="пр. Другой, 3", yard=yard2, is_active=True)
    apartment2 = Apartment(apartment_number="15", building=building2, is_active=True)
    db.add_all([yard2, building2, apartment2])
    db.commit()
    db.add(UserApartment(user_id=user.id, apartment_id=apartment2.id,
                         status="approved", is_primary=False))
    db.commit()

    env.classify.return_value = ClassificationResult(
        outcome=Outcome.REQUEST, category="plumbing", urgency="medium",
        confidence=0.9, location_scope="building", address_hint="пр. Другой",
    )
    message = make_message()
    await run_entry(message, db)
    payload = env.store_candidate.await_args.args[2]
    assert payload["selected_address"]["id"] == building2.id


def _fake_row(apt_id, address, *, primary=False, ua_id=1):
    apt = SimpleNamespace(id=apt_id, building=SimpleNamespace(address=address))
    ua = SimpleNamespace(is_primary=primary, requested_at=None, id=ua_id)
    return (apt, ua)


class TestPickApartmentHint:
    """Хинт-матчинг выбора квартиры = эшелоны staff-матчера (владелец
    2026-08-23): «14 дом»/«14в» находят дом «…14V» из профиля жителя."""

    ROWS = [
        _fake_row(1, "Yangi Olmazor, 14V", primary=False, ua_id=1),
        _fake_row(2, "Yangi Olmazor, 15V", primary=True, ua_id=2),
    ]

    def test_digit_token_picks_building(self):
        assert gi._pick_apartment(self.ROWS, "14 дом").id == 1

    def test_cyrillic_translit_picks_building(self):
        assert gi._pick_apartment(self.ROWS, "14в").id == 1

    def test_ambiguous_hint_falls_back_to_primary(self):
        # «Olmazor» матчит оба дома → не однозначно → primary (id=2)
        assert gi._pick_apartment(self.ROWS, "Olmazor").id == 2

    def test_no_hint_prefers_primary(self):
        assert gi._pick_apartment(self.ROWS, None).id == 2

    def test_single_home_resident_wins_on_bare_number(self):
        # Живёт только в 14V — «14» решается профилем.
        rows = [_fake_row(1, "Yangi Olmazor, 14V", primary=True)]
        assert gi._pick_apartment(rows, "14 дом").id == 1


async def test_yard_scope_resolves_to_yard(env, db):
    seed_group(db)
    _user, apartment = seed_resident(db)
    env.classify.return_value = ClassificationResult(
        outcome=Outcome.REQUEST, category="territory", urgency="low",
        confidence=0.8, location_scope="yard", address_hint=None,
    )
    message = make_message()
    await run_entry(message, db)
    payload = env.store_candidate.await_args.args[2]
    assert payload["selected_address"]["type"] == "yard"
    assert payload["selected_address"]["label_public"] == "Двор Тестовый"


# ───────────────────────── привязка к теме форума ─────────────────────────


def _in_topic(message, thread_id, *, is_topic=True):
    message.message_thread_id = thread_id
    message.is_topic_message = is_topic
    return message


def _bind_topic(db, topic_id):
    group = db.query(MonitoredGroup).one()
    group.topic_id = topic_id
    db.commit()


@pytest.mark.parametrize(
    "thread_id,is_topic",
    [(99, True), (None, False), (15, False)],
    ids=["other-topic", "general", "reply-thread-not-topic"],
)
async def test_bound_topic_ignores_other_topics_before_dedup_and_llm(
        env, db, thread_id, is_topic):
    seed_group(db)
    _bind_topic(db, 15)
    message = _in_topic(make_message(), thread_id, is_topic=is_topic)
    await run_entry(message, db)
    message.reply.assert_not_awaited()
    env.mark_seen.assert_not_awaited()
    env.classify.assert_not_awaited()


async def test_bound_topic_processes_its_own_topic(env, db):
    seed_group(db)
    _bind_topic(db, 15)
    seed_resident(db)
    message = _in_topic(make_message(), 15)
    await run_entry(message, db)
    env.classify.assert_awaited_once()
    env.store_candidate.assert_awaited_once()


async def test_group_without_topic_binding_processes_any_topic(env, db):
    seed_group(db)
    seed_resident(db)
    message = _in_topic(make_message(), 99)
    await run_entry(message, db)
    env.store_candidate.assert_awaited_once()


# ───────────────────────── автоудаление приглашений ─────────────────────────


async def test_invite_is_deleted_after_ttl(env, db, monkeypatch):
    monkeypatch.setattr(settings, "GROUP_INTAKE_INVITE_TTL", 0.01)
    seed_group(db)
    message = make_message()
    message._sent.delete = AsyncMock()
    await run_entry(message, db)
    message.reply.assert_awaited_once()
    await gi.asyncio.gather(*gi._invite_cleanup_tasks)
    message._sent.delete.assert_awaited_once()
    # приглашения в чате больше нет — cooldown автора снят, иначе на его
    # следующее сообщение бот молчал бы до конца часа
    env.clear_invite.assert_awaited_once_with(111)


async def test_invite_kept_when_ttl_is_zero(env, db, monkeypatch):
    monkeypatch.setattr(settings, "GROUP_INTAKE_INVITE_TTL", 0)
    seed_group(db)
    message = make_message()
    message._sent.delete = AsyncMock()
    await run_entry(message, db)
    assert not gi._invite_cleanup_tasks
    message._sent.delete.assert_not_awaited()


async def test_invite_delete_failure_is_logged_not_raised(env, db, monkeypatch, caplog):
    monkeypatch.setattr(settings, "GROUP_INTAKE_INVITE_TTL", 0.01)
    seed_group(db)
    message = make_message()
    message._sent.delete = AsyncMock(side_effect=RuntimeError("gone"))
    await run_entry(message, db)
    await gi.asyncio.gather(*gi._invite_cleanup_tasks)
    assert "invite_cleanup_failed" in caplog.text
    # сообщение осталось висеть — cooldown не трогаем
    env.clear_invite.assert_not_awaited()


# ───────────────────────── тема + тег-режим / staff ─────────────────────────


async def test_tag_in_foreign_topic_is_silent(env, db):
    """Привязка к теме старше тега: «#заявка» в чужой теме не обрабатывается."""
    seed_group(db)
    group = db.query(MonitoredGroup).one()
    group.topic_id, group.require_tag = 15, True
    db.commit()
    message = _in_topic(make_message("#заявка нет воды в подъезде дома 12"), 99)
    await run_entry(message, db)
    message.reply.assert_not_awaited()
    env.classify.assert_not_awaited()


async def test_staff_group_foreign_topic_is_silent_before_author_gate(env, db, monkeypatch):
    seed_group(db, kind="staff")
    _bind_topic(db, 15)
    staff_gate = AsyncMock()
    monkeypatch.setattr(gi.gi_done, "handle_done_report", staff_gate)
    message = _in_topic(make_message("сделал #ариза дом 12 течь устранена"), 99)
    await run_entry(message, db)
    staff_gate.assert_not_awaited()
    message.reply.assert_not_awaited()
    env.mark_seen.assert_not_awaited()


# ───────────────────────── адрес в тексте ≠ адрес автора ─────────────────────────


def _prompt(message):
    text = message.reply.await_args.args[0]
    keyboard = message.reply.await_args.kwargs["reply_markup"].inline_keyboard
    return text, [button.text for row in keyboard for button in row]


async def test_foreign_house_and_apartment_ask_for_clarification(env, db):
    """Живой тест 2026-12-05: «50 квартира, 13в дом» от жителя дома 12."""
    seed_group(db)
    seed_resident(db)  # ул. Тестовая, 12, кв. 7
    db.add(Building(address="ул. Тестовая, 13В", yard=db.query(Yard).one(), is_active=True))
    db.commit()
    message = make_message("нет света в 50 квартире 13в дом")
    await run_entry(message, db)
    text, buttons = _prompt(message)
    assert "указан другой адрес: ул. Тестовая, 13В, кв. 50" in text
    assert "только по вашему адресу" in text
    assert buttons[0] == "✅ По моему адресу"
    assert "✅ Да" not in buttons
    # заявка по-прежнему на квартиру автора — меняется только вопрос
    payload = env.store_candidate.await_args.args[2]
    assert payload["selected_address"]["label_full"].startswith("ул. Тестовая, 12")


async def test_foreign_apartment_in_own_house_asks_for_clarification(env, db):
    seed_group(db)
    seed_resident(db)  # кв. 7
    message = make_message("нет воды в 12 доме, 22 квартира, почините")
    await run_entry(message, db)
    text, buttons = _prompt(message)
    assert "указан другой адрес: кв. 22" in text
    assert buttons[0] == "✅ По моему адресу"


@pytest.mark.parametrize(
    "text",
    [
        REQUEST_TEXT,                                           # адрес не назван
        "нет воды в 12 доме, квартира 7, почините пожалуйста",  # свой адрес
        "в розетке 220в искрит уже 2й день, почините",          # не адрес
    ],
)
async def test_own_or_no_address_keeps_plain_prompt(env, db, text):
    seed_group(db)
    seed_resident(db)
    message = make_message(text)
    await run_entry(message, db)
    prompt, buttons = _prompt(message)
    assert "указан другой адрес" not in prompt
    assert buttons[0] == "✅ Да"


async def test_named_apartment_of_author_wins_over_primary(env, db):
    """У автора две квартиры: названная в тексте берётся вместо основной."""
    seed_group(db)
    user, _first = seed_resident(db)  # кв. 7, основная
    second = Apartment(apartment_number="9", building=db.query(Building).one(), is_active=True)
    db.add(second)
    db.commit()
    db.add(UserApartment(user_id=user.id, apartment_id=second.id,
                         status="approved", is_primary=False))
    db.commit()
    # проблема внутри квартиры — иначе адресом заявки был бы дом, а не квартира
    env.classify.return_value = ClassificationResult(
        outcome=Outcome.REQUEST, category="plumbing", urgency="medium",
        confidence=0.9, location_scope="apartment", address_hint=None,
    )
    message = make_message("в квартире 9 течёт кран на кухне, помогите")
    await run_entry(message, db)
    prompt, buttons = _prompt(message)
    assert "указан другой адрес" not in prompt
    assert buttons[0] == "✅ Да"
    payload = env.store_candidate.await_args.args[2]
    assert payload["selected_address"]["type"] == "apartment"
    assert payload["selected_address"]["id"] == second.id


async def test_named_second_house_of_author_is_not_foreign(env, db):
    """У автора квартиры в двух домах: названный второй дом — его, не чужой."""
    seed_group(db)
    user, _first = seed_resident(db)  # ул. Тестовая, 12 — основная
    other_house = Building(address="ул. Тестовая, 13В", yard=db.query(Yard).one(), is_active=True)
    second = Apartment(apartment_number="3", building=other_house, is_active=True)
    db.add_all([other_house, second])
    db.commit()
    db.add(UserApartment(user_id=user.id, apartment_id=second.id,
                         status="approved", is_primary=False))
    db.commit()
    message = make_message("в подъезде 13в второй день не горит свет")
    await run_entry(message, db)
    prompt, buttons = _prompt(message)
    assert "указан другой адрес" not in prompt
    assert buttons[0] == "✅ Да"
    payload = env.store_candidate.await_args.args[2]
    assert payload["selected_address"]["label_full"].startswith("ул. Тестовая, 13В")
