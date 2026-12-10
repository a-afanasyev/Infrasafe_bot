from sqlalchemy import Column, Integer, BigInteger, String, DateTime, Text, ForeignKey, JSON, Boolean, CheckConstraint, Index, text
from sqlalchemy.sql import func
from sqlalchemy.orm import relationship
from uk_management_bot.database.session import Base

class Request(Base):
    __tablename__ = "requests"

    # Инвариант дискриминатор↔FK (план «Обходчик»). Толерантен к address_type IS
    # NULL (немигрированные/legacy строки и существующие тест-фикстуры проходят);
    # как только уровень задан — ровно один соответствующий FK заполнен, прочие
    # NULL. Прод-миграция дополнительно навешивает NOT NULL на address_type.
    __table_args__ = (
        CheckConstraint(
            "address_type IS NULL OR ("
            " (address_type = 'apartment' AND apartment_id IS NOT NULL AND building_id IS NULL AND yard_id IS NULL)"
            " OR (address_type = 'building' AND building_id IS NOT NULL AND apartment_id IS NULL AND yard_id IS NULL)"
            " OR (address_type = 'yard' AND yard_id IS NOT NULL AND apartment_id IS NULL AND building_id IS NULL)"
            " OR (address_type = 'legacy' AND apartment_id IS NULL AND building_id IS NULL AND yard_id IS NULL)"
            ")",
            name="ck_requests_address_type_fk",
        ),
        # PRC-05: idx_requests_category уже был на infrasafe-проде (ручной), решение
        # владельца — закрепить в модели, чтобы получили ОБА прода + baseline.
        # Имя idx_* (не ix_*) сохранено, чтобы infrasafe не пере-создавал индекс.
        # Парный функциональный idx_requests_date_prefix (expr substring) — НЕ в
        # модели (postgres-only, ломает sqlite create_all): создаётся миграцией 037
        # и исключён из alembic check в migration_include.py.
        # Group Intake фаза 2: режим приёмки строго из двух значений — опечатка
        # в новом пути создания дала бы заявку, которую канон трактует как
        # resident (дефолт-ветка), и менеджерское подтверждение перестало бы
        # быть терминальным молча.
        CheckConstraint(
            "acceptance_mode IN ('resident', 'manager')",
            name="ck_requests_acceptance_mode",
        ),
        Index("idx_requests_category", "category"),
        # AUD7-CODE-03: одно исходное сообщение группы (Group Intake) — не более
        # одной заявки. Redis-CAS в pending закрывает гонку правка/подтверждение,
        # но рестарт Redis, истёкший TTL и повторная доставка апдейта переживает
        # только инвариант в БД. Частичный: заявки без источника (бот, дашборд,
        # TWA) не ограничены. Миграция 0019; перед ней дублей на продах не было.
        Index(
            "uq_requests_source_message",
            "source_chat_id",
            "source_message_id",
            unique=True,
            postgresql_where=text("source_message_id IS NOT NULL"),
            sqlite_where=text("source_message_id IS NOT NULL"),
        ),
        # A9-P3-14: провенанс — оба поля или ни одного. Без пары уникальный
        # индекс выше обходится при source_chat_id IS NULL (NULL ≠ NULL).
        # Миграция 0020.
        CheckConstraint(
            "(source_message_id IS NULL) = (source_chat_id IS NULL)",
            name="ck_requests_source_provenance_pair",
        ),
    )

    # НОВЫЙ PRIMARY KEY - номер заявки в формате YYMMDD-NNN
    request_number = Column(String(15), primary_key=True)
    
    # Связь с пользователем (заявителем)
    # DB-050/052: index — заявки часто фильтруются/джойнятся по заявителю.
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    user = relationship("User", back_populates="requests", foreign_keys=[user_id])

    # Основная информация о заявке
    category = Column(String(100), nullable=False)
    # DB-050: index — Kanban/аналитика фильтруют по статусу.
    status = Column(String(50), default="Новая", nullable=False, index=True)
    address = Column(Text, nullable=True)  # Legacy: сохраняем для старых заявок, но делаем nullable
    description = Column(Text, nullable=False)
    apartment = Column(String(20), nullable=True)  # Legacy: заменено на apartment_id
    urgency = Column(String(20), default="low", nullable=False)  # канон-ключ (TASK 17)
    source = Column(String(20), default='bot', nullable=True)

    # Group Intake: происхождение заявки, созданной из ТГ-группы (транзакционно,
    # в той же вставке, что и заявка — audit-строка лишь дублирует best-effort).
    # NULL для всех остальных путей создания.
    source_chat_id = Column(BigInteger, nullable=True)
    source_message_id = Column(BigInteger, nullable=True)

    # Group Intake фаза 2 (staff-группы, менеджерская приёмка):
    # reported_by_user_id — КТО доложил (сотрудник-автор staff-репорта);
    # фиксируется независимо от владельца user_id, чтобы провенанс пережил
    # возможное будущее перевешивание владельца. NULL для остальных путей.
    # acceptance_mode — кто принимает результат: 'resident' (житель, дефолт,
    # весь существующий поток) | 'manager' (staff-репорт: подтверждение
    # менеджера терминально, жительской приёмки/оценки нет).
    reported_by_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    acceptance_mode = Column(
        String(20), nullable=False, server_default="resident", default="resident"
    )

    # Новая система адресов: связь с квартирой из справочника
    apartment_id = Column(Integer, ForeignKey("apartments.id", ondelete="SET NULL"), nullable=True, index=True)

    # 3-уровневый структурированный адрес (план «Обходчик», 2026-06):
    # заявка может быть привязана к двору / дому / квартире. Ровно один из
    # apartment_id/building_id/yard_id заполнен (кроме legacy), уровень фиксирует
    # дискриминатор address_type. Инвариант (тип↔FK) — CHECK в миграции.
    # FK ON DELETE RESTRICT: SET NULL обнулил бы FK при сохранённом address_type
    # → нарушение CHECK; от каскадного удаления защищает purge-гард (addresses).
    building_id = Column(Integer, ForeignKey("buildings.id", ondelete="RESTRICT"), nullable=True, index=True)
    yard_id = Column(Integer, ForeignKey("yards.id", ondelete="RESTRICT"), nullable=True, index=True)
    address_type = Column(String(20), nullable=True)  # legacy|yard|building|apartment
    building_obj = relationship("Building", foreign_keys=[building_id])
    yard_obj = relationship("Yard", foreign_keys=[yard_id])

    # Модуль «Лифты» (Ф1): привязка заявки к лифту и отметка «лифт работает?»
    # со слов заявителя. Без CHECK на категорию — любая заявка может быть о лифте.
    # SET NULL: удаление лифта не должно трогать заявки.
    elevator_id = Column(Integer, ForeignKey("elevators.id", ondelete="SET NULL"), nullable=True, index=True)
    elevator_operational = Column(Boolean, nullable=True)

    # Медиафайлы (JSON массив с file_ids)
    # Формы элементов (читатель — services/request_media_entries.py):
    #   "AgAC…"                         — telegram file_id (бот, legacy);
    #   {"file_id": "…", "type": "…"}   — то же с типом;
    #   {"media_id": N, "type": "…"}    — файл в медиа-сервисе (загрузка через
    #                                     дашборд/TWA, пишет api/routes/media_proxy.py).
    # Колонка — plain JSON без MutableList: изменять только переприсваиванием.
    media_files = Column(JSON, default=list)
    
    # Исполнитель (если назначен)
    # DB-050/052: index — выборка заявок исполнителя ("мои заявки").
    executor_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    executor = relationship("User", foreign_keys=[executor_id])
    
    # Дополнительная информация
    notes = Column(Text, nullable=True)
    completion_report = Column(Text, nullable=True)
    completion_media = Column(JSON, default=list)
    
    # Новые поля для назначений
    assignment_type = Column(String(20), nullable=True)  # 'group' или 'individual'
    assigned_group = Column(String(100), nullable=True)  # специализация группы
    assigned_at = Column(DateTime(timezone=True), nullable=True)
    assigned_by = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    
    # Новые поля для материалов и отчетов
    purchase_materials = Column(Text, nullable=True)  # материалы для закупки (старое поле)
    requested_materials = Column(Text, nullable=True)  # запрошенные материалы от исполнителя
    manager_materials_comment = Column(Text, nullable=True)  # комментарии менеджера к списку
    purchase_history = Column(Text, nullable=True)  # история закупок (для сохранения при смене статуса)

    # Поля для системы приёмки заявок
    is_returned = Column(Boolean, default=False, nullable=False)  # Флаг возвращенной заявки
    return_reason = Column(Text, nullable=True)  # Причина возврата от заявителя
    return_media = Column(JSON, default=list)  # Медиафайлы при возврате
    manager_return_reason = Column(Text, nullable=True)  # Причина возврата МЕНЕДЖЕРОМ (не путать с return_reason жителя)
    returned_at = Column(DateTime(timezone=True), nullable=True)  # Время возврата
    returned_by = Column(Integer, ForeignKey("users.id"), nullable=True)  # Кто вернул
    # Сколько раз работу вернули на доработку (житель или менеджер из
    # «Исполнено»/«Выполнена»); один цикл возврата = +1. Пишет только planner.
    return_count = Column(Integer, nullable=False, server_default="0", default=0)

    # Поля для подтверждения менеджером
    manager_confirmed = Column(Boolean, default=False, nullable=False)  # Подтверждено менеджером
    manager_confirmed_by = Column(Integer, ForeignKey("users.id"), nullable=True)  # Кто подтвердил
    manager_confirmed_at = Column(DateTime(timezone=True), nullable=True)  # Когда подтверждено
    manager_confirmation_notes = Column(Text, nullable=True)  # Комментарии менеджера при подтверждении

    # Системные поля
    # DB-050: index — сортировка/диапазоны по дате создания (ленты, аналитика).
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    completed_at = Column(DateTime(timezone=True), nullable=True)
    # Момент «Выполнена» (сдача работы исполнителем); completed_at — приёмка.
    executed_at = Column(DateTime(timezone=True), nullable=True)
    # «Решено без выезда» (И4, alembic 042): причина менеджера; NULL — обычное
    # выполнение. Пишет только канон (MANAGER_COMPLETE с no_visit_reason).
    no_visit_reason = Column(Text, nullable=True)
    # За чей счёт материалы (Р46): uk / resident / contractor_warranty. Ставит
    # менеджер (`requests.cost_bearer.set`); уходит в операции сервиса учёта.
    cost_bearer = Column(String(30), nullable=False, default="uk", server_default="uk")
    # «Ждёт склад» (И5, alembic 045): момент «Готово» при идущей инвентаризации;
    # заявка закроется сама этим временем после снятия блокировки.
    awaiting_stock_at = Column(DateTime(timezone=True), nullable=True)
    awaiting_stock_by = Column(Integer, nullable=True)  # нажавший исполнитель: закрывает только он
    # ARCH-010: версия статуса для детерминированного event_id
    # (request.status_changed); бампается только при фактической смене статуса.
    status_version = Column(Integer, nullable=False, server_default="0", default=0)
    
    # Обратные связи
    ratings = relationship("Rating", back_populates="request")
    comments = relationship("RequestComment", back_populates="request")
    assignments = relationship("RequestAssignment", back_populates="request")

    # Связь с квартирой из справочника адресов
    apartment_obj = relationship("Apartment", back_populates="requests")
    
    def __repr__(self):
        return f"<Request(request_number={self.request_number}, category={self.category}, status={self.status})>"
    
    @classmethod
    def generate_request_number(cls, db_session, creation_date=None):
        """
        Генерирует уникальный номер для новой заявки
        
        Args:
            db_session: Сессия базы данных
            creation_date: Дата создания (по умолчанию - сегодня)
            
        Returns:
            Уникальный номер заявки в формате YYMMDD-NNN
        """
        # A9-P3-11: модель не импортирует слой сервисов на уровне модуля.
        from uk_management_bot.services.request_number_service import RequestNumberService

        return RequestNumberService.generate_next_number(creation_date, db_session)
    
    def format_number_for_display(self):
        """
        Форматирует номер заявки для отображения пользователю
        
        Returns:
            Отформатированная строка номера
        """
        from uk_management_bot.services.request_number_service import RequestNumberService

        return RequestNumberService.format_for_display(self.request_number)
