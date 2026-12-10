"""Сервис учёта материалов: склад, документы, проводки (design, раздел 2).

Только сервис-сервис: UK API проверяет права и ходит сюда с `X-Service-Token`,
`X-Actor-Id` и снапшотом ФИО в `X-Actor-Name` (URL-кодированным). Браузер сюда
не ходит, сервис ядро не вызывает.
"""
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from accounting_service.api import actor, router
from accounting_service.database import database_url as configured_database_url
from accounting_service.models import Base
from accounting_service.ops.common import Actor, ensure_defaults, launch_date
from accounting_service.ops.purchases import threshold

TOKEN_MIN_LENGTH = 32


def create_app(database_url=None, service_token=None, *, initialize=False):
    url = database_url or configured_database_url()
    token = service_token or os.environ.get("ACCOUNTING_SERVICE_TOKEN", "")
    if len(token) < TOKEN_MIN_LENGTH:
        raise RuntimeError(f"ACCOUNTING_SERVICE_TOKEN must contain at least {TOKEN_MIN_LENGTH} characters")
    launch_date()  # кривое ACCOUNTING_LAUNCH_DATE — отказ старта, а не 500 на каждой операции
    threshold()  # то же для ACCOUNTING_PURCHASE_THRESHOLD
    engine = create_engine(url, pool_pre_ping=True)
    if initialize:  # только изолированные тесты; деплой — через accounting-migrate
        Base.metadata.create_all(engine)

    def migrated() -> bool:
        return set(Base.metadata.tables).issubset(inspect(engine).get_table_names())

    @asynccontextmanager
    async def lifespan(app):
        try:
            if not migrated():
                raise RuntimeError("Run accounting migrations before starting the service")
            with Session(engine) as db, db.begin():
                ensure_defaults(db)
            yield
        finally:
            engine.dispose()

    app = FastAPI(title="Materials Accounting", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.state.engine = engine
    app.state.service_token = token

    @app.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/health")
    def health():
        if not migrated():
            raise HTTPException(503, "Run accounting migrations")
        return {"status": "ok"}

    @app.get("/v1/status")
    def status(who: Actor = Depends(actor)):
        """Проверка связи и токена для прокси ядра."""
        return {"status": "ok", "actor_id": who.id}

    app.include_router(router)

    return app
