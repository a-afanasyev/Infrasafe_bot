"""Каталог действий — ЕДИНСТВЕННОЕ место, где решается «какая роль что может».

Принцип (RBAC A1, вариант O3, 2026-10-10):

* Точка входа (маршрут API, хендлер бота, workflow-команда) спрашивает не
  «есть ли у человека роль manager», а «разрешено ли ему действие
  `staff.manage`». Какие роли дают действие — написано здесь, одной строкой.
* Роли хранятся в `users.roles`. Действие — это имя операции плюс набор
  ролей, которые её разрешают «из коробки» (`default_roles`). Суперадмин может
  переопределить права и завести свои роли в админке — см. `authz/store.py`.
* `approved_only=True` — действие доступно только одобренному аккаунту
  (`users.status == "approved"`); прежний `require_approved_roles`.

Состав ролей у каждого действия на момент введения каталога в точности равен
прежнему гейту — это доказывает снимок прав (tests/rbac_baseline/*.json).
Изменить, кто что может, = поправить строку здесь; снимок покажет разницу,
и это изменение полномочий оформляется отдельно, с решением владельца.

Роль как ПРАВО и роль как ПРИЗНАК — разные вещи. «Назначить на смену можно
только исполнителя» — это свойство человека-объекта, а не право того, кто
назначает; такие проверки остаются сравнением роли и сюда не попадают.
"""
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Iterable, Mapping

# Имена ролей. Канонический реестр — utils/constants.USER_ROLES; здесь — все
# роли, которые встречаются в правах, включая admin и капабилити meter-entry.
APPLICANT = "applicant"
EXECUTOR = "executor"
MANAGER = "manager"
INSPECTOR = "inspector"
ADMIN = "admin"
SYSTEM_ADMIN = "system_admin"
SECURITY_OPERATOR = "security_operator"
RESOURCE_METER_ENTRY = "resource_meter_entry"
# Инженер: эскалации InfraSafe, работа без смены по своей заявке «Инженерный
# разбор», передача мастеру. Выдаётся только вместе с executor (authz/role_set).
ENGINEER = "engineer"
# Диспетчер: приём заявок по телефону (TWA /twa/dispatch). Режим меню с одной
# кнопкой, как у обходчика; дашборд и управление заявками ему не выданы.
DISPATCHER = "dispatcher"
# «Материалы v2»: роли учётной панели. Капабилити — режима меню бота у них нет,
# работают в вебе (и TWA кладовщика); права суммируются с остальными ролями.
MATERIAL_ACCOUNTANT = "material_accountant"
STOREKEEPER = "storekeeper"
DIRECTOR = "director"

KNOWN_ROLES: frozenset[str] = frozenset({
    APPLICANT, EXECUTOR, MANAGER, INSPECTOR, ADMIN, SYSTEM_ADMIN,
    SECURITY_OPERATOR, RESOURCE_METER_ENTRY, ENGINEER, DISPATCHER,
    MATERIAL_ACCOUNTANT, STOREKEEPER, DIRECTOR,
})

#: Роли-капабилити: дают права, но режимом меню (active_role) не бывают.
CAPABILITY_ROLES: frozenset[str] = frozenset({
    RESOURCE_METER_ENTRY, ENGINEER, MATERIAL_ACCOUNTANT, STOREKEEPER, DIRECTOR,
})


def is_menu_mode(role: str) -> bool:
    """Роль, в режим которой можно переключиться: системная, не капабилити.

    Свои роли из админки ролей режимом меню не бывают — меню строится по
    системным ролям, а права своей роли действуют в любом режиме.
    """
    return role in KNOWN_ROLES and role not in CAPABILITY_ROLES


