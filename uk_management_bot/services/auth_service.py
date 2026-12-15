from sqlalchemy.orm import Session
from sqlalchemy import func
from uk_management_bot.database.models.user import User
from uk_management_bot.database.models.audit import AuditLog
from uk_management_bot.services.document_purge import PurgeResult, purge_documents_sync
from uk_management_bot.services.users.privileged import is_privileged_target
from uk_management_bot.services.residents.approval_rules import account_refusal
from uk_management_bot.authz.catalog import is_menu_mode
from uk_management_bot.authz.role_set import BOT_ASSIGNABLE_ROLES, role_set_error
from dataclasses import dataclass
from typing import List, Literal
import logging
import secrets
import json
from uk_management_bot.utils.redis_rate_limiter import is_rate_limited
from uk_management_bot.utils.auth_helpers import (
    legacy_role_filter,
    sync_legacy_role,
    legacy_primary_role,
    parse_roles_safe,
)

logger = logging.getLogger(__name__)

#: Итог одобрения из бота: "ok" или код отказа правила доступа (approval_rules).
ApproveResult = Literal["ok", "phone_required", "verification_required", "error"]
UnblockResult = Literal["approved", "pending", "error"]

# Роли — корень доверия: их выдаёт уже доверенный пользователь (инвайт/сид/пароль),
# поэтому они не проходят гейт верификации и не должны висеть в очереди одобрения.
TRUSTED_VERIFICATION_ROLES = {"manager", "admin"}

# Роли персонала: их выдача по инвайту означает, что человек пришёл РАБОТАТЬ,
# а не жить, — см. process_invite_join_sync.
_STAFF_ROLES = {"executor", "manager", "inspector", "dispatcher"}

# Капабилити, а не «жительство»: resource_meter_entry открывает Mini App «Ввод
# показаний» и может стоять у кого угодно, поэтому при подсчёте «чистого
# кандидата» он не учитывается.
_CAPABILITY_ROLES = {"resource_meter_entry"}


@dataclass(frozen=True)
class DeleteUserOutcome:
    ok: bool
    purge: PurgeResult


def _enforce_trusted_verification(db, user, granted_roles) -> None:
    """Если пользователю выданы доверенные роли — помечаем verified.

    Делает состояние «manager/admin в pending» непредставимым: иначе такой
    пользователь застрянет — кнопка одобрения в панели сотрудников защищена
    guard'ом «нельзя менять статус менеджера/админа».

    Переход закрывает проверку — документы и ключи удаляются в той же
    транзакции (до смены статуса, см. services/document_purge). Гигиены медиа
    здесь нет (вызывающие — разные sync-цепочки): blob'ы нечитаемы, id — в лог.
    """
    if not TRUSTED_VERIFICATION_ROLES & set(granted_roles or []):
        return
    if user.verification_status != "verified":
        purge = purge_documents_sync(db, user)
        if purge.media_ids:
            logger.warning(
                "Пользователь %s получил доверенную роль: документы удалены, blob'ы %s "
                "остались в Media Service (ключи уничтожены)", user.id, list(purge.media_ids),
            )
    user.verification_status = "verified"


