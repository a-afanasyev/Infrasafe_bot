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

# После числа стоит мера, а не номер: «в доме 3 дня нет воды», «в квартире 2
# дня…», «в доме 9 этажей». Такое число — не адрес.
_NOT_A_NUMBER = (
    r"(?!\s*(?:дн|день|этаж|подъезд|час|раз|недел|месяц|сут|человек|мин|"
    r"kun|marta|qavat|soat|hafta|oy))"
)

# Квартира: «кв 22», «квартира 22», «из квартиры 22», «22 кв», «в 22 квартире»,
# «22-xonadon», «22 хонадон», дробная «кв 7/8». Число ПЕРЕД словом — только с
# формами единственного числа: «3 квартиры», «50 квартир» — это количество, не
# номер. «22 кв.м» — площадь.
_APT_WORD_AFTER_NUM = r"(?:кв\.?|квартир(?:а|е|у)|kv\.?|kvartira\w*|xonadon\w*|хонадон\w*)"
_APT_WORD_BEFORE_NUM = (
    r"(?:кв\.?|квартир(?:а|е|у|ы|ой)|kv\.?|kvartira\w*|xonadon\w*|хонадон\w*)"
)
_APT_NUM_FIRST = re.compile(
    rf"(?<![\d{_LETTERS}/])(\d{{1,4}})\s*-?\s*{_APT_WORD_AFTER_NUM}"
    rf"(?![{_LETTERS}])(?!\s*\.?\s*м(?![{_LETTERS}]))",
    _FLAGS,
)
_APT_WORD_FIRST = re.compile(
    rf"(?<![{_LETTERS}]){_APT_WORD_BEFORE_NUM}\s*№?\s*(\d{{1,4}})(?:\s?/\s?(\d{{1,4}}))?(?!\d)"
    rf"{_NOT_A_NUMBER}",
    _FLAGS,
)

# Дом явно: «дом 13», «13в дом», «14-uy», «14v domda», «14 уй». «домофон» — не
# дом. Литера — только слитно с числом: в «дом 15 и 16», «в доме 14 в подъезде»
# предлог после номера — не литера дома.
_HOUSE_WORD = r"(?:дом(?:а|е|у|ом)?|uy(?:da|ga|i|ning)?|dom(?:da|ga|a|e)?|уй(?:да|га|и|нинг)?)"
_HOUSE_NUM = rf"(\d{{1,3}}[{_LETTERS}]?)"
_HOUSE_WORD_FIRST = re.compile(
    rf"(?<![{_LETTERS}]){_HOUSE_WORD}\s*№?\s*{_HOUSE_NUM}(?![\d{_LETTERS}]){_NOT_A_NUMBER}",
    _FLAGS,
)
_HOUSE_NUM_FIRST = re.compile(
    rf"(?<![\d{_LETTERS}]){_HOUSE_NUM}\s*-?\s*{_HOUSE_WORD}(?![{_LETTERS}])", _FLAGS
)
# Дом без слова «дом»: слитное «13в», «14v». Считается домом, только если
# такой дом есть в справочнике — иначе это «220в», «2й», «3х».
_HOUSE_BARE = re.compile(
    rf"(?<![\d{_LETTERS}])(\d{{1,3}}[{_LETTERS}]{{1,2}})(?![\d{_LETTERS}])", _FLAGS
)

_MAX_HOUSE_TOKENS = 5


def _squash(text: Optional[str]) -> str:
    """Схлопнуть пробелы: на строке из тысяч пробелов соседние ``\s*`` в
    шаблонах откатывались квадратично (0,15 с на шаблон при 2000 символах —
    event loop бота замирал). После схлопывания откат ограничен константой."""
    return re.sub(r"\s+", " ", text or "")


@dataclass(frozen=True)
class NamedAddress:
    """Что автор назвал в тексте: чужой дом и/или номер квартиры."""

    house: Optional[str] = None       # адрес дома из справочника или «как в тексте»
    apartment: Optional[str] = None   # номер квартиры из текста


def _apartment_matches(text: str) -> list[tuple[int, str]]:
    """(позиция числа, номер) по всем упоминаниям квартиры; «7/8» — оба номера."""
    found: list[tuple[int, str]] = []
    for m in _APT_NUM_FIRST.finditer(text):
        found.append((m.start(1), m.group(1)))
    for m in _APT_WORD_FIRST.finditer(text):
        found.append((m.start(1), m.group(1)))
        if m.group(2):
            found.append((m.start(2), m.group(2)))
    return sorted(found)


def apartment_numbers(text: str) -> list[str]:
    """Номера квартир, названные в тексте, в порядке появления."""
    ordered: list[str] = []
    for _pos, number in _apartment_matches(_squash(text)):
        if number not in ordered:
            ordered.append(number)
    return ordered


def same_apartment(own_number: Optional[str], named: Iterable[str]) -> bool:
    """Назван ли среди ``named`` номер квартиры автора.

    Сверяются числа: своя «7а» — это названная «7», своя «7/8» — и «7», и «8».
    Литеру и дробь жители пишут как попало, а лишнее уточнение хуже пропуска."""
    own_digits = set(re.findall(r"\d+", own_number or ""))
    return bool(own_digits & set(named))


def _norm(token: str) -> str:
    return re.sub(r"[\s-]", "", token).lower()


def house_tokens(text: str) -> list[tuple[str, bool]]:
    """(токен, явный) — «явный» значит рядом стояло слово «дом»/«uy»."""
    text = _squash(text)
    found = [
        (m.start(1), _norm(m.group(1)), True)
        for pattern in (_HOUSE_WORD_FIRST, _HOUSE_NUM_FIRST)
        for m in pattern.finditer(text)
    ]
    # «кв 7а» — литера квартиры, а не дом «7A» из справочника
    apartment_starts = {pos for pos, _number in _apartment_matches(text)}
    found += [
        (m.start(1), _norm(m.group(1)), False)
        for m in _HOUSE_BARE.finditer(text)
        if m.start(1) not in apartment_starts
    ]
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


def _worth_asking(token: str) -> bool:
    """Явно названный дом, которого нет в справочнике: уточняем только
    похожее на номер дома — с литерой или от двух цифр. Одиночная цифра
    («в доме 3…») почти всегда количество."""
    return token[-1:].isalpha() or len(token) >= 2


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
            # несколько домов на один номер («14» → 14A и 14V) — берём
            # первый по адресу, чтобы текст вопроса не зависел от порядка БД
            foreign_house = min(by_id[building_id] for building_id in matched)
        elif explicit and _worth_asking(token):
            foreign_house = token.upper()  # названного дома нет в справочнике

    numbers = apartment_numbers(text)
    if foreign_house is not None:
        return NamedAddress(house=foreign_house, apartment=numbers[0] if numbers else None)
    if numbers and not same_apartment(own_apartment_number, numbers):
        return NamedAddress(apartment=numbers[0])
    return None