@dataclass(frozen=True)
class Action:
    """Именованная операция и роли, которые её разрешают.

    `default_roles` — права «из коробки», записанные здесь. Админка ролей
    (`authz/store.py`, таблицы rbac_*) может их переопределить; `roles` —
    действующий набор с учётом переопределений, его и читают все проверки.
    `superadmin_only` — действие только для суперадмина из `ADMIN_USER_IDS`:
    ролям не выдаётся и в админке не редактируется.
    `superadmin_bypass` — суперадмин проходит действие независимо от своих
    ролей (админка ролей: иначе её можно было бы «запереть»). Флаг явный, а не
    по префиксу ключа: новое действие не получает обход случайно.
    """

    key: str
    default_roles: frozenset[str]
    title: str
    approved_only: bool = False
    superadmin_only: bool = False
    superadmin_bypass: bool = False

    @property
    def roles(self) -> frozenset[str]:
        # Ленивый импорт: store опирается на каталог.
        from uk_management_bot.authz.store import effective_roles

        return effective_roles(self)

    def allows(self, roles: Iterable[str]) -> bool:
        current = self.roles
        return any(role in current for role in roles)


def _action(key: str, roles: Iterable[str], title: str, *, approved_only: bool = False,
            superadmin_only: bool = False, superadmin_bypass: bool = False) -> Action:
    return Action(key=key, default_roles=frozenset(roles), title=title,
                  approved_only=approved_only, superadmin_only=superadmin_only,
                  superadmin_bypass=superadmin_only or superadmin_bypass)


_M, _A, _E, _AP = MANAGER, ADMIN, EXECUTOR, APPLICANT
_I, _SA, _SO = INSPECTOR, SYSTEM_ADMIN, SECURITY_OPERATOR
_EN, _MA, _SK, _D = ENGINEER, MATERIAL_ACCOUNTANT, STOREKEEPER, DIRECTOR

