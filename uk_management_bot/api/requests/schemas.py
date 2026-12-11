from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from typing import Dict, Optional, List, Literal
from datetime import datetime

from uk_management_bot.utils.constants import (
    MAX_DESCRIPTION_LENGTH, URGENCY_VALUES, validate_canonical_urgency,
)

# Верхняя граница int4: id за её пределом доходил до Postgres и давал 500.
DB_ID_MAX = 2_147_483_647

VALID_STATUSES = [
    "Новая", "В работе", "Закуп", "Уточнение",
    "Выполнена", "Исполнено", "Принято", "Отменена",
    # REQUEST_STATUS_RETURNED. Появился здесь позже остальных: возврат
    # заявителем («Исполнено» → «Возвращена», APPLICANT_RETURN) шёл только через
    # бота, а PATCH этот статус отвергал ещё на схеме — из-за чего кнопка
    # «Вернуть» в TWA-приёмке не работала вовсе. Расширение безопасно:
    # авторизацию решает не схема, а workflow (единственное действие с этим
    # target — APPLICANT_RETURN, предикат `_is_owner`), поэтому чужой или
    # менеджер на такой PATCH получит InvalidTransition.
    "Возвращена",
]
# Канон — ключи (low/medium/high/critical); валидация толерантна (см. validate_canonical_urgency).
VALID_URGENCIES = list(URGENCY_VALUES)


class RequestCard(BaseModel):
    request_number: str
    status: str
    category: str
    # Специализация по категории (`get_specialization_for_category`) — метка на карточке.
    specialization: Optional[str] = None
    urgency: Optional[str] = None
    source: Optional[str] = None
    # От кого заявка: resident / staff / system (api/requests/author_kind.py).
    author_kind: Optional[str] = None
    description: Optional[str] = None
    address: Optional[str] = None
    apartment_id: Optional[int] = None
    # 3-уровневый структурированный адрес (план «Обходчик»).
    building_id: Optional[int] = None
    yard_id: Optional[int] = None
    address_type: Optional[str] = None
    executor_id: Optional[int] = None
    executor_name: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    manager_confirmed: bool = False
    completion_report: Optional[str] = None
    # Причина «решено без выезда» (И4); None — обычное выполнение.
    no_visit_reason: Optional[str] = None
    notes: Optional[str] = None
    requested_materials: Optional[str] = None
    return_reason: Optional[str] = None
    # Причина возврата МЕНЕДЖЕРОМ — отдельное поле от return_reason (причина
    # жителя): это две реплики одного диалога, в карточке они с разными
    # подписями. Только на чтение — на вход причина приходит как return_reason
    # и переводится роутером в payload `reason`.
    manager_return_reason: Optional[str] = None
    # INT-120 #3 — Sprint 10 reopen-chain metadata, surfaced on the detail
    # endpoint only (GET /api/v2/requests/{number}). Populated from the
    # accepted webhook_inbox row when the request was created via inbound
    # InfraSafe alert. Sequence=1 (deployed-wire first-time default) is
    # treated as «no reopen» and returned as None.
    reopen_sequence: Optional[int] = None
    reopen_chain_id: Optional[str] = None
    related_request_number: Optional[str] = None
    engineer_required_reason: Optional[str] = None
    # FE-119 — InfraSafe alert context (metric + infrastructure), surfaced on
    # the detail endpoint from webhook_inbox.payload.alert. All optional / render
    # -if-present: boolean alerts (LEAK_DETECTED) carry metric_label only, no
    # value/range; numeric alerts (transformer/heating/voltage) carry the full
    # set. metric_normal_* is the working threshold band (alert fires outside it),
    # one-sided when only min OR max is present (e.g. heating ≥40).
    metric_label: Optional[str] = None
    metric_value: Optional[float] = None
    metric_unit: Optional[str] = None
    metric_normal_min: Optional[float] = None
    metric_normal_max: Optional[float] = None
    infrastructure_label: Optional[str] = None
    # Модуль «Лифты» (Ф4a-1): привязка заявки к лифту. elevator_id — колонка;
    # elevator_label («д. …, подъезд N, лифт M», язык пользователя) и
    # elevator_status (канон-ключ статуса лифта) заполняет роутер одним
    # batch-запросом на страницу (api/requests/elevator_fields.py), не N+1.
    elevator_id: Optional[int] = None
    elevator_label: Optional[str] = None
    elevator_status: Optional[str] = None

    model_config = {"from_attributes": True}

    @model_validator(mode="after")
    def _project_address_type(self) -> "RequestCard":
        # Defensive-coalesce: если address_type не задан (немигрированная/legacy
        # строка), проецируем его по заполненному FK — иначе старые квартирные
        # заявки показались бы как legacy. Контракт карточки стабилен сразу.
        if self.address_type is None:
            if self.apartment_id is not None:
                self.address_type = "apartment"
            elif self.building_id is not None:
                self.address_type = "building"
            elif self.yard_id is not None:
                self.address_type = "yard"
            else:
                self.address_type = "legacy"
        return self


