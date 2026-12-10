# Импорт всех моделей для автоматического создания таблиц

from .user import User
from .request import Request
from .shift import Shift
from .shift_template import ShiftTemplate
from .shift_schedule import ShiftSchedule
from .shift_assignment import ShiftAssignment
from .shift_transfer import ShiftTransfer
from .rating import Rating
from .audit import AuditLog
from .notification import Notification
from .refresh_token import RefreshToken
from .user_verification import UserDocument, UserVerification, AccessRights, DocumentType, VerificationStatus, AccessLevel

# Модели справочника адресов
from .yard import Yard
from .building import Building
from .apartment import Apartment
from .user_apartment import UserApartment
from .user_yard import UserYard

# Webhook integration
from .webhook_outbox import WebhookOutbox
from .webhook_inbox import WebhookInbox

# Счётчик номеров заявок (PR5: gap-safe генерация YYMMDD-NNN)
from .request_number_counter import RequestNumberCounter

# Invite nonce tracking
from .invite_nonce import InviteNonce

# Resident-board public page config
from .board_config import BoardConfig

# Singleton-конфиг автоматического менеджера (авто-назначение заявок)
from .auto_manager_config import AutoManagerConfig

# Обратная связь (жалобы/пожелания)
from .feedback import Feedback

# Складской учёт материалов (закупки и движение матсредств)
from .material import Material, MaterialReceipt, MaterialIssue, MaterialIssueAllocation
from .request_material import MaterialPosting, RequestMaterialLine

# Визуальные отчёты о выполненных работах (публичная лента «до/после»)
from .work_report import WorkReport

# Комментарии и назначения заявок
from .request_comment import RequestComment
from .request_assignment import RequestAssignment

# Group Intake: реестр мониторимых ТГ-групп
from .monitored_group import MonitoredGroup
from .news_item import NewsItem, NewsWatchConfig
from .notice import Notice
# A12-03: запросы жителей на удаление своих данных
from .data_deletion_request import DataDeletionRequest

# Лифты: реестр, журнал статусов, график ТО/освидетельствований + singleton-конфиг
from .elevator import Elevator, ElevatorStatusEvent, ElevatorMaintenanceOccurrence
from .elevators_config import ElevatorsConfig

# Уборка: версии плана дома, назначения, задания на день, фото, журнал, жалобы
from .cleaning import (
    CleaningAssignment,
    CleaningBuildingSettings,
    CleaningComplaint,
    CleaningDay,
    CleaningPhoto,
    CleaningPlanVersion,
    CleaningRules,
    CleaningTask,
    CleaningTaskEvent,
)

# Паспорт дома: рабочий паспорт, подписанные редакции, журнал, фото
from .building_passport import (
    BuildingPassport,
    BuildingPassportEvent,
    BuildingPassportPhoto,
    BuildingPassportRevision,
)

# Админка ролей: роли, их права и версия для сброса кэша прав
from .rbac import RbacRole, RbacRolePermission, RbacState

# Владельцы лицевых счетов из выгрузки Mening Uyim (подсказка при проверке жителя)
from .account_owner import AccountOwner, AccountOwnerPhone

__all__ = [
    'User',
    'MaterialPosting',
    'RequestMaterialLine',
    'DataDeletionRequest',
    'Request',
    'Shift',
    'ShiftTemplate',
    'ShiftSchedule',
    'ShiftAssignment',
    'ShiftTransfer',
    'Rating',
    'AuditLog',
    'Notification',
    'RefreshToken',
    'UserDocument',
    'UserVerification',
    'AccessRights',
    'DocumentType',
    'VerificationStatus',
    'AccessLevel',
    'Yard',
    'Building',
    'Apartment',
    'UserApartment',
    'UserYard',
    'WebhookOutbox',
    'WebhookInbox',
    'InviteNonce',
    'BoardConfig',
    'AutoManagerConfig',
    'NewsItem',
    'NewsWatchConfig',
    'Notice',
    'Feedback',
    'RequestNumberCounter',
    'Material',
    'MaterialReceipt',
    'MaterialIssue',
    'MaterialIssueAllocation',
    'WorkReport',
    'RequestComment',
    'RequestAssignment',
    'MonitoredGroup',
    'Elevator',
    'ElevatorStatusEvent',
    'ElevatorMaintenanceOccurrence',
    'ElevatorsConfig',
    'RbacRole',
    'RbacRolePermission',
    'RbacState',
    'AccountOwner',
    'AccountOwnerPhone',
    'CleaningAssignment',
    'CleaningBuildingSettings',
    'CleaningComplaint',
    'CleaningDay',
    'CleaningPhoto',
    'CleaningPlanVersion',
    'CleaningRules',
    'CleaningTask',
    'CleaningTaskEvent',
    'BuildingPassport',
    'BuildingPassportEvent',
    'BuildingPassportPhoto',
    'BuildingPassportRevision',
]