_ACTIONS: tuple[Action, ...] = (
    # ---------------------------------------------------------- заявки
    _action("requests.create", {_AP}, "Подать заявку и получить адреса для неё", approved_only=True),
    _action("requests.create_inspection", {_I}, "Создать заявку обхода", approved_only=True),
    _action("requests.update", {_M, _AP, _E}, "Редактировать заявку (бизнес-проверки внутри)"),
    _action("requests.execute", {_E}, "Работать с заявками как исполнитель: пул, взять, выполнить, проблема"),
    _action("requests.own", {_AP}, "Действия автора со своей заявкой: отменить новую, оценить"),
    _action("requests.manage", {_M}, "Управлять заявками: смена категории, назначение дежурным, правка любой"),
    # Вернуть отменённую заявку в работу (решение владельца 2026-11-23): только
    # суперадмин из ADMIN_USER_IDS. Само право проверяет канон (ADMIN_RESTORE,
    # признак актора is_superadmin); ключ каталога — для кнопки в дашборде.
    _action("requests.restore_cancelled", set(),
            "Вернуть отменённую заявку в работу (только суперадмин)", superadmin_only=True),
    _action("requests.read_all", {_M, ENGINEER},
            "Видеть любую заявку: карточка и список без ограничения «свои/назначенные»"),
    _action("requests.internal_comments", {_M, _A, ENGINEER}, "Видеть и писать внутренние комментарии заявки"),
    _action("requests.stats", {_M, ENGINEER}, "Статистика заявок"),
    # Платный вызов модели — только менеджер; готовый отчёт видят все с requests.stats.
    _action("requests.problems", {_M}, "Запуск ИИ-разбора проблем по заявкам"),
    _action("requests.engineering", {ENGINEER},
            "Инженерный разбор: эскалации InfraSafe, работа без смены, передача мастеру"),
    # Инженер: доска заявок и живой поток (смотреть и передавать эскалации);
    # разделы персонала/смен/адресов — по своим действиям, ему не выданы.
    _action("dashboard.use", {_A, _M, ENGINEER}, "Вход в основной веб-дашборд управления"),
    _action("dashboard.live", {_M, ENGINEER}, "Живой поток событий дашборда (WebSocket)"),
    # Подсказка интерфейса: кнопка «прикрепить фото» в карточке. Сервер пускает
    # загрузку всем, у кого есть доступ к заявке (check_request_access).
    _action("requests.photos.attach", {_M, _SA, ENGINEER}, "Дашборд: кнопка прикрепить фото к заявке"),
    _action("requests.complete_no_visit", {_M}, "Закрыть заявку «решено без выезда» (без фото)"),
    _action("requests.photos.manage", {_M}, "Удалить или заменить любое фото работ заявки"),
    _action("requests.materials.own", {_E}, "Материалы своей заявки: черновик расхода, фиксация обрезка"),
    _action("requests.cost_bearer.set", {_M}, "Указать, за чей счёт материалы заявки"),
    _action("callcenter.use", {_M, DISPATCHER}, "Колл-центр: заявки по звонку"),
    _action("feedback.manage", {_M}, "Обратная связь жителей"),
    _action("group_intake.manage", {_M}, "Group Intake: группы и заявки из чатов"),
    _action("board.configure", {_M}, "Настройка табло"),
    _action("notices.manage", {_M}, "Новости и уведомления жителям"),
    _action("outages.announce", {_E}, "Отключения: объявление сантехником на смене"),
    _action("cleaning.work", {_E}, "Уборка: задания уборщицы и фото этажей", approved_only=True),
    _action("cleaning.read", {_M}, "Уборка: план домов, привязка, нагрузка, контроль", approved_only=True),
    _action("cleaning.manage", {_M}, "Уборка: правка планов, привязок и настроек", approved_only=True),
    _action("passport.read", {_M, _I, ENGINEER}, "Паспорт дома: просмотр, журнал, редакции", approved_only=True),
    _action("passport.edit", {_M, ENGINEER}, "Паспорт дома: заполнение и статус до «Заполнен»",
            approved_only=True),
    _action("passport.sign", {_M}, "Паспорт дома: подписание и возврат в работу", approved_only=True),
    _action("auto_manager.configure", {_M, _A}, "Настройка автоматического менеджера"),
    _action("work_reports.moderate", {_M}, "Модерация отчётов о работах", approved_only=True),
    # ---------------------------------------------------------- персонал и смены
    _action("staff.manage", {_M}, "Сотрудники: список, приглашения, активация, роли"),
    _action("shifts.manage", {_M}, "Смены: создание, шаблоны, чтение, передачи"),
    _action("shifts.own", {_E}, "Свои смены исполнителя: начать, закончить, передать"),
    # ---------------------------------------------------------- адреса и жители
    _action("addresses.manage", {_M}, "Справочник адресов: изменение и модерация"),
    _action("addresses.read", {_M, _I, DISPATCHER, _MA}, "Чтение дворов и домов", approved_only=True),
    # 4.5: списки квартир с лицевыми счетами — бухгалтеру для сверки; диспетчеру и инспектору нет.
    _action("addresses.apartments.read", {_M, _MA}, "Чтение списков квартир", approved_only=True),
    _action("residents.manage", {_M}, "Жители: список, карточка, модерация, документы"),
    # A12-03: подтвердить запрос жителя на удаление данных — профиль обезличивается
    # необратимо, поэтому отдельное действие, а не часть residents.manage.
    _action("residents.anonymize", {_M}, "Жители: подтвердить или отклонить запрос на удаление данных"),
    _action("apartments.moderate", {_M, _A}, "Одобрить или отклонить заявку жителя на привязку квартиры"),
    # ---------------------------------------------------------- прочие модули
    _action("payments.manage", {_M, _A}, "Контроль платежей", approved_only=True),
    _action("payments.read", {_M, _A, _MA}, "Контроль платежей: только чтение", approved_only=True),
    # ---------------------------------------------------------- учёт материалов (v2)
    # Матрица — design «Материалы v2», раздел 6. Мастеру цены не отдаются:
    # ни одно действие accounting.* исполнителю не выдано.
    _action("accounting.panel", {_SK, _EN, _M, _MA, _D}, "Учёт материалов: вход в учётную панель",
            approved_only=True),
    _action("accounting.stock.read", {_SK, _EN, _M, _MA, _D}, "Учёт материалов: склад, движения, цены",
            approved_only=True),
    _action("accounting.catalog.manage", {_EN, _M, _MA}, "Учёт материалов: справочник материалов и поставщиков",
            approved_only=True),
    # Решение владельца 2026-12-15: фото позиции («как выглядит на складе») грузит и кладовщик —
    # отдельное действие, справочник целиком ему не открывается.
    _action("accounting.materials.photo", {_SK, _EN, _M, _MA}, "Учёт материалов: фото позиций справочника",
            approved_only=True),
    _action("accounting.receipts.post", {_SK, _EN, _M, _MA}, "Учёт материалов: приход", approved_only=True),
    # Решение владельца 2026-12-12: перенос даты прихода — бухгалтер материалов и суперадмин.
    _action("accounting.receipts.redate", {_MA}, "Учёт материалов: перенос даты прихода",
            approved_only=True, superadmin_bypass=True),
    _action("accounting.purchases.manage", {_EN}, "Учёт материалов: закупки", approved_only=True),
    _action("accounting.purchases.approve", {_M}, "Учёт материалов: утверждение закупок", approved_only=True),
    _action("accounting.issues.object", {_EN, _M, _MA}, "Учёт материалов: списание без заявки",
            approved_only=True),
    _action("accounting.issues.backdate", {_M, _MA}, "Учёт материалов: списание задним числом и без фото",
            approved_only=True),
    _action("accounting.issues.resolve", {_EN, _M, _MA}, "Учёт материалов: разбор позиций «нет в справочнике»",
            approved_only=True),
    _action("accounting.issues.reverse", {_M, _MA}, "Учёт материалов: сторно", approved_only=True),
    # Решение владельца 2026-12-12: по умолчанию — только суперадмин; ролям можно
    # выдать в «Роли и права» (поэтому bypass, а не superadmin_only).
    _action("accounting.records.delete", set(),
            "Учёт материалов: удаление ошибочных документов и записей справочников",
            approved_only=True, superadmin_bypass=True),
    _action("accounting.waste.decide", {_EN, _M, _MA}, "Учёт материалов: решение по обрезкам и отходам",
            approved_only=True),
    _action("accounting.inventory.manage", {_SK, _MA}, "Учёт материалов: инвентаризация", approved_only=True),
    # Кладовщик считает, бухгалтер проводит (design 4.1): цену излишка ставит бухгалтер.
    _action("accounting.inventory.post", {_MA}, "Учёт материалов: провести ведомость инвентаризации",
            approved_only=True),
    _action("accounting.inventory.unlock", {_M}, "Учёт материалов: снять блокировку склада",
            approved_only=True),
    _action("accounting.periods.close", {_MA}, "Учёт материалов: закрытие месяца, акты, выгрузка",
            approved_only=True),
    _action("accounting.reports.read", {_EN, _M, _MA, _D}, "Учёт материалов: регистры и отчёты",
            approved_only=True),
    _action("resources.launch", {_M, _SA, _A}, "Вход в учёт ресурсов"),
    _action("resources.admin", {_SA, _A}, "Учёт ресурсов: роль администратора у сервиса (иначе — оператор)"),
    _action("resources.meter_entry", {RESOURCE_METER_ENTRY}, "Ввод показаний счётчиков из Mini App",
            approved_only=True),
    _action("elevators.lookup", {_AP, _E, _I, _M, ENGINEER, DISPATCHER}, "Лифты дома при подаче заявки", approved_only=True),
    _action("elevators.read", {_E, _M, ENGINEER}, "Лифты: реестр, карточка, статус, ТО", approved_only=True),
    _action("elevators.manage", {_M, ENGINEER}, "Лифты: изменение реестра и календаря", approved_only=True),
    # ---------------------------------------------------------- охрана (access-api)
    _action("access.events.read", {_SO, _M, _SA}, "Охрана: события и пропуска", approved_only=True),
    _action("access.photos.read", {_SO, _M, _SA}, "Охрана: фото проездов", approved_only=True),
    _action("access.operator", {_SO, _M, _SA}, "Охрана: пульт оператора", approved_only=True),
    _action("access.presence.read", {_M, _SA, _SO}, "Охрана: кто на парковке", approved_only=True),
    _action("access.live", {_SO, _M, _SA}, "Охрана: живой поток событий", approved_only=True),
    _action("access.registry.manage", {_M, _SA}, "Охрана: база авто и заявок, история", approved_only=True),
    _action("access.management", {_M, _SA}, "Охрана: управление доступом", approved_only=True),
    _action("access.zones.manage", {_M, _SA}, "Охрана: зоны и шлагбаумы", approved_only=True),
    _action("access.metrics.read", {_M, _SA}, "Охрана: метрики модуля", approved_only=True),
    _action("access.equipment.manage", {_SA}, "Охрана: оборудование", approved_only=True),
    _action("access.diagnostics", {_SA}, "Охрана: диагностика", approved_only=True),
    _action("access.resident.self", {_AP}, "Охрана: свои авто и пропуска жителя", approved_only=True),
    # ---------------------------------------------------------- бот
    # Бот исторически пускает admin наравне с manager и не смотрит на статус —
    # отсюда отдельные действия, а не переиспользование API-шных.
    _action("admin_panel.use", {_A, _M}, "Бот: админ-панель и менеджерские экраны"),
    _action("management.decide", {_M}, "Решения именно менеджера (без admin): назначение, приёмка, workflow"),
    _action("execution.work", {_E}, "Бот: экраны и команды исполнителя"),
    _action("execution.view", {_E, _M, _A}, "Бот: просмотр исполнительских разделов"),
    _action("shift_transfers.approve", {_M}, "Бот: одобрение передачи смены"),
    _action("shift_transfers.respond", {_E, _M}, "Бот: ответ на передачу смены"),
    _action("shifts.history", {_A, _M, _E}, "Бот: история и просмотр смен"),
    _action("elevators.technician", {_E, _M, _A, ENGINEER}, "Бот: раздел лифтов"),
    # ---------------------------------------------------------- роли и права
    # Просмотр страницы «Роли и права» и ролей сотрудников. Суперадмин видит
    # её всегда; остальным — по ролям (по умолчанию менеджер, только чтение).
    _action("rbac.view", {_M}, "Роли и права: просмотр", superadmin_bypass=True),
    # Изменение ролей, их прав и ролей сотрудников — только суперадмин из
    # ADMIN_USER_IDS. Ролям не выдаётся: иначе админка могла бы раздать сама себя.
    _action("rbac.manage", set(), "Роли и права: изменение (только суперадмин)", superadmin_only=True),
)

