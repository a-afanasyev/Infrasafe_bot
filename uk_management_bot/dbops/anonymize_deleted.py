"""Разовое обезличивание уже удалённых пользователей (A13-06).

У пользователей, удалённых до A12-03 (мягкое удаление «Жителей»/«Сотрудников»),
остались ФИО, телефон, username, Telegram ID. Тем же сервисом, что и по запросу
жителя (`services/anonymization`), — заявки остаются, журнал без ПДн.

По умолчанию — только подсчёт. Запуск в контейнере api:
    python -m uk_management_bot.dbops.anonymize_deleted            # сколько
    python -m uk_management_bot.dbops.anonymize_deleted --apply     # выполнить
    python -m uk_management_bot.dbops.anonymize_deleted --rescrub [--apply]
        # дочистить журнал уже обезличенных (A15-08: ФИО в строковых details)
Каждый пользователь — отдельная транзакция; в вывод — только числа и id.
"""
import argparse
import asyncio
import sys

from sqlalchemy import select

from uk_management_bot.database.models.user import User
from uk_management_bot.database.session import AsyncSessionLocal
from uk_management_bot.services import anonymization

REASON = "Обезличен разовым проходом A13-06 (удалён ранее)"


async def candidate_ids() -> list[int]:
    async with AsyncSessionLocal() as db:
        rows = await db.execute(select(User.id).where(
            User.deleted_at.is_not(None), User.telegram_id >= 0).order_by(User.id))
        return [r[0] for r in rows]


async def run(apply: bool) -> int:
    ids = await candidate_ids()
    print(f"удалённых и не обезличенных: {len(ids)}")
    if not apply:
        print("режим подсчёта — ничего не изменено (для выполнения: --apply)")
        return 0
    done = failed = 0
    for user_id in ids:
        async with AsyncSessionLocal() as db:
            try:
                user = await db.get(User, user_id)
                result = await anonymization.anonymize_user(
                    db, user, confirmed_by_id=None, reason=REASON)
                await db.commit()
            except Exception as e:  # noqa: BLE001 — один сбой не останавливает проход
                await db.rollback()
                failed += 1
                print(f"id={user_id}: ошибка {type(e).__name__}", file=sys.stderr)
                continue
        await anonymization.cleanup_after_commit(result)
        done += 1
    print(f"обезличено: {done}, ошибок: {failed}")
    return 1 if failed else 0


async def rescrub(apply: bool) -> int:
    async with AsyncSessionLocal() as db:
        ids = (await db.execute(select(User.id).where(User.telegram_id < 0).order_by(User.id))).scalars().all()
        rows = [await anonymization.rescrub_audit(db, user_id) for user_id in ids]
        await (db.commit() if apply else db.rollback())
    print(f"обезличенных: {len(ids)}, строк журнала с ПДн: {sum(rows)}"
          + (" — очищены" if apply else " (подсчёт, ничего не изменено; для выполнения: --apply)"))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="выполнить (без флага — только подсчёт)")
    parser.add_argument("--rescrub", action="store_true", help="дочистить журнал уже обезличенных")
    args = parser.parse_args()
    sys.exit(asyncio.run((rescrub if args.rescrub else run)(args.apply)))


if __name__ == "__main__":
    main()
