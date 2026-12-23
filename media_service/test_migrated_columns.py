"""Preflight старта знает каждую колонку из migrations/*.sql (A15-P3-04)."""
import pathlib
import re

from app.main import _MIGRATED_COLUMNS

MIGRATIONS = pathlib.Path(__file__).parent / "migrations"


def test_preflight_lists_every_migrated_column():
    added = {
        column: path.name
        for path in MIGRATIONS.glob("*.sql")
        for column in re.findall(
            r"ALTER TABLE media_files\s+ADD COLUMN IF NOT EXISTS (\w+)", path.read_text()
        )
    }
    assert _MIGRATED_COLUMNS == added
