"""Проведение расхода по протоколу design 2.1 и сторно.

Одна команда на все виды расхода: на заявку (`request`), на объект без заявки
(`object`), отходы (`waste`). Ключ идемпотентности — `posting_id`: повтор с
тем же содержимым возвращает прежний результат, с другим — 409. Снимок
проводится целиком или не проводится: любая ошибка откатывает транзакцию.
"""
import hashlib
import json
import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from accounting_service.core.fifo import (
    BatchView, InsufficientStockError, ValidationError, allocate_fifo, parse_qty, total_cost,
)
from accounting_service.models import Batch, Issue, IssueAllocation, IssuePosting, LedgerEntry, Material
from accounting_service.ops.common import (
    Actor, OpError, add_entry, audit, check_op_date, is_period_open, lock_period, lock_warehouse,
    low_stock, posting_rule, today,
)

DOC_TYPES = ("request", "object", "waste")
OBJECT_KINDS = ("building", "yard", "general")
COST_BEARERS = ("uk", "resident", "contractor_warranty")
SNAPSHOT_FIELDS = ("request_number", "yard_name", "building_name", "apartment", "executor_id", "executor_name")
MAX_LINES = 100


def content_hash(command: dict) -> str:
    """Хэш содержимого команды без ключа. Порядок строк и запись числа («1» и
    «1.0») не важны: законный повтор не должен получить `posting_conflict`."""
    body = {k: v for k, v in command.items() if k != "posting_id"}
    body["lines"] = sorted(({**line, "qty": Decimal(str(line["qty"])).normalize()} for line in command["lines"]),
                           key=lambda line: str(line["line_id"]))
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def _purpose(command: dict) -> str:
    if command["doc_type"] == "object":
        return "general" if command["object_kind"] == "general" else "object"
    return command["doc_type"]


def _validate(command: dict) -> None:
    doc_type = command["doc_type"]
    if doc_type not in DOC_TYPES:
        raise OpError("validation", "неизвестный вид расхода")
    if not command["lines"] or len(command["lines"]) > MAX_LINES:
        raise OpError("validation", f"в списании от 1 до {MAX_LINES} строк")
    if command.get("cost_bearer", "uk") not in COST_BEARERS:
        raise OpError("validation", "неизвестно, за чей счёт")
    if doc_type in ("request", "waste") and not command.get("request_number"):
        raise OpError("validation", "нужен номер заявки")
    if doc_type == "object":
        if command.get("object_kind") not in OBJECT_KINDS:
            raise OpError("validation", "укажите объект: дом, двор или общие расходы")
        if not (command.get("reason") or "").strip():
            raise OpError("reason_required", "укажите причину списания без заявки")
    if doc_type != "request" and not command.get("photo_media_ids") and not command.get("no_photo_reason"):
        raise OpError("photos_required", "приложите фото или укажите, почему его нет")
    line_ids = [line["line_id"] for line in command["lines"]]
    if len(set(line_ids)) != len(line_ids):
        raise OpError("validation", "строки снимка повторяются")
    if doc_type != "object":
        command["object_kind"] = None  # дом/двор/общие — только у списания без заявки


def _lock_batches(db: Session, warehouse_id: int, material_ids: list[int]) -> dict[int, list[Batch]]:
    """Партии всех материалов снимка одним запросом в порядке блокировок."""
    rows = db.execute(select(Batch).where(
        Batch.warehouse_id == warehouse_id, Batch.material_id.in_(material_ids), Batch.qty_remaining > 0)
        .order_by(Batch.material_id, Batch.op_date, Batch.id).with_for_update()).scalars()
    batches: dict[int, list[Batch]] = {mid: [] for mid in material_ids}
    for batch in rows:
        batches[batch.material_id].append(batch)
    return batches