class PoolItem(BaseModel):
    """Плитка вкладки «Взять» (простой режим исполнителя, TWA)."""
    request_number: str
    status: str
    category: str
    urgency: Optional[str] = None
    # Первая непустая строка описания (полное — в карточке заявки).
    description_first_line: Optional[str] = None
    # Адрес строкой на языке пользователя (как в карточке бота).
    address: Optional[str] = None
    address_type: Optional[str] = None
    # Структурированные части — только если заявка привязана к квартире/дому.
    building_address: Optional[str] = None
    entrance: Optional[int] = None
    floor: Optional[int] = None
    apartment_number: Optional[str] = None
    # Первый файл жителя в медиа-сервисе: байты — GET /api/v2/media/{id}/file.
    # Фото, прикреплённые в боте (telegram file_id), сюда не попадают — null.
    photo_media_id: Optional[int] = None
    created_at: Optional[datetime] = None


class PoolResponse(BaseModel):
    """`on_shift=false` → исполнитель не на смене, пул пуст по определению:
    клиент показывает «Начать смену», а не «свободных заявок нет»."""
    on_shift: bool
    items: List[PoolItem]


class KanbanColumn(BaseModel):
    status: str
    count: int
    requests: List[RequestCard]


class KanbanResponse(BaseModel):
    columns: List[KanbanColumn]
    # Рабочие заявки по специализациям (без «Принято» и «Отменена») — по всей
    # доске, без учёта фильтра по специализации: кнопки показывают, сколько где.
    specialization_counts: Dict[str, int] = {}


def _validate_canonical_category(v: str) -> str:
    # FS-04: канон категории — EN-ключ. Принимаем и EN-ключ, и legacy RU-лейбл
    # (нормализуем через resolve_category_key), но на запись возвращаем EN-ключ,
    # чтобы все каналы (бот + web/API) писали единообразно. Полный канон —
    # для внутренних/inbound путей, где допустимы служебные категории.
    from uk_management_bot.utils.categories import (
        resolve_category_key,
        CANONICAL_CATEGORY_KEYS,
    )
    key = resolve_category_key(v)
    if key not in CANONICAL_CATEGORY_KEYS:
        raise ValueError(f"category must be one of: {CANONICAL_CATEGORY_KEYS}")
    return key


def _validate_request_category(v: str) -> str:
    # Пользовательские write-схемы (житель, обходчик, колл-центр, смена
    # категории): только то, что человек может выбрать. Служебная
    # `engineering` («Инженерный разбор», очередь InfraSafe) — 422.
    from uk_management_bot.utils.categories import SELECTABLE_CATEGORY_KEYS
    key = _validate_canonical_category(v)
    if key not in SELECTABLE_CATEGORY_KEYS:
        raise ValueError(f"category must be one of: {SELECTABLE_CATEGORY_KEYS}")
    return key


def validate_elevator_fields(
    category: str, elevator_id: Optional[int], elevator_operational: Optional[bool]
) -> None:
    """Р11 на границе схемы: категория «лифт» при включённом флаге требует оба поля.

    Общая для TWA/инспектора/колл-центра. Флаг читается через объект settings
    (тесты патчат атрибут). Пригодность самого лифта (существует, введён,
    не архивирован) проверяет сервис в БД — здесь только наличие полей.
    """
    from uk_management_bot.config.settings import settings
    from uk_management_bot.services.elevator_service import (
        ElevatorValidationError,
        require_elevator_for_category,
    )
    try:
        require_elevator_for_category(
            category, elevator_id, elevator_operational, enabled=settings.ELEVATORS_ENABLED
        )
    except ElevatorValidationError as exc:
        raise ValueError(str(exc)) from exc


