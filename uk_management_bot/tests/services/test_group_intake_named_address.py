"""Адрес, названный в тексте жительской заявки (services/group_intake/named_address)."""
import pytest

from uk_management_bot.services.group_intake.named_address import (
    NamedAddress,
    apartment_numbers,
    buildings_matching,
    house_tokens,
    named_address_conflict,
)

BUILDINGS = [(5, "Yangi Olmazor 14V"), (6, "Yangi Olmazor 13V"), (7, "Yangi Olmazor 114A")]
OWN_BUILDING = 5  # 14V
OWN_APARTMENT = "1"


def conflict(text, apartment=OWN_APARTMENT):
    return named_address_conflict(text, OWN_BUILDING, apartment, BUILDINGS)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("нет света в 50 квартире", ["50"]),
        ("кв 22 затопило", ["22"]),
        ("кв.22", ["22"]),
        ("из квартиры 22 течёт", ["22"]),
        ("нет воды а 14в 22 квартира", ["22"]),
        ("14v 22-xonadon suv yoq", ["22"]),
        ("22 kv da svet yoq", ["22"]),
        # количество и площадь — не номер квартиры
        ("3 квартиры без света", []),
        ("50 квартир затопило", []),
        ("в 5 квартирах нет воды", []),
        ("залило 22 кв.м пола", []),
        ("залило 22 кв м пола", []),
        ("нет света в подъезде", []),
    ],
)
def test_apartment_numbers(text, expected):
    assert apartment_numbers(text) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("нет света в 50 квартире 13в дом", [("13в", True)]),
        ("дом 14 нет воды", [("14", True)]),
        ("14v domda suv yoq", [("14v", True)]),
        ("14-uy lift ishlamayapti", [("14", True)]),
        ("нет воды а 14в 22 квартира", [("14в", False)]),
        # домофон — не дом; напряжение и порядковые — «голые» токены, их
        # отсеет сверка со справочником
        ("домофон 12 не работает", []),
        ("в розетке 220в искрит на 2й день", [("220в", False), ("2й", False)]),
    ],
)
def test_house_tokens(text, expected):
    assert house_tokens(text) == expected


@pytest.mark.parametrize(
    "token,expected",
    [
        ("14v", [5]),
        ("14в", [5]),      # кириллица через транслит
        ("14", [5]),       # «дом 14» находит 14V, но не 114A
        ("13в", [6]),
        ("4в", []),        # не подстрока «14V»
        ("114", [7]),
        ("220в", []),
        ("99", []),
    ],
)
def test_buildings_matching(token, expected):
    assert buildings_matching(token, BUILDINGS) == expected


@pytest.mark.parametrize(
    "text",
    [
        "в подъезде второй день не горит свет",
        "нет воды дом 14v",
        "14в кв 1 течёт кран",
        "у нас в 14 доме нет света",
        "14в и 13в без воды с утра",          # свой дом среди названных
        "в розетке 220в искрит на 2й день",   # не дома
        "домофон 12 не работает",
        "3 квартиры без света на этаже",      # количество, не номер
    ],
)
def test_no_conflict(text):
    assert conflict(text) is None


def test_foreign_house_and_apartment_from_live_test():
    # живой тест 2026-12-05: житель 14V/кв. 1
    assert conflict("нет света в 50 квартире 13в дом") == NamedAddress(
        house="Yangi Olmazor 13V", apartment="50"
    )


def test_foreign_apartment_in_own_house_from_live_test():
    # живой тест 2026-12-05: жительница 14V/кв. 20 написала «22 квартира»
    assert conflict("нет воды а 14в 22 квартира", apartment="20") == NamedAddress(apartment="22")


def test_own_apartment_named_is_not_a_conflict():
    assert conflict("нет воды а 14в 20 квартира", apartment="20") is None


def test_explicit_house_missing_from_directory_is_a_conflict():
    assert conflict("в доме 99 прорвало трубу") == NamedAddress(house="99")


def test_foreign_house_without_apartment():
    assert conflict("13в нет воды") == NamedAddress(house="Yangi Olmazor 13V")
