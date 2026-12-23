"""A15-17, A15-20, A15-P3-04: начальное и конечное показание, корректировка, импорт, закрытие."""
import pytest

from tests.conftest import fill_missing, make_meter, make_object, make_period
from tests.test_imports import _preview


def _put(client, meter, month, value, **extra):
    return client.put(f"/v1/meters/{meter['id']}/readings/{month}", json={"value": value, **extra})


def _row(client, meter, month):
    rows = client.get(f"/v1/periods/{month}/worksheet").json()["data"]["rows"]
    return next((r for r in rows if r["meter_id"] == meter["id"]), None)


def _replace(client, old, obj, number, removed_at, **extra):
    return client.post(f"/v1/meters/{old['id']}/replace", json={
        "removed_at": removed_at, "reason": "поверка",
        "new_meter": {
            "meter_number": number, "name": "Новый", "resource_type": "electricity", "unit": "kWh",
            "description": "x", "install_location": "x", "primary_object_id": obj["id"],
            "initial_reading": "7",
        },
        **extra,
    })


def _submit(admin, reviewer, month):
    fill_missing(admin, month)
    assert reviewer.post(f"/v1/periods/{month}/move-to-review").status_code in (200, 403)
    admin.post(f"/v1/periods/{month}/move-to-review")
    resp = reviewer.post(f"/v1/periods/{month}/submit")
    assert resp.status_code == 200, resp.text


def test_initial_reading_is_base_of_first_consumption(admin):
    obj = make_object(admin, "A15-начальное")
    make_period(admin, "2041-01")
    make_period(admin, "2041-02")
    meter = make_meter(admin, "A15-INIT", obj["id"], initial_reading="5000")
    plain = make_meter(admin, "A15-PLAIN", obj["id"])
    assert _row(admin, meter, "2041-01")["previous_value"] == "5000.0000"
    assert _put(admin, meter, "2041-01", "5010").json()["data"]["consumption"] == "10.0000"
    assert _put(admin, meter, "2041-02", "5030").json()["data"]["consumption"] == "20.0000"
    assert _put(admin, plain, "2041-01", "5010").json()["data"]["consumption"] == "5010.0000"

    # исправление начального пересчитывает первый расход, второй не меняется
    resp = admin.patch(f"/v1/meters/{meter['id']}", json={"initial_reading": "4990"})
    assert resp.json()["data"]["initial_reading"] == "4990.0000"
    assert _row(admin, meter, "2041-01")["reading"]["consumption"] == "20.0000"
    assert _row(admin, meter, "2041-02")["reading"]["consumption"] == "20.0000"


def test_initial_reading_locked_after_submit(admin, reviewer):
    obj = make_object(admin, "A15-сдан")
    make_period(admin, "2041-03")
    meter = make_meter(admin, "A15-LOCK", obj["id"], initial_reading="100")
    _put(admin, meter, "2041-03", "150")
    _submit(admin, reviewer, "2041-03")
    assert admin.patch(f"/v1/meters/{meter['id']}", json={"initial_reading": "90"}).status_code == 409
    assert admin.patch(f"/v1/meters/{meter['id']}", json={"initial_reading": "100.0", "name": "Имя"}).status_code == 200


def test_replace_keeps_final_reading_in_worksheet(admin):
    obj = make_object(admin, "A15-замена")
    make_period(admin, "2025-04")
    make_period(admin, "2025-05")
    old = make_meter(admin, "A15-OLD", obj["id"])
    _put(admin, old, "2025-04", "100")
    resp = _replace(admin, old, obj, "A15-NEW", "2025-05-10", final_reading="130")
    assert resp.status_code == 200, resp.text
    row = _row(admin, old, "2025-05")
    assert row["meter_status"] == "decommissioned"
    assert (row["reading"]["value"], row["reading"]["consumption"]) == ("130.0000", "30.0000")
    assert row["reading"]["read_at"] == "2025-05-10"
    new = resp.json()["data"]["new"]
    assert _put(admin, new, "2025-05", "10").json()["data"]["consumption"] == "3.0000"
    # в месяце без показания снятого прибора его строки нет
    make_period(admin, "2025-06")
    assert _row(admin, old, "2025-06") is None


@pytest.mark.parametrize("removed_at, final, status", [
    ("2025-08-10", "50", 400),   # меньше предыдущего
    ("2025-09-10", "150", 409),  # периода нет
])
def test_replace_rejected_leaves_old_meter_active(admin, removed_at, final, status):
    obj = make_object(admin, f"A15-отказ-{status}")
    make_period(admin, "2025-07")
    make_period(admin, "2025-08")
    old = make_meter(admin, f"A15-REJ-{status}", obj["id"])
    _put(admin, old, "2025-07", "100")
    resp = _replace(admin, old, obj, f"A15-REJN-{status}", removed_at, final_reading=final)
    assert resp.status_code == status, resp.text
    assert admin.get(f"/v1/meters/{old['id']}").json()["data"]["status"] == "active"
    assert _row(admin, old, "2025-08")["reading"] is None


def test_correction_below_base_is_error_and_blocks_close(admin, reviewer):
    obj = make_object(admin, "A15-корректировка")
    make_period(admin, "2041-05")
    make_period(admin, "2041-06")
    meter = make_meter(admin, "A15-CORR", obj["id"])
    _put(admin, meter, "2041-05", "100")
    reading = _put(admin, meter, "2041-06", "150").json()["data"]
    _submit(admin, reviewer, "2041-06")
    url = f"/v1/readings/{reading['id']}/corrections"
    bad = reviewer.post(url, json={"new_value": "40", "reason": "ошибка"}).json()["data"]
    assert (bad["status"], bad["consumption"]) == ("error", None)
    resp = reviewer.post("/v1/periods/2041-06/close")
    assert resp.status_code == 409, resp.text
    reviewer.post(url, json={"new_value": "140", "reason": "верно"})
    assert reviewer.post("/v1/periods/2041-06/close").status_code == 200


def test_import_odd_csv_never_500(admin):
    obj = make_object(admin, "A15-импорт")
    make_period(admin, "2041-07")
    make_meter(admin, "A15-IMP", obj["id"])
    head = "meter_number;period;reading_value;read_at;note\n"
    ok = _preview(admin, "2041-07", "r.csv", (head + "A15-IMP;2041-07;10;;заметка;лишняя\n").encode("cp1251"))
    assert ok.status_code == 200, ok.text
    assert "заметка" in ok.text
    inf = _preview(admin, "2041-07", "r.csv", (head + "A15-IMP;2041-07;Infinity;;\n").encode())
    assert inf.status_code == 200 and "Не удалось разобрать показание" in inf.text
    assert _preview(admin, "2041-07", "r.csv", b"meter_number\x98;period\xff\n").status_code == 400
