"""Карточка модерации в боте: совпадение номера Telegram с телефоном владельца л/с (Mening Uyim)."""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from uk_management_bot.database.models import (
    AccountOwner,
    AccountOwnerPhone,
    Apartment,
    Building,
    User,
    UserApartment,
    Yard,
)
from uk_management_bot.database.session import Base
from uk_management_bot.handlers.address_moderation import _load_request_details


def _request(db, phone: str) -> int:
    yard = Yard(name="Двор")
    db.add(yard)
    db.flush()
    bld = Building(address="Дом 1", yard_id=yard.id)
    db.add(bld)
    db.flush()
    apt = Apartment(building_id=bld.id, apartment_number="1", account_number="100")
    user = User(telegram_id=5001, first_name="Ali", phone=phone, roles='["applicant"]',
                active_role="applicant", status="pending", language="ru")
    db.add_all([apt, user])
    db.flush()
    ua = UserApartment(user_id=user.id, apartment_id=apt.id, status="pending")
    db.add_all([
        ua,
        AccountOwner(account_number="100", owner_name="Ali Valiyev"),
        AccountOwnerPhone(account_number="100", phone="901234567"),
    ])
    db.commit()
    return ua.id


def test_phone_match_only_when_numbers_equal():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)
    try:
        with session() as db:
            details = _load_request_details(db, _request(db, "+998901234567"))
            assert details.owner_check.status == "found"
            assert details.owner_check.phone_match == "+998901234567"
        Base.metadata.drop_all(bind=engine)
        Base.metadata.create_all(bind=engine)
        with session() as db:
            details = _load_request_details(db, _request(db, "+998907654321"))
            assert details.owner_check.phone_match is None
    finally:
        engine.dispose()