class _AddressLevelMixin(BaseModel):
    """Адрес заявки — ровно один уровень справочника: двор, дом или квартира.

    Решение владельца 2026-11-07: заявки без адреса из справочника не
    принимаются (свободный текст — нет). Общий для колл-центра и привязки
    адреса к legacy-заявке."""

    yard_id: Optional[int] = None
    building_id: Optional[int] = None
    apartment_id: Optional[int] = None

    @model_validator(mode="after")
    def _one_address_level(self):
        # Ровно один FK у заявки (CHECK ck_requests_address_type_fk).
        chosen = [x for x in (self.yard_id, self.building_id, self.apartment_id) if x is not None]
        if not chosen:
            raise ValueError("адрес обязателен: выберите двор, дом или квартиру из справочника")
        if len(chosen) > 1:
            raise ValueError("yard_id, building_id and apartment_id are mutually exclusive")
        return self

    def address_level(self) -> tuple[str, int]:
        """(уровень, id) единственного выбранного уровня адреса."""
        if self.apartment_id is not None:
            return "apartment", self.apartment_id
        if self.building_id is not None:
            return "building", self.building_id
        return "yard", self.yard_id


class BindAddressBody(_AddressLevelMixin):
    """Привязка адреса из справочника к заявке без него (legacy-текст)."""

    model_config = ConfigDict(extra="forbid")


class _ElevatorFieldsMixin(BaseModel):
    """``elevator_id``/``elevator_operational`` + Р11-проверка после полей."""

    elevator_id: Optional[int] = None
    elevator_operational: Optional[bool] = None

    @model_validator(mode="after")
    def _require_elevator_for_category(self):
        validate_elevator_fields(self.category, self.elevator_id, self.elevator_operational)
        return self


class CreateRequestBody(_ElevatorFieldsMixin):
    """Структурный контракт жителя (план «Обходчик», пилот — один шаг).

    Клиент передаёт уровень + id записи; адрес/FK/source считает сервер через
    resolve_request_address. Legacy-поля (apartment_id/address/source в body)
    исключены — под пилот без переходного окна. Лифт — см. _ElevatorFieldsMixin.
    """

    category: str
    urgency: str
    description: str = Field(max_length=MAX_DESCRIPTION_LENGTH)
    address_type: Literal["yard", "building", "apartment", "parking"]
    address_id: int = Field(ge=1, le=DB_ID_MAX)

    @field_validator("category")
    @classmethod
    def validate_category(cls, v: str) -> str:
        return _validate_request_category(v)

    @field_validator("urgency")
    @classmethod
    def validate_urgency(cls, v: str) -> str:
        # Толерантно (Phase 1): ключ ИЛИ legacy-рус → ключ; иначе ValueError.
        return validate_canonical_urgency(v)


class CreateInspectorRequestBody(_ElevatorFieldsMixin):
    """Контракт обходчика — building-only (двор/квартира → 422 на уровне схемы)."""

    category: str
    urgency: str
    description: str = Field(max_length=MAX_DESCRIPTION_LENGTH)
    address_type: Literal["building"]
    address_id: int

    @field_validator("category")
    @classmethod
    def validate_category(cls, v: str) -> str:
        return _validate_request_category(v)

    @field_validator("urgency")
    @classmethod
    def validate_urgency(cls, v: str) -> str:
        return validate_canonical_urgency(v)


