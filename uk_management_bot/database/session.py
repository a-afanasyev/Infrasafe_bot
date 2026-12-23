import asyncio
from contextlib import contextmanager
from typing import Callable, Optional, TypeVar

from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from uk_management_bot.config.settings import settings

# ==============================================
# SYNC DATABASE ENGINE (legacy, постепенно мигрируем)
# ==============================================

# Ожидание чужой блокировки строки не бесконечно: зависший держатель даёт ошибку
# запроса, а не остановку процесса (A15-04). Миграции идут своим движком — без лимита.
LOCK_TIMEOUT_MS = 10_000

# Создаем синхронный движок базы данных
engine = create_engine(
    settings.DATABASE_URL,
    echo=settings.DEBUG,
    # Параметры SQL не попадают в тексты ошибок и echo-лог: среди них ключи
    # шифрования документов жителя (user_documents.encryption_key) и ПДн.
    hide_parameters=True,
    pool_size=10,
    max_overflow=10,
    pool_timeout=60,
    pool_recycle=3600,  # Переиспользование соединений каждый час
    pool_pre_ping=True,  # Проверка соединений перед использованием
    connect_args=(
        {"check_same_thread": False} if "sqlite" in settings.DATABASE_URL
        else {"options": f"-c lock_timeout={LOCK_TIMEOUT_MS}"}
    ),
)

# Создаем фабрику синхронных сессий
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# ==============================================
# ASYNC DATABASE ENGINE (новый подход)
# ==============================================

if "postgresql" in settings.DATABASE_URL:
    # Преобразуем URL для async драйвера (postgresql -> postgresql+asyncpg)
    async_database_url = settings.DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://")

    # Создаем асинхронный движок
    async_engine = create_async_engine(
        async_database_url,
        echo=settings.DEBUG,
        hide_parameters=True,  # см. sync-движок выше
        pool_size=10,
        max_overflow=10,
        pool_timeout=60,
        pool_recycle=3600,
        pool_pre_ping=True,
        connect_args={"server_settings": {"lock_timeout": str(LOCK_TIMEOUT_MS)}},
    )

    # Создаем фабрику асинхронных сессий
    AsyncSessionLocal = async_sessionmaker(
        async_engine,
        class_=AsyncSession,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,  # Важно для async - объекты остаются доступны после commit
    )
else:
    # SQLite dev mode — async engine not supported without aiosqlite
    async_engine = None
    AsyncSessionLocal = None

# ==============================================
# BASE CLASS FOR MODELS
# ==============================================

# Создаем базовый класс для моделей
Base = declarative_base()

# ==============================================
# DATABASE SESSION HELPERS
# ==============================================

def get_db():
    """Получение синхронной сессии базы данных (LEGACY)"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


_T = TypeVar("_T")


async def run_db(unit: Callable[..., _T], *, db: Optional[object] = None) -> _T:
    """AUD3-37 (вариант (б)): цельный sync unit-of-work в worker-потоке.

    ``unit`` — синхронная функция одного аргумента (Session). Сессия открывается
    И закрывается внутри потока (``session_scope``); наружу unit обязан
    возвращать DTO/скаляры, НЕ ORM-объекты: у ORM-строки за пределами потока нет
    живой сессии (lazy-load → DetachedInstanceError), а Session не
    потокобезопасна. Коммит — явный, внутри unit (session_scope close-only).
    Приём отработан на планировщике (П6c, utils/shift_scheduler.py).

    ``db`` — тестовый seam: с переданной сессией unit исполняется синхронно
    прямо на ней (sqlite-сессии тестов однопоточны). В проде хендлер обязан
    передавать None; прокидывать сюда middleware-сессию нельзя — это вернуло бы
    блокировку event loop, ради снятия которой run_db существует (гейт:
    tests/services/test_aud337_async_handlers_gate.py).
    """
    if db is not None:
        return unit(db)

    def _work() -> _T:
        with session_scope() as session:
            return unit(session)

    return await asyncio.to_thread(_work)


class LazySession:
    """AUD3-37 (финал): middleware-сессия, открывающаяся при первом обращении.

    db_middleware кладёт этот прокси в ``data["db"]`` вместо готовой сессии.
    Update, чьи хендлер и middleware не трогают ``db`` (конвертированные на
    ``run_db`` файлы), проходит вообще без middleware-сессии; первый же
    ``db.<attr>`` неконвертированного кода открывает настоящую SessionLocal —
    дальше прокси прозрачен. ``opened`` — для commit/close в middleware:
    их нельзя звать через прокси вслепую, это открыло бы сессию ради закрытия.
    SessionLocal берётся module-global lookup'ом на момент открытия — тестовые
    monkeypatch фабрики работают как с run_db.

    Не определять __bool__/__len__: truthiness обязана оставаться дефолтной
    (всегда True), как у настоящей Session — guard'ы вида ``and db`` в
    require_role (middlewares/auth.py) полагаются на это неявно.
    """

    __slots__ = ("_real",)

    def __init__(self) -> None:
        self._real = None

    @property
    def opened(self) -> bool:
        return self._real is not None

    def __getattr__(self, name):
        if self._real is None:
            self._real = SessionLocal()
        return getattr(self._real, name)


@contextmanager
def session_scope():
    """Синхронная сессия как context manager — гарантирует ``close()`` при любом
    выходе из блока (return, ранний return, исключение). Close-only by design:
    сервисы коммитят явно, поэтому семантика совпадает с legacy ``next(get_db())``,
    но без утечки, где ``next()`` не запускает finally генератора (ARCH-013).

    Использовать вместо ``db = next(get_db())`` в handlers/keyboards::

        with session_scope() as db:
            ...  # db.close() выполнится независимо от того, как завершится блок
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# CODE-03: get_async_db() удалена — не имела потребителей (API использует свой
# get_db в api/dependencies.py), а auto-commit на выходе был миной двойного
# коммита для кода, который коммитит явно. Async-сессии брать напрямую:
# `async with AsyncSessionLocal() as session: ...`
