"""Адрес, который житель назвал в тексте сообщения (Group Intake).

Заявка жителя из группы создаётся по ЕГО квартире — адрес из текста в неё не
попадает. Живой тест 2026-12-05: «нет света в 50 квартире 13в дом» от жителя
14V/кв. 1 молча становилось заявкой на 14V/кв. 1. Модуль находит в тексте
названные дом и квартиру и сообщает, расходятся ли они с адресом автора, —
тогда бот не предлагает «Да» молча, а уточняет.

Чистые функции без I/O: список домов справочника передаёт вызывающий.
Ошибки намеренно смещены в сторону «не заметил»: лишнее уточнение на каждое
«220в» или «2й этаж» хуже редкого пропуска.
"""
import re
from dataclasses import dataclass
from typing import Iterable, Optional

from uk_management_bot.services.group_intake.translit import CYR_TO_LAT

_FLAGS = re.IGNORECASE | re.UNICODE
_LETTERS = "a-zа-яё"

# Квартира: «кв 22», «квартира 22», «из квартиры 22», «22 кв», «в 22 квартире»,
# «22-xonadon». Число ПЕРЕД словом — только с формами единственного числа:
# «3 квартиры», «50 квартир» — это количество, не номер. «22 кв.м» — площадь.
_APT_WORD_AFTER_NUM = r"(?:кв\.?|квартир(?:а|е|у)|kv\.?|kvartira\w*|xonadon\w*)"
_APT_WORD_BEFORE_NUM = r"(?:кв\.?|квартир(?:а|е|у|ы|ой)|kv\.?|kvartira\w*|xonadon\w*)"
_APT_NUM_FIRST = re.compile(
    rf"(?<![\d{_LETTERS}])(\d{{1,4}})\s*-?\s*{_APT_WORD_AFTER_NUM}(?![{_LETTERS}])(?!\s*\.?\s*м(?![{_LETTERS}]))",
    _FLAGS,
)
_APT_WORD_FIRST = re.compile(
    rf"(?<![{_LETTERS}]){_APT_WORD_BEFORE_NUM}\s*№?\s*(\d{{1,4}})(?!\d)", _FLAGS
)

# Дом явно: «дом 13», «13в дом», «14-uy», «14v domda». «домофон» — не дом.
_HOUSE_WORD = r"(?:дом(?:а|е|у|ом)?|uy(?:da|ga|i|ning)?|dom(?:da|ga|a|e)?)"
_HOUSE_NUM = rf"(\d{{1,3}}\s?[{_LETTERS}]?)"
_HOUSE_WORD_FIRST = re.compile(
    rf"(?<![{_LETTERS}]){_HOUSE_WORD}\s*№?\s*{_HOUSE_NUM}(?![\d{_LETTERS}])", _FLAGS
)
_HOUSE_NUM_FIRST = re.compile(
    rf"(?<![\d{_LETTERS}]){_HOUSE_NUM}\s*-?\s*{_HOUSE_WORD}(?![{_LETTERS}])", _FLAGS
)
# Дом без слова «дом»: слитное «13в», «14v». Считается домом, только если
# такой дом есть в справочнике — иначе это «220в», «2й», «3х».
_HOUSE_BARE = re.compile(rf"(?<![\d{_LETTERS}])(\d{{1,3}}[{_LETTERS}]{{1,2}})(?![\d{_LETTERS}])", _FLAGS)

_MAX_HOUSE_TOKENS = 5


@dataclass(frozen=True)
class NamedAddress:
    """Что автор назвал в тексте: чужой дом и/или номер квартиры."""

    house: Optional[str] = None       # адрес дома из справочника или «как в тексте»
    apartment: Optional[str] = None   # номер квартиры из текста


def apartment_numbers(text: str) -> list[str]:
    """Номера квартир, названные в тексте, в порядке появления."""
    found = [
        (m.start(), m.group(1))
        for pattern in (_APT_NUM_FIRST, _APT_WORD_FIRST)
        for m in pattern.finditer(text or "")
    ]
    ordered: list[str] = []
    for _pos, number in sorted(found):
        if number not in ordered:
            ordered.append(number)
    return ordered


def _norm(token: str) -> str:
    return re.sub(r"[\s-]", "", token).lower()


def house_tokens(text: str) -> list[tuple[str, bool]]:
    """(токен, явный) — «явный» значит рядом стояло слово «дом»/«uy»."""
    text = text or ""
    found = [
        (m.start(1), _norm(m.group(1)), True)
        for pattern in (_HOUSE_WORD_FIRST, _HOUSE_NUM_FIRST)
        for m in pattern.finditer(text)
    ]
    found += [(m.start(1), _norm(m.group(1)), False) for m in _HOUSE_BARE.finditer(text)]
    tokens: dict[str, bool] = {}
    for _pos, token, explicit in sorted(found):
        tokens[token] = tokens.get(token, False) or explicit
    return list(tokens.items())[:_MAX_HOUSE_TOKENS]


def buildings_matching(token: str, buildings: Iterable[tuple[int, str]]) -> list[int]:
    """Дома справочника, чей адрес содержит номер ``token`` целым числом:
    «14» находит «…14V», но не «…114» и не «…141»; «4в» не находит «14V».
    Кириллица сверяется и в транслите («13в» → «13v»)."""
    variants = {token, token.translate(CYR_TO_LAT)}
    tail = rf"(?![\d{_LETTERS}])" if token[-1:].isalpha() else r"(?!\d)"
    pattern = re.compile(
        rf"(?<![\d{_LETTERS}])(?:{'|'.join(re.escape(v) for v in variants)}){tail}", _FLAGS
    )
    return [
        building_id
        for building_id, address in buildings
        if pattern.search((address or "").lower())
    ]


def named_address_conflict(
    text: str,
    own_building_id: int,
    own_apartment_number: Optional[str],
    buildings: list[tuple[int, str]],
) -> Optional[NamedAddress]:
    """Расходится ли названный в тексте адрес с адресом автора.

    None — расхождения нет (или адрес не назван). Иначе — что именно названо.
    Упомянут свой дом среди прочих — конфликта по дому нет («14в и 13в без
    воды» от жителя 14V — это его заявка).
    """
    by_id = dict(buildings)
    foreign_house: Optional[str] = None
    for token, explicit in house_tokens(text):
        matched = buildings_matching(token, buildings)
        if own_building_id in matched:
            foreign_house = None
            break
        if foreign_house is not None:
            continue
        if matched:
            foreign_house = by_id[matched[0]]
        elif explicit:
            foreign_house = token.upper()  # названного дома нет в справочнике

    numbers = apartment_numbers(text)
    own_number = (own_apartment_number or "").strip().lower()
    foreign_apartment = numbers[0] if numbers and own_number not in numbers else None

    if foreign_house is not None:
        return NamedAddress(house=foreign_house, apartment=numbers[0] if numbers else None)
    if foreign_apartment is not None:
        return NamedAddress(apartment=foreign_apartment)
    return None
