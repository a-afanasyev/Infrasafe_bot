"""DomainOp `close_material_draft`: черновик материалов закрывается вместе со
сменой статуса на «Выполнена», в транзакции раннера (design 2.1, шаг 5).

* `posting_id` есть → проведённое сервисом списание применяется: строки
  `posting` → `posted` с id операции, posting → `applied`, комментарий
  `type='material'` в историю заявки.
* строки «нет в справочнике» (`material_id IS NULL`) → `unresolved` — очередь
  разбора (Р25, И10).
* осталась строка из справочника в `draft`/`posting` без применённого
  проведения → отказ: на этом пути материалы не проведены (бот, старый PATCH),
  и закрыть заявку молча значило бы потерять списание. Исключение — «решено
  без выезда»: материалов не было, непроведённый черновик → `rejected`.

Одна логика для sync- и async-раннера: функции получают уже загруженные строки.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from uk_management_bot.database.models.request_material import MaterialPosting, RequestMaterialLine
from uk_management_bot.database.models.request_comment import RequestComment
from uk_management_bot.utils.request_workflow import WorkflowError

COMMENT_TYPE_MATERIAL = "material"


class MaterialsNotPosted(WorkflowError):
    """Есть материал из справочника, а проведения нет (путь без протокола)."""


def _qty(value) -> str:
    return format(Decimal(str(value)).normalize(), "f")


def plan_close(lines: list[RequestMaterialLine], posting: Optional[MaterialPosting],
               request_number: str, *, no_visit: bool = False) -> Optional[str]:
    """Изменить строки и проведение на месте; вернуть текст комментария или None."""
    now = datetime.now(timezone.utc)
    issued: dict[str, int] = {}
    if posting is not None:
        if posting.request_number != request_number or posting.state != "posted_external":
            raise WorkflowError(f"close_material_draft: проведение {posting.posting_id} не готово к применению")
        issued = issued_by_line(posting.result)
        if issued is None or set(issued) != {row["line_id"] for row in posting.lines}:
            # Сервис ответил не по контракту: применять нечего, доведение сторнирует.
            raise WorkflowError("posting_result_invalid")
    posted: list[RequestMaterialLine] = []
    for line in lines:
        if line.kind != "used" or line.state not in ("draft", "posting"):
            continue
        if line.material_id is None:
            line.state = "unresolved"
        elif line.line_id in issued:
            line.state, line.issue_id, line.posted_at = "posted", issued[line.line_id], now
            posted.append(line)
        elif no_visit:
            line.state = "rejected"
        else:
            raise MaterialsNotPosted("materials_not_posted")
    if posting is not None:
        posting.state, posting.applied_at = "applied", now
    if not posted:
        return None
    # Текст комментария уходит в БД (request_comments), экранирование — в точке вывода.
    items = "; ".join(f"{line.material_name} — {_qty(line.qty)} {line.unit or ''}".rstrip()  # html-raw: в БД
                      for line in posted)
    return f"Материалы: {items}"  # html-raw: комментарий в БД, не сообщение Telegram


def issued_by_line(result) -> Optional[dict[str, int]]:
    """`line_id → issue_id` из ответа сервиса; None — ответ не по контракту."""
    try:
        return {str(row["line_id"]): int(row["issue_id"]) for row in result["issues"]}
    except (KeyError, TypeError, ValueError):
        return None


def comment_row(request_number: str, author_id: int, text: str) -> RequestComment:
    return RequestComment(request_number=request_number, user_id=author_id, comment_text=text,
                          comment_type=COMMENT_TYPE_MATERIAL, is_internal=True)


def apply_sync(db, request_number: str, posting_id: Optional[str], author_id: int, *,
               no_visit: bool = False) -> None:
    lines = (db.query(RequestMaterialLine)
             .filter(RequestMaterialLine.request_number == request_number,
                     RequestMaterialLine.state.in_(("draft", "posting")))
             .with_for_update().all())
    posting = db.get(MaterialPosting, posting_id, with_for_update=True) if posting_id else None
    if posting_id and posting is None:
        raise WorkflowError(f"close_material_draft: проведение {posting_id} не найдено")
    text = plan_close(lines, posting, request_number, no_visit=no_visit)
    if text:
        db.add(comment_row(request_number, author_id, text))


async def apply_async(db, request_number: str, posting_id: Optional[str], author_id: int, *,
                      no_visit: bool = False) -> None:
    from sqlalchemy import select
    lines = list((await db.execute(
        select(RequestMaterialLine).where(RequestMaterialLine.request_number == request_number,
                                          RequestMaterialLine.state.in_(("draft", "posting")))
        .with_for_update())).scalars())
    posting = await db.get(MaterialPosting, posting_id, with_for_update=True) if posting_id else None
    if posting_id and posting is None:
        raise WorkflowError(f"close_material_draft: проведение {posting_id} не найдено")
    text = plan_close(lines, posting, request_number, no_visit=no_visit)
    if text:
        db.add(comment_row(request_number, author_id, text))