def _issue_line(db: Session, command: dict, line: dict, batches: list[Batch], *, warehouse_id: int,
                op_date: date, actor: Actor, rule) -> Issue:
    material = db.get(Material, line["material_id"])
    if material is None:
        raise OpError("material_not_found", "материал не найден", 404, {"material_id": line["material_id"]})
    try:
        qty = parse_qty(line["qty"], is_integer=material.is_integer)
        allocations = allocate_fifo(
            [BatchView(b.id, b.op_date, b.qty_remaining, b.amount_remaining) for b in batches], qty, op_date)
    except ValidationError as exc:
        raise OpError("validation", f"{material.name}: {exc}", extra={"material_id": material.id}) from None
    except InsufficientStockError as exc:
        raise OpError("insufficient_stock", f"не хватает «{material.name}»: на {op_date:%d.%m.%Y} "
                      f"доступно {exc.available} {material.unit}", 409,
                      {"material_id": material.id, "available": str(exc.available)}) from None
    by_id = {b.id: b for b in batches}
    for allocation in allocations:
        batch = by_id[allocation.batch_id]
        batch.qty_remaining -= allocation.qty
        batch.amount_remaining -= allocation.amount
    issue = Issue(
        doc_type=command["doc_type"], op_date=op_date, warehouse_id=warehouse_id, material_id=material.id,
        qty=qty, total_cost=total_cost(allocations), posting_id=command["posting_id"],
        source_line_id=line["line_id"], object_kind=command.get("object_kind"), reason=command.get("reason"),
        cost_bearer=command.get("cost_bearer") or "uk", no_photo_reason=command.get("no_photo_reason"),
        photo_media_ids=list(command.get("photo_media_ids") or []), material_name=material.name,
        unit=material.unit, actor_id=actor.id, actor_name=actor.name,
        **{k: command.get(k) for k in SNAPSHOT_FIELDS})
    db.add(issue)
    db.flush()
    db.add_all(IssueAllocation(issue_id=issue.id, batch_id=a.batch_id, qty=a.qty, amount=a.amount)
               for a in allocations)
    if issue.total_cost > 0:
        add_entry(db, rule, op_date=op_date, amount=issue.total_cost, source_type="issue", source_id=issue.id,
                  material_id=material.id, warehouse_id=warehouse_id, request_number=issue.request_number,
                  yard_name=issue.yard_name, building_name=issue.building_name)
    return issue


def _result(issues: list[Issue]) -> dict:
    return {"issues": [{"line_id": str(i.source_line_id), "issue_id": i.id, "material_id": i.material_id,
                        "qty": str(i.qty), "total_cost": str(i.total_cost)} for i in issues]}