class AuthService:
    def __init__(self, db: Session):
        # CODE-06: in-memory rate-limit словарь удалён — реальный лимит
        # смены ролей идёт через Redis (try_set_active_role_with_rate_limit).
        self.db = db

    def get_or_create_user_sync(self, telegram_id: int, username: str = None,
                                first_name: str = None, last_name: str = None) -> User:
        """Получить или создать пользователя (sync-ядро).

        AUD3-07/AUD5-ARCH-1: тело метода целиком синхронно (SQL без единого
        ``await``), поэтому оно вынесено в sync-ядро — его зовут sync-юниты,
        которые ``run_db`` уводит в worker-поток. ``async``-обёртка ниже
        сохранена байт-в-байт по контракту для неконвертированных вызывающих.
        """
        user = self.db.query(User).filter(User.telegram_id == telegram_id).first()

        if not user:
            user = User(
                telegram_id=telegram_id,
                username=username,
                first_name=first_name,
                last_name=last_name,
                roles='["applicant"]',
                active_role="applicant",
                status="pending"
            )
            self.db.add(user)
            self.db.commit()
            self.db.refresh(user)
            logger.info(f"Создан новый пользователь: {telegram_id}")

        return user

    async def get_or_create_user(self, telegram_id: int, username: str = None,
                                first_name: str = None, last_name: str = None) -> User:
        """Получить или создать пользователя (async-обёртка над sync-ядром)."""
        return self.get_or_create_user_sync(
            telegram_id=telegram_id,
            username=username,
            first_name=first_name,
            last_name=last_name,
        )

    async def get_user_by_telegram_id(self, telegram_id: int) -> User:
        """Получить пользователя по Telegram ID"""
        return self.db.query(User).filter(User.telegram_id == telegram_id).first()
    
    def process_invite_join_sync(self, telegram_id: int, invite_data: dict,
                                 username: str = None, first_name: str = None,
                                 last_name: str = None) -> User:
        """
        Обрабатывает присоединение по инвайту (sync-ядро)

        AUD3-07/AUD5-ARCH-1: единственный ``await`` в исходном теле вёл в
        ``get_or_create_user``, которая сама целиком синхронна — здесь зовётся
        её sync-ядро. Всё остальное — SQL, поэтому метод пригоден для
        sync-юнита под ``run_db``; async-обёртка ниже сохраняет контракт.

        Args:
            telegram_id: Telegram ID пользователя
            invite_data: Данные из токена приглашения
            username: Username пользователя
            first_name: Имя пользователя
            last_name: Фамилия пользователя

        Returns:
            Обновлённый объект User
        """
        try:
            # Получаем или создаём пользователя
            user = self.get_or_create_user_sync(
                telegram_id=telegram_id,
                username=username,
                first_name=first_name,
                last_name=last_name
            )

            # Добавляем роль если её нет
            role = invite_data["role"]
            current_roles = parse_roles_safe(user.roles)  # COD-01: JSON+CSV

            # Свежий кандидат — тот, кто жителем ещё не пожил. Строку с ролью
            # applicant создаёт первый же /start, ДО того как человек ответит
            # «кто вы», поэтому её наличие само по себе ничего не значит.
            # Считаем ДО добавления новой роли.
            was_fresh_candidate = (
                user.status == "pending"
                and set(current_roles) - _CAPABILITY_ROLES == {"applicant"}
            )

            # Добавляем новую роль если её нет
            if role not in current_roles:
                current_roles.append(role)

            # Пришёл по стафф-инвайту, жителем не был — роль жителя снимаем,
            # иначе он висит разом в «Жителях» и «Сотрудниках», а операции над
            # его аккаунтом из «Жителей» отбивает guard мультиролевого.
            # НАСТОЯЩЕГО жителя (status approved, есть квартиры и заявки),
            # которого позже пригласили сотрудником, не трогаем — снятие роли
            # отняло бы у него доступ к собственным заявкам.
            if role in _STAFF_ROLES and was_fresh_candidate:
                current_roles = [r for r in current_roles if r != "applicant"]

            user.roles = json.dumps(current_roles)

            # Менеджер/админ по инвайту — корень доверия, не держим в pending
            _enforce_trusted_verification(self.db, user, [role])

            # Устанавливаем специализацию для исполнителей
            if role == "executor" and invite_data.get("specialization"):
                user.specialization = invite_data["specialization"]
            
            # Устанавливаем активную роль если это первая роль
            if not user.active_role or user.active_role not in current_roles:
                user.active_role = role
            
            # Устанавливаем статус pending до одобрения
            user.status = "pending"
            
            self.db.commit()
            self.db.refresh(user)
            
            logger.info(f"Пользователь {telegram_id} присоединился по инвайту с ролью {role}")
            return user

        except Exception as e:
            logger.error(f"Ошибка обработки инвайта для {telegram_id}: {e}")
            self.db.rollback()
            raise

    async def process_invite_join(self, telegram_id: int, invite_data: dict,
                                  username: str = None, first_name: str = None,
                                  last_name: str = None) -> User:
        """Присоединение по инвайту (async-обёртка над sync-ядром)."""
        return self.process_invite_join_sync(
            telegram_id=telegram_id,
            invite_data=invite_data,
            username=username,
            first_name=first_name,
            last_name=last_name,
        )

    # ═══ МЕТОДЫ МОДЕРАЦИИ ПОЛЬЗОВАТЕЛЕЙ ═══
    
    def approve_user(self, user_id: int, approved_by: int, comment: str = "") -> "ApproveResult":
        """Одобрить пользователя (pending -> approved).

        -> "ok" | код отказа правила доступа ("phone_required",
        "verification_required") | "error". Сравнивать ТОЛЬКО с "ok":
        любой код — непустая строка, и `if result:` принял бы отказ за успех.
        """
        try:
            # A12-P3-01: строка под блокировкой — два модератора иначе читают
            # один статус и пишут поверх друг друга (как веб-путь residents/core).
            # populate_existing: цель могла уже лежать в сессии (карточка) — без
            # него ORM отдаст статус до блокировки.
            user = (self.db.query(User).filter(User.id == user_id)
                    .populate_existing().with_for_update().first())
            if not user:
                logger.warning(f"Пользователь {user_id} не найден для одобрения")
                return "error"
            if user.status == 'approved':
                logger.info(f"Пользователь {user_id} уже одобрен")
                return "ok"
            # A12-06: одобрение — путь `pending -> approved` (в т. ч. менеджера
            # после инвайта). Из blocked/deleted привилегированную цель оно не
            # возвращает: иначе обходило бы отказ unblock_user (A10-INT-01).
            if user.status != 'pending' and self._refuse_privileged(user, "одобрение"):
                return "error"
            # Отказ — возвращаемый код, не исключение: общий except ниже его
            # не проглотит и не превратит в безликий "error".
            refusal = account_refusal(user)
            if refusal is not None:
                logger.info(f"Одобрение {user_id} отклонено правилом доступа: {refusal}")
                return refusal

            old_status = user.status
            user.status = 'approved'
            
            # CODE-02: переиспользуем уже загруженный user — без повторных SELECT
            audit = AuditLog(
                action="user_approved",
                user_id=approved_by,
                telegram_user_id=user.telegram_id,  # Telegram ID одобряемого пользователя
                details=json.dumps({
                    "target_user_id": user_id,
                    "old_status": old_status,
                    "new_status": "approved",
                    "comment": comment,
                    "timestamp": str(self.db.execute(func.now()).scalar())
                })
            )
            self.db.add(audit)
            self.db.commit()
            
            logger.info(f"Пользователь {user_id} одобрен менеджером {approved_by}")
            return "ok"

        except Exception as e:
            logger.error(f"Ошибка одобрения пользователя {user_id}: {e}")
            self.db.rollback()
            return "error"
    
    @staticmethod
    def _refuse_privileged(user: User, action: str) -> bool:
        """A10-INT-01: модерация привилегированной цели (manager/admin/суперадмин)
        отказывается здесь, в общей точке бота, — API делает то же через
        `_ensure_not_privileged`. True — отказ (вызывающий возвращает False)."""
        if is_privileged_target(user):
            logger.warning(
                "Отказ: %s привилегированного пользователя id=%s", action, user.id
            )
            return True
        return False

    def block_user(self, user_id: int, blocked_by: int, reason: str = "") -> bool:
        """
        Заблокировать пользователя (любой статус -> blocked)
        
        Args:
            user_id: ID пользователя для блокировки
            blocked_by: ID менеджера, который блокирует
            reason: Причина блокировки
            
        Returns:
            True если операция успешна
        """
        try:
            # A12-P3-01: строка под блокировкой — два модератора иначе читают
            # один статус и пишут поверх друг друга (как веб-путь residents/core).
            # populate_existing: цель могла уже лежать в сессии (карточка) — без
            # него ORM отдаст статус до блокировки.
            user = (self.db.query(User).filter(User.id == user_id)
                    .populate_existing().with_for_update().first())
            if not user:
                logger.warning(f"Пользователь {user_id} не найден для блокировки")
                return False
            if self._refuse_privileged(user, "блокировка"):
                return False

            # Проверяем текущий статус
            if user.status == 'blocked':
                logger.info(f"Пользователь {user_id} уже заблокирован")
                return True
            
            old_status = user.status
            user.status = 'blocked'
            # AUTH-02: заблокированный теряет все веб/TWA-сессии сразу.
            from uk_management_bot.services.users.status import revoke_user_sessions_sync
            revoke_user_sessions_sync(self.db, user.id)
            
            # CODE-02: переиспользуем уже загруженный user — без повторного SELECT
            audit = AuditLog(
                action="user_blocked",
                user_id=blocked_by,
                telegram_user_id=user.telegram_id,  # Telegram ID блокируемого пользователя
                details=json.dumps({
                    "target_user_id": user_id,
                    "old_status": old_status,
                    "new_status": "blocked",
                    "reason": reason,
                    "timestamp": str(self.db.execute(func.now()).scalar())
                })
            )
            self.db.add(audit)
            self.db.commit()
            
            logger.info(f"Пользователь {user_id} заблокирован менеджером {blocked_by}")
            return True
            
        except Exception as e:
            logger.error(f"Ошибка блокировки пользователя {user_id}: {e}")
            self.db.rollback()
            return False
    
    def unblock_user(self, user_id: int, unblocked_by: int, comment: str = "") -> "UnblockResult":
        """Разблокировать пользователя.

        -> "approved" | "pending" | "error". Житель без телефона или без
        подтверждённой верификации уходит в "pending" (вернётся в онбординг) —
        то же правило, что у API `residents.core.unblock_account`.
        """
        try:
            # A12-P3-01: строка под блокировкой — два модератора иначе читают
            # один статус и пишут поверх друг друга (как веб-путь residents/core).
            # populate_existing: цель могла уже лежать в сессии (карточка) — без
            # него ORM отдаст статус до блокировки.
            user = (self.db.query(User).filter(User.id == user_id)
                    .populate_existing().with_for_update().first())
            if not user:
                logger.warning(f"Пользователь {user_id} не найден для разблокировки")
                return "error"
            if self._refuse_privileged(user, "разблокировка"):
                return "error"

            # Проверяем текущий статус
            if user.status != 'blocked':
                logger.warning(f"Пользователь {user_id} не заблокирован (статус: {user.status})")
                return "error"

            old_status = user.status
            new_status = "pending" if account_refusal(user) else "approved"
            user.status = new_status

            # CODE-02: переиспользуем уже загруженный user — без повторного SELECT
            audit = AuditLog(
                action="user_unblocked",
                user_id=unblocked_by,
                telegram_user_id=user.telegram_id,  # Telegram ID разблокируемого пользователя
                details=json.dumps({
                    "target_user_id": user_id,
                    "old_status": old_status,
                    "new_status": new_status,
                    "comment": comment,
                    "timestamp": str(self.db.execute(func.now()).scalar())
                })
            )
            self.db.add(audit)
            self.db.commit()

            logger.info(f"Пользователь {user_id} разблокирован менеджером {unblocked_by} → {new_status}")
            return new_status

        except Exception as e:
            logger.error(f"Ошибка разблокировки пользователя {user_id}: {e}")
            self.db.rollback()
            return "error"
    
    def assign_role(self, user_id: int, role: str, assigned_by: int, comment: str = "",
                    commit: bool = True) -> bool:
        """
        Назначить роль пользователю
        
        Args:
            user_id: ID пользователя
            role: Роль для назначения (applicant, executor, manager)
            assigned_by: ID менеджера, который назначает роль
            comment: Комментарий к назначению
            commit: BUG-156 п.7 — False, когда транзакцией владеет вызывающий
                (пакетное применение набора ролей одним коммитом)
            
        Returns:
            True если операция успешна
        """
        try:
            user = self.db.query(User).filter(User.id == user_id).first()
            if not user:
                logger.warning(f"Пользователь {user_id} не найден для назначения роли")
                return False
            if self._refuse_privileged(user, "назначение роли"):
                return False

            # Валидируем роль
            if role not in BOT_ASSIGNABLE_ROLES:
                logger.warning(f"Недопустимая роль: {role}")
                return False
            
            # Получаем текущие роли (COD-01: канонический парсер, JSON+CSV)
            current_roles = parse_roles_safe(user.roles)
            
            # Проверяем, есть ли уже такая роль
            if role in current_roles:
                logger.info(f"Пользователь {user_id} уже имеет роль {role}")
                return True
            
            # Добавляем новую роль
            old_roles = current_roles.copy()
            current_roles.append(role)
            user.roles = json.dumps(current_roles)

            # Назначение manager/admin — корень доверия, сразу verified
            _enforce_trusted_verification(self.db, user, [role])

            # Если это первая роль или активная роль не установлена
            if not user.active_role or user.active_role not in current_roles:
                user.active_role = role
            
            # CODE-02: переиспользуем уже загруженный user — без повторного SELECT
            audit = AuditLog(
                action="role_assigned",
                user_id=assigned_by,
                telegram_user_id=user.telegram_id,  # Telegram ID пользователя, которому назначается роль
                details=json.dumps({
                    "target_user_id": user_id,
                    "old_roles": old_roles,
                    "new_roles": current_roles,
                    "assigned_role": role,
                    "comment": comment,
                    "timestamp": str(self.db.execute(func.now()).scalar())
                })
            )
            self.db.add(audit)
            if commit:
                self.db.commit()
            
            logger.info(f"Роль {role} назначена пользователю {user_id} менеджером {assigned_by}")
            return True
            
        except Exception as e:
            logger.error(f"Ошибка назначения роли {role} пользователю {user_id}: {e}")
            self.db.rollback()
            return False
    
    def remove_role(self, user_id: int, role: str, removed_by: int, comment: str = "",
                    commit: bool = True) -> bool:
        """
        Удалить роль у пользователя
        
        Args:
            user_id: ID пользователя
            role: Роль для удаления
            removed_by: ID менеджера, который удаляет роль
            comment: Комментарий к удалению
            
        Returns:
            True если операция успешна
        """
        try:
            user = self.db.query(User).filter(User.id == user_id).first()
            if not user:
                logger.warning(f"Пользователь {user_id} не найден для удаления роли")
                return False
            if self._refuse_privileged(user, "снятие роли"):
                return False

            # Получаем текущие роли (COD-01: канонический парсер, JSON+CSV)
            current_roles = parse_roles_safe(user.roles)
            
            # Проверяем, есть ли такая роль
            if role not in current_roles:
                logger.info(f"У пользователя {user_id} нет роли {role}")
                return True
            
            # Проверяем, что не удаляем последнюю роль
            if len(current_roles) == 1 and role in current_roles:
                logger.warning(f"Нельзя удалить последнюю роль {role} у пользователя {user_id}")
                return False
            # Бот снимает только роли со своими кнопками (callback_data шлёт
            # клиент): инженер и свои роли — из веб-админки. Итоговый набор —
            # по общему инварианту (executor не снять, пока есть engineer).
            invalid = ("роль меняется только в веб-админке ролей"
                       if role not in BOT_ASSIGNABLE_ROLES
                       else role_set_error(r for r in current_roles if r != role))
            if invalid:
                logger.warning(f"Снятие роли {role} у пользователя {user_id} отклонено: {invalid}")
                return False
            
            # Удаляем роль
            old_roles = current_roles.copy()
            current_roles.remove(role)
            user.roles = json.dumps(current_roles)
            
            # Если удаляем активную роль, назначаем другую
            if user.active_role == role:
                user.active_role = next((r for r in current_roles if is_menu_mode(r)), current_roles[0])
            
            # CODE-02: переиспользуем уже загруженный user — без повторного SELECT
            audit = AuditLog(
                action="role_removed",
                user_id=removed_by,
                telegram_user_id=user.telegram_id,  # Telegram ID пользователя, у которого удаляется роль
                details=json.dumps({
                    "target_user_id": user_id,
                    "old_roles": old_roles,
                    "new_roles": current_roles,
                    "removed_role": role,
                    "comment": comment,
                    "timestamp": str(self.db.execute(func.now()).scalar())
                })
            )
            self.db.add(audit)
            if commit:
                self.db.commit()
            
            logger.info(f"Роль {role} удалена у пользователя {user_id} менеджером {removed_by}")
            return True
            
        except Exception as e:
            logger.error(f"Ошибка удаления роли {role} у пользователя {user_id}: {e}")
            self.db.rollback()
            return False
    
    def get_user_roles(self, user_id: int) -> List[str]:
        """
        Получить список ролей пользователя
        
        Args:
            user_id: ID пользователя
            
        Returns:
            Список ролей
        """
        try:
            user = self.db.query(User).filter(User.id == user_id).first()
            if not user:
                return []
            # COD-01: канонический парсер (JSON+CSV)
            return parse_roles_safe(user.roles)

        except Exception as e:
            logger.error(f"Ошибка получения ролей пользователя {user_id}: {e}")
            return []
    
    def get_users_by_role_sync(self, role: str) -> list[User]:
        """Получить пользователей по роли (sync; SQL-level filtering).

        CODE-07: точный элемент JSON-массива ролей, не подстрока (DB-049:
        ``roles_contain`` через ``legacy_role_filter``).
        """
        # A9-P3-11: только roles — ветка `User.active_role == role` включала в
        # получателей (админ-уведомления с ПД) держателя устаревшей active_role.
        return self.db.query(User).filter(
            User.status == "approved",
            legacy_role_filter(role),
        ).all()

    def make_admin_by_password_sync(self, telegram_id: int, password: str) -> bool:
        """Назначить пользователя администратором по паролю (sync)."""
        from uk_management_bot.config.settings import settings

        # A9-P2-4: defence in depth — при выключенном флаге роль не выдаётся
        # даже с верным паролем (напр. FSM-состояние осталось с момента,
        # когда флаг был включён).
        if not settings.ADMIN_COMMAND_ENABLED:
            logger.warning(f"Попытка /admin при выключенном ADMIN_COMMAND_ENABLED от {telegram_id}")
            return False

        if not secrets.compare_digest(password.encode('utf-8'), settings.ADMIN_PASSWORD.encode('utf-8')):
            logger.warning(f"Неверный пароль администратора от пользователя {telegram_id}")
            return False

        user = self.db.query(User).filter(User.telegram_id == telegram_id).first()
        if user:
            old_roles = parse_roles_safe(user.roles)
            sync_legacy_role(user, "manager")
            user.status = "approved"
            # SEC-06 (least privilege): /admin выдаёт только manager,
            # а не весь набор ролей скопом.
            user.roles = '["manager"]'
            user.active_role = "manager"
            _enforce_trusted_verification(self.db, user, ["manager"])
            # A9-P2-4: след выдачи — в audit_logs той же транзакцией, не только в лог.
            self.db.add(AuditLog(
                action="admin_command_role_grant",
                user_id=user.id,
                telegram_user_id=telegram_id,
                details={
                    "via": "/admin",
                    "old_roles": old_roles,
                    "new_roles": ["manager"],
                },
            ))
            self.db.commit()
            logger.info(f"Пользователь {telegram_id} назначен администратором по паролю")
            return True
        return False

    async def set_active_role(self, telegram_id: int, role: str) -> bool:
        """Установить активную роль, если она присутствует у пользователя.

        Возвращает True при успехе.
        """
        user = self.db.query(User).filter(User.telegram_id == telegram_id).first()
        if not user:
            return False
        # Собираем список ролей из нового поля или fallback к старому
        # (COD-01: канонический парсер, JSON+CSV)
        roles_list = parse_roles_safe(user.roles)
        if not roles_list:
            legacy = legacy_primary_role(user)
            if legacy:
                roles_list = [legacy]
        if role not in roles_list:
            return False
        user.active_role = role
        self.db.commit()
        return True

    async def try_set_active_role_with_rate_limit(self, telegram_id: int, role: str, window_seconds: int = 10) -> tuple[bool, str | None]:
        """Пытается сменить активную роль с учётом rate‑limit и пишет аудит при успехе.

        Возвращает (ok, reason). reason ∈ {"rate_limited", "not_allowed", None}.
        """
        # Проверка rate‑limit с поддержкой Redis
        rate_limit_key = f"role_switch_{telegram_id}"
        if await is_rate_limited(rate_limit_key, 1, window_seconds):
            return False, "rate_limited"

        # Получаем пользователя и старую роль
        user = self.db.query(User).filter(User.telegram_id == telegram_id).first()
        if not user:
            return False, "not_allowed"

        old_role = user.active_role or legacy_primary_role(user)

        ok = await self.set_active_role(telegram_id, role)
        if not ok:
            return False, "not_allowed"

        # Пишем аудит (best-effort)
        try:
            self.db.add(
                AuditLog(
                    user_id=user.id if user else None,
                    action="role_switched",
                    details={"old_role": old_role, "new_role": role},
                )
            )
            self.db.commit()
        except Exception as audit_err:
            logger.warning(f"Не удалось записать аудит смены роли: {audit_err}")

        return True, None

    def delete_user(self, user_id: int, deleted_by: int, reason: str = "") -> bool:
        """Удалить пользователя; True — успех (контракт для employee_management).

        Медиа-гигиены здесь нет — её делают вызывающие
        `delete_user_purging_documents` после run_db.
        """
        return self.delete_user_purging_documents(user_id, deleted_by, reason).ok

    def delete_user_purging_documents(
        self, user_id: int, deleted_by: int, reason: str = "",
    ) -> "DeleteUserOutcome":
        """
        Удалить пользователя из базы данных

        Строка пользователя лочится (FOR UPDATE — сериализация с загрузкой
        документа), документы и ключи удаляются в той же транзакции; наружу —
        PurgeResult для гигиены медиа после commit.

        Args:
            user_id: ID пользователя для удаления
            deleted_by: ID менеджера, который удаляет
            reason: Причина удаления
        """
        failed = DeleteUserOutcome(False, PurgeResult(None))
        try:
            user = self.db.query(User).filter(User.id == user_id).with_for_update().first()
            if not user:
                logger.warning(f"Пользователь {user_id} не найден для удаления")
                return failed
            if self._refuse_privileged(user, "удаление"):
                return failed

            # Сохраняем информацию о пользователе для аудита
            user_info = {
                "telegram_id": user.telegram_id,
                "username": user.username,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "role": legacy_primary_role(user),
                "roles": user.roles,
                "status": user.status,
                "created_at": str(user.created_at) if user.created_at else None
            }
            
            # Создаем запись в аудит логе перед удалением
            audit = AuditLog(
                action="user_deleted",
                user_id=deleted_by,
                telegram_user_id=user.telegram_id,  # Сохраняем Telegram ID удаляемого пользователя
                details=json.dumps({
                    "deleted_user_id": user_id,
                    "deleted_user_info": user_info,
                    "reason": reason,
                    "timestamp": str(self.db.execute(func.now()).scalar())
                })
            )
            self.db.add(audit)
            
            # Удаляем связанные записи в правильном порядке
            from uk_management_bot.database.models.user_verification import UserVerification, AccessRights

            # 1. Удаляем документы пользователя (и ключи шифрования)
            purge = purge_documents_sync(self.db, user)
            logger.info(f"Удалено {purge.count} документов пользователя {user_id}")
            
            # 2. Удаляем записи верификации
            verifications = self.db.query(UserVerification).filter(UserVerification.user_id == user_id).all()
            for verification in verifications:
                self.db.delete(verification)
            logger.info(f"Удалено {len(verifications)} записей верификации пользователя {user_id}")
            
            # 3. Удаляем права доступа
            access_rights = self.db.query(AccessRights).filter(AccessRights.user_id == user_id).all()
            for right in access_rights:
                self.db.delete(right)
            logger.info(f"Удалено {len(access_rights)} прав доступа пользователя {user_id}")
            
            # 4. Удаляем уведомления пользователя
            from uk_management_bot.database.models.notification import Notification
            notifications = self.db.query(Notification).filter(Notification.user_id == user_id).all()
            for notification in notifications:
                self.db.delete(notification)
            logger.info(f"Удалено {len(notifications)} уведомлений пользователя {user_id}")
            
            # 5. Удаляем оценки (ratings) связанные с заявками пользователя
            from uk_management_bot.database.models.request import Request
            from uk_management_bot.database.models.rating import Rating

            # Сначала получаем все заявки пользователя
            user_requests = self.db.query(Request).filter(Request.user_id == user_id).all()
            request_numbers = [req.request_number for req in user_requests]

            # Удаляем все оценки для этих заявок
            ratings_deleted = 0
            if request_numbers:
                ratings = self.db.query(Rating).filter(Rating.request_number.in_(request_numbers)).all()
                for rating in ratings:
                    self.db.delete(rating)
                ratings_deleted = len(ratings)
            logger.info(f"Удалено {ratings_deleted} оценок для заявок пользователя {user_id}")

            # Также удаляем оценки, которые оставил сам пользователь (как заявитель)
            user_ratings = self.db.query(Rating).filter(Rating.user_id == user_id).all()
            for rating in user_ratings:
                self.db.delete(rating)
            logger.info(f"Удалено {len(user_ratings)} оценок, оставленных пользователем {user_id}")

            # 6. Теперь удаляем заявки пользователя
            for request in user_requests:
                self.db.delete(request)
            logger.info(f"Удалено {len(user_requests)} заявок пользователя {user_id}")

            # 7. Удаляем смены пользователя
            from uk_management_bot.database.models.shift import Shift
            shifts = self.db.query(Shift).filter(Shift.user_id == user_id).all()
            for shift in shifts:
                self.db.delete(shift)
            logger.info(f"Удалено {len(shifts)} смен пользователя {user_id}")

            # 8. Удаляем связи пользователя с квартирами
            from uk_management_bot.database.models.user_apartment import UserApartment
            user_apartments = self.db.query(UserApartment).filter(UserApartment.user_id == user_id).all()
            for user_apartment in user_apartments:
                self.db.delete(user_apartment)
            logger.info(f"Удалено {len(user_apartments)} связей с квартирами пользователя {user_id}")

            # 9. Удаляем связи пользователя с дворами
            from uk_management_bot.database.models.user_yard import UserYard
            user_yards = self.db.query(UserYard).filter(UserYard.user_id == user_id).all()
            for user_yard in user_yards:
                self.db.delete(user_yard)
            logger.info(f"Удалено {len(user_yards)} связей с дворами пользователя {user_id}")

            # 10. Обнуляем granted_by в записях дворов, где этот пользователь давал доступ
            granted_yards = self.db.query(UserYard).filter(UserYard.granted_by == user_id).all()
            for yard in granted_yards:
                yard.granted_by = None
            logger.info(f"Обновлено {len(granted_yards)} записей дворов (обнулено granted_by)")

            # 11. Наконец удаляем самого пользователя
            self.db.delete(user)
            self.db.commit()
            
            logger.info(f"Пользователь {user_id} (telegram_id: {user_info['telegram_id']}) удален менеджером {deleted_by}")
            return DeleteUserOutcome(True, purge)

        except Exception as e:
            logger.error(f"Ошибка удаления пользователя {user_id}: {e}")
            self.db.rollback()
            return failed
