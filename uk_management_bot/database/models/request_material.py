"""Материалы заявки («Материалы v2», design 3.1) и протокол их проведения (2.1).

* ``request_material_lines`` — черновик расхода мастера и след проведения.
  ``request_number`` — строка без FK: строки переживают удаление заявки.
  ``material_id IS NULL`` — «нет в справочнике» (Р25), ждёт разбора.
* ``material_postings`` — состояние проведения в БД ядра (Redis в протоколе не
  участвует: цена ошибки — двойное списание). ``lines`` — неизменяемый снимок.

Склад, цены и себестоимость живут в сервисе учёта; ядро знает только id.
"""
from sqlalchemy import CheckConstraint, Column, Date, DateTime, Index, Integer, JSON, Numeric, String, Text
from sqlalchemy.sql import func

from uk_management_bot.database.session import Base

LINE_KINDS = ("used", "waste")
# draft → posting (вошла в незавершённое проведение, правки закрыты) → posted;
# unresolved — «нет в справочнике» после выполнения; при разборе → posted,
# old_stock («из старых запасов, без списания», И10) или rejected.
LINE_STATES = ("draft", "posting", "posted", "unresolved", "old_stock", "rejected", "waste_pending", "waste_posted")
# Обрезок: мастер фиксирует с фото → waste_pending (остаток не меняется) →
# решение учётной роли: waste_posted (операция `waste` в сервисе) или rejected.
LINE_OPEN_STATES = ("draft", "posting")
# prepared → posted_external (сервис провёл) → applied (статус заявки сменён);
# failed — сервис отказал, строки вернулись в draft.
# reversing/reversed — компенсация: сервис списал, а заявка так и не закрылась.
POSTING_STATES = ("prepared", "posted_external", "applied", "failed", "reversing", "reversed")
POSTING_OPEN_STATES = ("prepared", "posted_external", "reversing")
COST_BEARERS = ("uk", "resident", "contractor_warranty")


class RequestMaterialLine(Base):
    __tablename__ = "request_material_lines"
    __table_args__ = (
        CheckConstraint("qty > 0", name="ck_request_material_lines_qty_positive"),
        Index("ix_request_material_lines_request_state", "request_number", "state"),
        Index("ix_request_material_lines_material_state", "material_id", "state"),
    )

    line_id = Column(String(36), primary_key=True)
    request_number = Column(String(20), nullable=False)
    kind = Column(String(10), nullable=False, default="used")
    material_id = Column(Integer, nullable=True)
    material_name = Column(String(300), nullable=False)
    unit = Column(String(30), nullable=True)
    qty = Column(Numeric(12, 3), nullable=False)
    state = Column(String(20), nullable=False, default="draft")
    posting_id = Column(String(36), nullable=True)
    issue_id = Column(Integer, nullable=True)
    # Обрезок (`kind='waste'`): обязательное фото (Р29), media-service.
    photo_media_id = Column(Integer, nullable=True)
    added_by = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    posted_at = Column(DateTime(timezone=True), nullable=True)


class MaterialPosting(Base):
    __tablename__ = "material_postings"
    __table_args__ = (Index("ix_material_postings_request_state", "request_number", "state"),)

    posting_id = Column(String(36), primary_key=True)
    request_number = Column(String(20), nullable=False)
    state = Column(String(20), nullable=False, default="prepared")
    op_date = Column(Date, nullable=False)
    lines = Column(JSON, nullable=False)
    # Снапшот заявки (адрес, исполнитель, за чей счёт) — тоже неизменен: повтор
    # с другим снимком сервис отверг бы как другое содержимое ключа.
    snapshot = Column(JSON, nullable=False)
    lines_hash = Column(String(64), nullable=False)
    result = Column(JSON, nullable=True)
    actor_id = Column(Integer, nullable=False)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # Начало последней отправки в сервис: доведение не трогает posting, пока
    # отправка может быть в полёте (таймаут клиента ≪ STALE_PREPARED).
    sent_at = Column(DateTime(timezone=True), nullable=True)
    posted_at = Column(DateTime(timezone=True), nullable=True)
    applied_at = Column(DateTime(timezone=True), nullable=True)