ACTIONS: Mapping[str, Action] = MappingProxyType({a.key: a for a in _ACTIONS})


def get_action(key: str) -> Action:
    """Действие по ключу. Неизвестный ключ — ошибка сразу, а не тихий отказ."""
    try:
        return ACTIONS[key]
    except KeyError:
        raise KeyError(f"Неизвестное действие RBAC: {key!r} — добавьте его в authz/catalog.py") from None


def actions_for_roles(roles: Iterable[str]) -> frozenset[str]:
    """Все действия, которые дают перечисленные роли (без учёта статуса)."""
    role_set = set(roles)
    return frozenset(a.key for a in _ACTIONS if a.roles & role_set)


#: Роли «из коробки»: в админке их нельзя удалить, только поменять права.
SYSTEM_ROLES: frozenset[str] = KNOWN_ROLES


def _validate() -> None:
    keys = [a.key for a in _ACTIONS]
    duplicates = {k for k in keys if keys.count(k) > 1}
    if duplicates:
        raise RuntimeError(f"Дубли действий в каталоге: {sorted(duplicates)}")
    for action in _ACTIONS:
        unknown = action.default_roles - KNOWN_ROLES
        if action.superadmin_only:
            if action.default_roles:
                raise RuntimeError(f"Действие {action.key} только для суперадмина — роли ему не выдаются")
            continue
        # Пустой набор допустим только с обходом суперадмина: «по умолчанию — только
        # суперадмин, ролям выдаётся в админке» (accounting.records.delete).
        if (not action.default_roles and not action.superadmin_bypass) or unknown:
            raise RuntimeError(f"Действие {action.key}: пустой или неизвестный набор ролей {sorted(unknown)}")


_validate()