class UpdateRequestBody(BaseModel):
    # AUD5-APIFE-6: неизвестный ключ — 422, а не 200 с молча выброшенным полем.
    # Тело PATCH'а тут — почти всегда пара «статус + сопровождающий текст»
    # (причина возврата, отчёт о выполнении, вопрос уточнения), и потеря второй
    # половины выглядит для вызывающего как успешный переход: заявка уехала,
    # текст исчез. Ключи сверены с вызовами apiClient.patch/twaClient.patch во
    # фронте — тест `tests/api/test_input_schemas_forbid_extra.py` держит список.
    model_config = ConfigDict(extra="forbid")

    status: Optional[str] = None
    urgency: Optional[str] = None
    executor_id: Optional[int] = None
    # Текстовые поля — лимит канона (MAX_DESCRIPTION_LENGTH, им же бот режет
    # описание); у фронта/TWA своего лимита на них нет. Колонки — Text.
    notes: Optional[str] = Field(None, max_length=MAX_DESCRIPTION_LENGTH)
    completion_report: Optional[str] = Field(None, max_length=MAX_DESCRIPTION_LENGTH)
    # «Решено без выезда» (И4): идёт со status="Выполнена", только менеджер
    # (действие requests.complete_no_visit); фото при этом не требуются.
    no_visit_reason: Optional[str] = Field(None, min_length=1, max_length=MAX_DESCRIPTION_LENGTH)
    manager_confirmed: Optional[bool] = None
    manager_confirmation_notes: Optional[str] = Field(None, max_length=MAX_DESCRIPTION_LENGTH)
    requested_materials: Optional[str] = Field(None, max_length=MAX_DESCRIPTION_LENGTH)
    return_reason: Optional[str] = Field(None, max_length=MAX_DESCRIPTION_LENGTH)
    rating: Optional[int] = None
    # FEAT-группы (followup #2): дашборд «Назначить дежурному» — назначить на
    # ГРУППУ-специализацию по категории заявки (спец резолвит сервер по
    # CATEGORY_TO_SPECIALIZATION). Идёт вместе со status="В работе".
    assign_to_duty: Optional[bool] = None

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in VALID_STATUSES:
            raise ValueError(f"status must be one of: {VALID_STATUSES}")
        return v

    @field_validator("urgency")
    @classmethod
    def validate_urgency(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return validate_canonical_urgency(v)

    @field_validator("rating")
    @classmethod
    def validate_rating(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and (not isinstance(v, int) or v < 1 or v > 5):
            raise ValueError("rating must be an integer between 1 and 5")
        return v


class ChangeCategoryBody(BaseModel):
    """PATCH /requests/{n}/category — смена категории менеджером.

    Отдельное тело, а не поле в `UpdateRequestBody`: ответу нужны флаги
    (передиспетч, несоответствие специализации исполнителя), а edit-ветка
    молча дропает неизвестные поля и отдаёт голую карточку. Только
    SELECTABLE-категории — служебную `engineering` человек не выбирает.
    """
    model_config = ConfigDict(extra="forbid")

    category: str

    @field_validator("category")
    @classmethod
    def validate_category(cls, v: str) -> str:
        return _validate_request_category(v)


class CategoryChangeOut(BaseModel):
    """Итог смены категории: свежая карточка + что произошло с назначением."""
    request: RequestCard
    no_op: bool
    old_category: Optional[str] = None
    new_category: str
    specialization_changed: bool
    old_specialization: Optional[str] = None
    new_specialization: Optional[str] = None
    redispatched: bool
    # Исход передиспетча «Новой»: assigned | grouped | disabled | failed | no_spec;
    # None — передиспетч не требовался (специализация та же / не «Новая» / no_op).
    # disabled/failed/no_spec = заявка осталась «Новая» без группы.
    dispatch_kind: Optional[str] = None
    executor_id: Optional[int] = None
    executor_name: Optional[str] = None
    executor_spec_mismatch: bool
    can_reassign: bool


class CommentBody(BaseModel):
    # A9-P2-11: `media_files` убран — строки уходили в Telegram как file_id
    # (URL тоже принимается) без проверки и без лимита; клиенты поле не шлют.
    # extra="forbid": незнакомый ключ — 422, а не тихий дроп (AUD5-APIFE-6).
    model_config = ConfigDict(extra="forbid")

    text: str = Field(max_length=MAX_DESCRIPTION_LENGTH)
    is_internal: bool = False


class BeforePhotoOut(BaseModel):
    """«Фото до» принято: id в media-service и сколько фото «до» у заявки теперь."""
    media_id: int
    count: int


class ProblemBody(BaseModel):
    """«Проблема» исполнителя: шаблон обязателен, текст — по желанию; для `other` текст обязателен."""
    model_config = ConfigDict(extra="forbid")

    template: Literal["no_material", "not_let_in", "resident_absent", "need_master", "other"]
    text: Optional[str] = Field(default=None, max_length=MAX_DESCRIPTION_LENGTH)

    @model_validator(mode="after")
    def _other_needs_text(self) -> "ProblemBody":
        # «Другое» (решение владельца: проблема = комментарий текстом) без
        # текста ничего не сообщает менеджеру.
        if self.template == "other" and not (self.text or "").strip():
            raise ValueError("text is required for template 'other'")
        return self


class CommentOut(BaseModel):
    id: int
    user_id: int
    comment_type: str
    comment_text: str
    is_internal: bool = False
    created_at: Optional[datetime] = None

    model_config = {"from_attributes": True}