def _replay(db: Session, posting_id: uuid.UUID, digest: str) -> dict | None:
    """Прежний результат по ключу. На PostgreSQL сначала берётся транзакционный
    advisory-лок ключа: параллельный повтор ждёт первый и получает его результат,
    а не «не хватает остатка» после уже списанных партий. Лок — до всех прочих,
    поэтому в порядок блокировок (период → склад → партии) он не вклинивается."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": str(posting_id)})
    saved = db.get(IssuePosting, posting_id)
    if saved is None:
        return None
    if saved.content_hash != digest:
        raise OpError("posting_conflict", "ключ проведения уже использован с другим содержимым", 409)
    return saved.result


def post_issues(db: Session, actor: Actor, command: dict) -> dict:
    """Провести снимок. Вызывающий открывает транзакцию и коммитит её."""
    digest = content_hash(command)
    replay = _replay(db, command["posting_id"], digest)
    if replay is not None:
        return {**replay, "low_stock": []}  # уведомление уже ушло с первым проведением
    _validate(command)
    op_date: date = command["op_date"]
    check_op_date(op_date)
    lock_period(db, op_date)
    warehouse = lock_warehouse(db, command.get("warehouse_id"))
    rule = posting_rule(db, "issue", _purpose(command))
    line_ids = [line["line_id"] for line in command["lines"]]
    if db.execute(select(Issue.id).where(Issue.source_line_id.in_(line_ids)).limit(1)).first():
        raise OpError("line_already_posted", "строка уже проведена другим проведением", 409)
    lines = sorted(command["lines"], key=lambda line: line["material_id"])
    batches = _lock_batches(db, warehouse.id, sorted({line["material_id"] for line in lines}))
    issues = [_issue_line(db, command, line, batches[line["material_id"]], warehouse_id=warehouse.id,
                          op_date=op_date, actor=actor, rule=rule) for line in lines]
    result = _result(issues)
    db.add(IssuePosting(posting_id=command["posting_id"], content_hash=digest, result=result))
    audit(db, actor, "issues.posted", {"posting_id": str(command["posting_id"]), "doc_type": command["doc_type"],
                                       "request_number": command.get("request_number"), "issues": len(issues)})
    # Гонку одного ключа закрывает advisory-лок в `_replay`; иная ошибка
    # целостности здесь — ошибка программы, она уходит 500 и в лог.
    db.flush()
    issued: dict[int, Decimal] = {}
    for issue in issues:
        issued[issue.material_id] = issued.get(issue.material_id, Decimal(0)) + issue.qty
    # Не в сохранённом результате: повтор проведения уведомление не дублирует.
    return {**result, "low_stock": low_stock(db, issued)}


def get_posting(db: Session, posting_id: uuid.UUID) -> dict | None:
    """Было ли проведение по ключу (для доведения `prepared` ядром, design 2.1)."""
    saved = db.get(IssuePosting, posting_id)
    return None if saved is None else saved.result


def reverse_issue(db: Session, actor: Actor, issue_id: int, reason: str) -> Issue:
    """Сторно: количество и сумма возвращаются в исходные партии, проводка наоборот.

    Дата — исходной операции, если её месяц открыт, иначе сегодня (раздел 4).
    Сторно не имеет аллокаций: `qty_remaining = qty − SUM(аллокаций несторнированных расходов)`.
    """
    issue = db.get(Issue, issue_id)
    if issue is None or issue.reversal_of_issue_id is not None:
        raise OpError("not_found", "списание не найдено", 404)
    if not (reason or "").strip():
        raise OpError("reason_required", "укажите причину сторно")
    op_date = issue.op_date if is_period_open(db, issue.op_date) else today()
    lock_period(db, op_date)
    lock_warehouse(db, issue.warehouse_id)
    allocations = list(db.execute(select(IssueAllocation).where(IssueAllocation.issue_id == issue_id)).scalars())
    batch_ids = sorted(a.batch_id for a in allocations)
    batches = {b.id: b for b in db.execute(select(Batch).where(Batch.id.in_(batch_ids))
                                           .order_by(Batch.material_id, Batch.op_date, Batch.id)
                                           .with_for_update()).scalars()}
    reversal = Issue(**{c: getattr(issue, c) for c in (
        "doc_type", "warehouse_id", "material_id", "qty", "total_cost", "request_number", "yard_name",
        "building_name", "apartment", "executor_id", "executor_name", "object_kind", "cost_bearer",
        "material_name", "unit")}, op_date=op_date, reason=reason, reversal_of_issue_id=issue.id,
        photo_media_ids=[], actor_id=actor.id, actor_name=actor.name)
    db.add(reversal)
    try:
        db.flush()
    except IntegrityError:
        raise OpError("already_reversed", "списание уже сторнировано", 409) from None
    for allocation in allocations:
        batches[allocation.batch_id].qty_remaining += allocation.qty
        batches[allocation.batch_id].amount_remaining += allocation.amount
    original = db.execute(select(LedgerEntry).where(
        LedgerEntry.source_type == "issue", LedgerEntry.source_id == issue.id,
        LedgerEntry.reversal_of.is_(None)).with_for_update()).scalar_one_or_none()  # против пересборки
    if original is not None:
        add_entry(db, None, op_date=op_date, amount=original.amount, source_type="issue_reversal",
                  source_id=reversal.id, reversal_of=original, material_id=issue.material_id,
                  warehouse_id=issue.warehouse_id, request_number=issue.request_number,
                  yard_name=issue.yard_name, building_name=issue.building_name)
    audit(db, actor, "issue.reversed", {"issue_id": issue.id, "reversal_id": reversal.id, "reason": reason})
    return reversal


def issues_for_request(db: Session, request_number: str) -> list[Issue]:
    return list(db.execute(select(Issue).where(Issue.request_number == request_number)
                           .order_by(Issue.id)).scalars())
