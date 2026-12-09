"""Сервис учёта материалов: склад, документы, проводки (design, раздел 2).

Только сервис-сервис: UK API проверяет права и ходит сюда с `X-Service-Token`,
`X-Actor-Id` и снапшотом ФИО в `X-Actor-Name` (URL-кодированным). Браузер сюда
не ходит, сервис ядро не вызывает.
"""
import os
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import unquote

from fastapi import Depends, FastAPI, Header, HTTPException
from sqlalchemy import create_engine, inspect

from accounting_service.database import database_url as configured_database_url
from accounting_service.models import Base

TOKEN_MIN_LENGTH = 32


@dataclass(frozen=True)
class Actor:
    id: str
    name: str


def create_app(database_url=None, service_token=None, *, initialize=False):
    url = database_url or configured_database_url()
    token = service_token or os.environ.get("ACCOUNTING_SERVICE_TOKEN", "")
    if len(token) < TOKEN_MIN_LENGTH:
        raise RuntimeError(f"ACCOUNTING_SERVICE_TOKEN must contain at least {TOKEN_MIN_LENGTH} characters")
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
            yield
        finally:
            engine.dispose()

    app = FastAPI(title="Materials Accounting", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.state.engine = engine

    def actor(x_service_token: str = Header(default=""), x_actor_id: str = Header(default=""),
              x_actor_name: str = Header(default="")) -> Actor:
        if not secrets.compare_digest(x_service_token.encode(), token.encode()):
            raise HTTPException(401, "Unauthorized service")
        if not x_actor_id.isdigit() or len(x_actor_id) > 64:
            raise HTTPException(400, "Actor required")
        # Снапшот ФИО уходит в журнал: управляющие символы из %0A/%00 — вон.
        name = "".join(ch for ch in unquote(x_actor_name) if ch.isprintable()).strip()[:200]
        return Actor(id=x_actor_id, name=name or f"user {x_actor_id}")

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
        """Проверка связи и токена для прокси ядра; операции — с этапа 2."""
        return {"status": "ok", "actor_id": who.id}

    return app
