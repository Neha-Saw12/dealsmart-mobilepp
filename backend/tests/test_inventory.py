import threading

import pytest
from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.main import app


@pytest.fixture
def sku_id(client, world):
    h = world.h(world.super)
    cat = client.post("/api/v1/categories", headers=h, json={"name": "Food", "slug": "food"}).json()
    p = client.post("/api/v1/products", headers=h, json={
        "category_id": cat["id"], "name": "Atta", "skus": [{"code": "ATTA-10", "price": "400"}]}).json()
    return client.get(f"/api/v1/skus?product_id={p['id']}", headers=h).json()[0]["id"]


def receive(client, world, user, sku_id, qty, key, loc=None):
    return client.post("/api/v1/inventory/receipts", headers=world.h(user, key),
                       json={"location_id": loc or world.hyd_wh.id, "sku_id": sku_id, "quantity": qty})


def balance(client, world, sku_id):
    rows = client.get(f"/api/v1/inventory/balances?location_id={world.hyd_wh.id}&sku_id={sku_id}",
                      headers=world.h(world.super)).json()
    return rows[0] if rows else None


def test_receipt_updates_balance_and_ledger(client, world, sku_id):
    r = receive(client, world, world.hyd_wm, sku_id, 100, "rcpt-0001")
    assert r.status_code == 201 and r.json()["on_hand_after"] == 100
    assert balance(client, world, sku_id)["available"] == 100
    moves = client.get("/api/v1/inventory/movements", headers=world.h(world.hyd_wm)).json()
    assert len(moves) == 1 and moves[0]["type"] == "receipt"


def test_idempotent_replay_and_key_reuse_conflict(client, world, sku_id):
    first = receive(client, world, world.hyd_wm, sku_id, 50, "rcpt-dup-1")
    again = receive(client, world, world.hyd_wm, sku_id, 50, "rcpt-dup-1")
    assert again.status_code == 201 and again.json()["id"] == first.json()["id"]
    assert balance(client, world, sku_id)["on_hand"] == 50
    assert receive(client, world, world.hyd_wm, sku_id, 60, "rcpt-dup-1").status_code == 409


def test_missing_idempotency_key_rejected(client, world, sku_id):
    r = client.post("/api/v1/inventory/receipts", headers=world.h(world.hyd_wm),
                    json={"location_id": world.hyd_wh.id, "sku_id": sku_id, "quantity": 1})
    assert r.status_code == 422


def test_cannot_touch_out_of_scope_location(client, world, sku_id):
    assert receive(client, world, world.blr_wm, sku_id, 5, "rcpt-scope-1").status_code == 404
    assert client.get(f"/api/v1/inventory/balances?location_id={world.hyd_wh.id}",
                      headers=world.h(world.blr_wm)).status_code == 404


def test_reserve_release_and_no_overcommit(client, world, sku_id):
    receive(client, world, world.hyd_wm, sku_id, 10, "rcpt-rr-01")
    post = lambda path, qty, key: client.post(  # noqa: E731
        f"/api/v1/inventory/{path}", headers=world.h(world.hyd_wm, key),
        json={"location_id": world.hyd_wh.id, "sku_id": sku_id, "quantity": qty})
    assert post("reservations", 8, "resv-0001").status_code == 201
    assert post("reservations", 3, "resv-0002").status_code == 409
    assert post("releases", 9, "rels-0001").status_code == 409
    assert post("releases", 5, "rels-0002").status_code == 201
    b = balance(client, world, sku_id)
    assert (b["on_hand"], b["reserved"], b["available"]) == (10, 3, 7)


def test_adjustment_requires_second_person_approval(client, world, sku_id):
    receive(client, world, world.hyd_wm, sku_id, 10, "rcpt-adj-1")
    adj = client.post("/api/v1/inventory/adjustments", headers=world.h(world.hyd_wm), json={
        "location_id": world.hyd_wh.id, "sku_id": sku_id, "quantity_delta": -4, "reason": "damaged"}).json()
    assert balance(client, world, sku_id)["on_hand"] == 10  # pending does not move stock
    url = f"/api/v1/inventory/adjustments/{adj['id']}/approve"
    assert client.post(url, headers=world.h(world.hyd_wm)).status_code == 403  # lacks approve perm
    assert client.post(url, headers=world.h(world.blr_wm)).status_code == 403
    r = client.post(url, headers=world.h(world.hyd_admin))
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert balance(client, world, sku_id)["on_hand"] == 6
    assert client.post(url, headers=world.h(world.hyd_admin)).status_code == 409  # no double approval


def test_self_approval_blocked(client, world, sku_id):
    adj = client.post("/api/v1/inventory/adjustments", headers=world.h(world.super), json={
        "location_id": world.hyd_wh.id, "sku_id": sku_id, "quantity_delta": 5, "reason": "count fix"}).json()
    r = client.post(f"/api/v1/inventory/adjustments/{adj['id']}/approve", headers=world.h(world.super))
    assert r.status_code == 403


def test_adjustment_cannot_drive_stock_negative(client, world, sku_id):
    adj = client.post("/api/v1/inventory/adjustments", headers=world.h(world.hyd_wm), json={
        "location_id": world.hyd_wh.id, "sku_id": sku_id, "quantity_delta": -1, "reason": "lost"}).json()
    r = client.post(f"/api/v1/inventory/adjustments/{adj['id']}/approve", headers=world.h(world.hyd_admin))
    assert r.status_code == 409
    assert client.get("/api/v1/inventory/adjustments?status=pending",
                      headers=world.h(world.super)).json()[0]["id"] == adj["id"]


def test_concurrent_reservations_never_oversell(client, world, sku_id):
    receive(client, world, world.hyd_wm, sku_id, 10, "rcpt-conc-1")
    token = create_access_token(world.hyd_wm.id, world.org.id)
    results: list[int] = []

    def reserve(i: int):
        with TestClient(app) as c:
            r = c.post("/api/v1/inventory/reservations",
                       headers={"Authorization": f"Bearer {token}", "Idempotency-Key": f"conc-resv-{i:03d}"},
                       json={"location_id": world.hyd_wh.id, "sku_id": sku_id, "quantity": 1})
            results.append(r.status_code)

    threads = [threading.Thread(target=reserve, args=(i,)) for i in range(25)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(201) == 10 and results.count(409) == 15
    b = balance(client, world, sku_id)
    assert (b["reserved"], b["version"]) == (10, 11)


def test_concurrent_same_idempotency_key_applies_once(client, world, sku_id):
    token = create_access_token(world.hyd_wm.id, world.org.id)
    ids: list[int] = []

    def go():
        with TestClient(app) as c:
            r = c.post("/api/v1/inventory/receipts",
                       headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "same-key-123"},
                       json={"location_id": world.hyd_wh.id, "sku_id": sku_id, "quantity": 7})
            assert r.status_code == 201, r.text
            ids.append(r.json()["id"])

    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(ids)) == 1
    assert balance(client, world, sku_id)["on_hand"] == 7


def test_ledger_is_append_only_in_database(client, world, sku_id, db):
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    receive(client, world, world.hyd_wm, sku_id, 3, "rcpt-ao-01")
    for stmt in ("UPDATE inventory_movements SET on_hand_delta = 999", "DELETE FROM audit_events"):
        with pytest.raises(DBAPIError, match="append-only"):
            db.execute(text(stmt))
        db.rollback()
