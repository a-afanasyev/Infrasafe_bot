"""Адрес, названный в тексте жительской заявки (services/group_intake/named_address)."""
import pytest

from uk_management_bot.services.group_intake.named_address import (
    NamedAddress,
    apartment_numbers,
    buildings_matching,
    house_tokens,
    named_address_conflict,
    same_apartment,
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


def test_whitespace_flood_is_parsed_in_linear_time():
    """Строка из тысяч пробелов: соседние ``\\s*`` откатывались квадратично."""
    import time

    text = "1" + " " * 1990 + "x"
    started = time.perf_counter()
    for _ in range(20):
        assert apartment_numbers(text) == []
        assert house_tokens(text) == []
    assert time.perf_counter() - started < 0.5


def test_ambiguous_number_names_first_house_by_address():
    buildings = [(9, "Yangi Olmazor 13V"), (8, "Yangi Olmazor 13A"), (5, "Yangi Olmazor 14V")]
    assert named_address_conflict("в доме 13 нет воды", 5, "1", buildings) == NamedAddress(
        house="Yangi Olmazor 13A"
    )


# ───────── замечания ревью 2026-12-05: ложные уточнения ─────────


@pytest.mark.parametrize(
    "text",
    [
        "в доме 14 в подъезде нет света",   # предлог после номера — не литера
        "дом 14 и 13 без воды",             # свой дом среди названных
        "дом 14 с утра без воды",
        "в доме 3 дня нет воды",            # количество, не номер дома
        "в доме 9 этажей нет света",
        "в квартире 2 дня нет воды",        # количество, не номер квартиры
        "в доме 5 течёт крыша",             # одиночная цифра вне справочника
        "14 уйда сув йўқ",                  # узбекский кириллицей, свой дом
        "кв 1а нет воды",                   # своя квартира с литерой
    ],
)
def test_review_cases_are_not_conflicts(text):
    assert conflict(text) is None


def test_preposition_after_house_number_is_not_a_letter():
    assert house_tokens("дом 15 и 16 без воды") == [("15", True)]
    assert house_tokens("в доме 14 в подъезде нет света") == [("14", True)]


@pytest.mark.parametrize(
    "own,text",
    [
        ("7а", "кв 7а нет воды"),
        ("7а", "кв. 7а, дом 14"),
        ("8", "кв 7/8 течёт кран"),
        ("7/8", "квартира 8, нет света"),
        ("7в", "кв 7в затопило"),
    ],
)
def test_apartment_with_letter_or_fraction_is_own(own, text):
    # в справочнике есть дом «7A» — литера квартиры не должна стать домом
    buildings = BUILDINGS + [(8, "Yangi Olmazor 7A")]
    assert named_address_conflict(text, OWN_BUILDING, own, buildings) is None


def test_letter_after_apartment_word_is_not_a_house_token():
    assert house_tokens("кв 7а нет воды") == []


def test_other_apartment_still_conflicts_for_lettered_own():
    assert conflict("кв 22 нет воды", apartment="7а") == NamedAddress(apartment="22")


@pytest.mark.parametrize(
    "own,named,expected",
    [("7", ["7"], True), ("7а", ["7"], True), ("7/8", ["8"], True),
     ("7", ["22"], False), (None, ["7"], False), ("", [], False)],
)
def test_same_apartment(own, named, expected):
    assert same_apartment(own, named) is expected


def test_uzbek_cyrillic_apartment():
    assert apartment_numbers("14 уй 22 хонадон сув йўқ") == ["22"]
