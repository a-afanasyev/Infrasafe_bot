import os

from sqlalchemy import URL


def database_url():
    """БД `uk_accounting` живёт в общем `uk-postgres` (design, развилка 1)."""
    if os.getenv("ACCOUNTING_DATABASE_URL"):
        return os.environ["ACCOUNTING_DATABASE_URL"]
    return URL.create(
        "postgresql+psycopg2", username=os.getenv("ACCOUNTING_DB_USER", "accounting_app"),
        password=os.environ["ACCOUNTING_DB_PASSWORD"], host=os.getenv("ACCOUNTING_DB_HOST", "postgres"),
        port=5432, database="uk_accounting")
