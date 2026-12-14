import pytest
from fastapi.testclient import TestClient

from accounting_service.app import create_app
from accounting_service.models import Base

TOKEN = "test-token-123456789012345678901234"
HEADERS = {"X-Service-Token": TOKEN, "X-Actor-Id": "7", "X-Actor-Name": "%D0%98%D0%B2%D0%B0%D0%BD"}


@pytest.fixture
def client(tmp_path):
    app = create_app(f"sqlite:///{tmp_path / 'accounting.db'}", TOKEN, initialize=True)
    with TestClient(app) as c:
        yield c


def test_health_is_open_and_status_needs_token(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/v1/status").status_code == 401
    assert client.get("/v1/status", headers={**HEADERS, "X-Service-Token": "wrong"}).status_code == 401
    assert client.get("/v1/status", headers={"X-Service-Token": TOKEN}).status_code == 400
    response = client.get("/v1/status", headers=HEADERS)
    assert response.json() == {"status": "ok", "actor_id": "7"}
    assert response.headers["Cache-Control"] == "no-store"


def test_short_token_refused(tmp_path):
    with pytest.raises(RuntimeError, match="ACCOUNTING_SERVICE_TOKEN"):
        create_app(f"sqlite:///{tmp_path / 'a.db'}", "short")


def test_unmigrated_database_does_not_start(tmp_path):
    app = create_app(f"sqlite:///{tmp_path / 'empty.db'}", TOKEN)
    with pytest.raises(RuntimeError, match="migrations"):
        with TestClient(app):
            pass


def test_schema_has_all_design_tables():
    assert set(Base.metadata.tables) == {
        "warehouses", "material_categories", "materials", "suppliers", "receipt_docs", "batches",
        "issues", "issue_allocations", "purchases", "purchase_lines", "issue_postings",
        "inventories", "inventory_lines", "posting_rules", "ledger_entries", "periods",
        "export_batches", "audit_log", "units",
    }
