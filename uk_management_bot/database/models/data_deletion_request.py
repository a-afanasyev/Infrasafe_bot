"""Запрос жителя на удаление своих данных (A12-03, решение владельца 2026-12-08).

Житель просит в личном боте → менеджер подтверждает в «Жителях» дашборда →
профиль обезличивается (`services/anonymization`). Открытый запрос у
пользователя один (частичный уникальный индекс). Строка остаётся после
обезличивания — это след исполнения запроса субъекта (только внутренние id).
"""
from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.sql import func

from uk_management_bot.database.session import Base

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"


class DataDeletionRequest(Base):
    __tablename__ = "data_deletion_requests"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    status = Column(String(20), nullable=False, default=STATUS_PENDING,
                    server_default=STATUS_PENDING)
    requested_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    decided_at = Column(DateTime(timezone=True), nullable=True)
    decided_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    reject_reason = Column(Text, nullable=True)

    __table_args__ = (
        Index("uq_data_deletion_requests_one_pending", "user_id", unique=True,
              postgresql_where=text("status = 'pending'"),
              sqlite_where=text("status = 'pending'")),
    )
