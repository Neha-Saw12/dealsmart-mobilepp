"""Store POS: branch settings and registers, cashier sessions and register ownership, server-authoritative pricing and
tax, discount authorization, split tender (UPI / card stay unverified), stock deduction and duplicate-billing prevention
under concurrency, receipts and reprints, receipt-based returns (eligibility, approval, restock once, refund caps),
drawer reconciliation, tender matching, reports, tenant / branch isolation, the append-only audit trail, and controlled
offline billing (enrollment, allocations, idempotent sync, conflicts, gaps). Real PostgreSQL."""
import threading
import uuid
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update

from app.core.permissions import Role
from app.main import app
from app.models import InventoryBalance, Location, LocationType, ReturnPolicy, Sku

from .test_commerce import API, H, customer, place, reset_auth_limiter, shop  # noqa: F401
from .test_transfers import env  # noqa: F401

B1, B2 = "8901000000011", "8901000000028"


@pytest.fixture
def pos(shop, client, db):  # noqa: F811
    """HYD-BR1 bills in store: prices exclusive of 5% tax, cashier discount limit 5%, variance tolerance 1.00.
    A1 = 100.00 (10 in stock), A2 = 49.50 (3 in stock). Two registers, two cashiers; a BLR branch cashier for isolation."""
    w = shop
    db.execute(update(Sku).where(Sku.id == w.s1).values(price=Decimal("100.00"), barcode=B1))
    db.execute(update(Sku).where(Sku.id == w.s2).values(price=Decimal("49.50"), barcode=B2))
    w.cashier = w.user(Role.CASHIER, locations=[w.hyd_branch])
    w.cashier2 = w.user(Role.CASHIER, locations=[w.hyd_branch])
    w.blr_branch = Location(org_id=w.org.id, region_id=w.blr.id, type=LocationType.BRANCH, code="BLR-BR1", name="BLR Branch", city="Bengaluru")
    db.add(w.blr_branch)
    db.flush()
    w.blr_cashier = w.user(Role.CASHIER, locations=[w.blr_branch])
    db.commit()
    r = client.put(f"{API}/pos/settings/{w.hyd_branch.id}", headers=w.h(w.hyd_admin), json={
        "enabled": True, "prices_include_tax": False, "max_cashier_discount_pct": "5", "cash_variance_tolerance": "1.00",
        "receipt_header": "Thank you for shopping at DealsMart", "offline_enabled": True, "offline_max_sale_total": "5000"})
    assert r.status_code == 200, r.text
    w.r1 = client.post(f"{API}/pos/registers", headers=w.h(w.hyd_admin), json={"location_id": w.hyd_branch.id, "code": "HYD-T1", "name": "Till 1"}).json()["id"]
    w.r2 = client.post(f"{API}/pos/registers", headers=w.h(w.hyd_admin), json={"location_id": w.hyd_branch.id, "code": "HYD-T2", "name": "Till 2"}).json()["id"]
    return w


def policy(db, w, days=7):
    db.add(ReturnPolicy(org_id=w.org.id, category_id=None, returnable=True, window_days=days, updated_by=w.super.id))
    db.commit()


def open_s(client, w, user, reg, float_="1000.00", key=None):
    r = client.post(f"{API}/pos/sessions", headers=w.h(user, key), json={"register_id": reg, "opening_float": float_})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def sell(client, w, user, sid, lines, tenders, key=None, **kw):
    return client.post(f"{API}/pos/sales", headers=w.h(user, key or f"sale-{uuid.uuid4()}"),
                       json={"session_id": sid, "lines": lines, "tenders": tenders, **kw})


def cash(amount, tendered=None):
    return {"method": "cash", "amount": amount, **({"tendered": tendered} if tendered else {})}


def on_hand(db, w, sku, loc=None):
    db.expire_all()
    b = db.scalar(select(InventoryBalance).where(InventoryBalance.location_id == (loc or w.hyd_branch.id), InventoryBalance.sku_id == sku))
    return (b.on_hand, b.reserved) if b else (0, 0)


def moves(db, type_, ref_id=None):
    q = f"SELECT count(*) FROM inventory_movements WHERE type = '{type_}'"
    return db.scalar(text(q + (f" AND reference_id = '{ref_id}'" if ref_id else "")))


def approval(client, w, sid, kind, user=None, **limits):
    r = client.post(f"{API}/pos/approvals", headers=w.h(user or w.br_admin), json={"session_id": sid, "kind": kind, "reason": "Manager OK", **limits})
    assert r.status_code == 201, r.text
    return r.json()["code"]


# --- configuration, sessions, ownership -------------------------------------------------------------------------------

def test_settings_registers_and_session_ownership(client, pos):
    w = pos
    body = {"enabled": True, "prices_include_tax": True}
    assert client.put(f"{API}/pos/settings/{w.hyd_branch.id}", headers=w.h(w.cashier), json=body).status_code == 403
    assert client.put(f"{API}/pos/settings/{w.hyd_branch.id}", headers=w.h(w.br_admin), json=body).status_code == 403   # no pos:manage
    assert client.put(f"{API}/pos/settings/{w.hyd_wh.id}", headers=w.h(w.super), json=body).status_code == 422        # godown
    assert client.post(f"{API}/pos/registers", headers=w.h(w.hyd_admin), json={"location_id": w.hyd_branch.id, "code": "hyd-t1",
                                                                               "name": "Dup"}).status_code == 409
    # BLR is not enabled: no session there
    blr_reg = client.post(f"{API}/pos/registers", headers=w.h(w.super), json={"location_id": w.blr_branch.id, "code": "BLR-T1", "name": "Till"}).json()["id"]
    assert client.post(f"{API}/pos/sessions", headers=w.h(w.blr_cashier), json={"register_id": blr_reg, "opening_float": "0"}).status_code == 422
    # scope: the BLR cashier does not see HYD registers and cannot open one
    assert [r["code"] for r in client.get(f"{API}/pos/registers", headers=w.h(w.blr_cashier)).json()] == ["BLR-T1"]
    assert client.post(f"{API}/pos/sessions", headers=w.h(w.blr_cashier), json={"register_id": w.r1, "opening_float": "0"}).status_code == 404
    s1 = open_s(client, w, w.cashier, w.r1, key="open-key-0001")
    assert open_s(client, w, w.cashier, w.r1, key="open-key-0001") == s1                                         # retried tap
    r = client.post(f"{API}/pos/sessions", headers=w.h(w.cashier2), json={"register_id": w.r1, "opening_float": "0"})
    assert r.status_code == 409 and "in use" in r.json()["detail"]
    assert client.post(f"{API}/pos/sessions", headers=w.h(w.cashier), json={"register_id": w.r2, "opening_float": "0"}).status_code == 409
    # register ownership: another cashier (or a supervisor) cannot bill on this session
    for other in (w.cashier2, w.br_admin):
        assert sell(client, w, other, s1, [{"sku_id": w.s1, "quantity": 1}], [cash("105.00")]).status_code == 403
    # blind count: the cashier does not see expected cash while the session is open; the supervisor does
    assert client.get(f"{API}/pos/sessions/current", headers=w.h(w.cashier)).json()["totals"] is None
    assert client.get(f"{API}/pos/sessions/{s1}", headers=w.h(w.br_admin)).json()["totals"]["expected_cash"] == "1000.00"
    assert client.get(f"{API}/pos/sessions/{s1}", headers=w.h(w.cashier2)).status_code == 404                     # not their shift
    assert client.patch(f"{API}/pos/registers/{w.r1}", headers=w.h(w.hyd_admin), json={"is_active": False}).status_code == 409
    # staff without pos permissions / customers
    assert client.get(f"{API}/pos/registers", headers=w.h(w.hyd_wm)).status_code == 403
    c = customer(client, "walkin@example.com")
    assert client.get(f"{API}/pos/registers", headers=H(c)).status_code == 401


# --- billing ----------------------------------------------------------------------------------------------------------

def test_sale_prices_on_the_server_records_tenders_and_deducts_stock_once(client, pos, db):
    w = pos
    sid = open_s(client, w, w.cashier, w.r1)
    hit = client.get(f"{API}/pos/lookup", headers=w.h(w.cashier), params={"session_id": sid, "q": B1}).json()
    assert len(hit) == 1 and hit[0]["exact"] and hit[0]["sku_id"] == w.s1 and hit[0]["unit_price"] == "100.00" and hit[0]["available"] == 10
    lines = [{"sku_id": w.s1, "quantity": 2}, {"sku_id": w.s2, "quantity": 1}]
    q = client.post(f"{API}/pos/quote", headers=w.h(w.cashier), json={"session_id": sid, "lines": lines}).json()
    # exclusive of 5% tax: 200 + 10.00 tax; 49.50 + 2.475 -> 2.48 (half up, per line)
    assert (q["subtotal"], q["tax_total"], q["grand_total"], q["approval_required"]) == ("249.50", "12.48", "261.98", False)
    # validation: totals must match exactly, UPI needs its reference, stale prices are refused
    assert sell(client, w, w.cashier, sid, lines, [cash("200.00")]).status_code == 422
    assert sell(client, w, w.cashier, sid, lines, [cash("200.00"), {"method": "upi", "amount": "61.98"}]).status_code == 422
    assert sell(client, w, w.cashier, sid, lines, [cash("261.98")], expected_grand_total="250.00").status_code == 409
    assert sell(client, w, w.cashier, sid, lines, [cash("261.98", tendered="100.00")]).status_code == 422
    before = on_hand(db, w, w.s1)
    body = {"session_id": sid, "lines": lines, "expected_grand_total": "261.98",
            "tenders": [cash("200.00", tendered="500.00"), {"method": "upi", "amount": "61.98", "reference": "UPI-REF-42"}]}
    r = client.post(f"{API}/pos/sales", headers=w.h(w.cashier, "sale-key-0001"), json=body)
    assert r.status_code == 201, r.text
    sale = r.json()
    assert sale["number"].startswith("HYD-BR1/") and sale["number"].endswith("/000001") and sale["grand_total"] == "261.98"
    assert sale["change_given"] == "300.00" and sale["source"] == "online" and not sale["replayed"]
    pays = {p["method"]: p for p in sale["payments"]}
    assert pays["cash"]["status"] == "received" and pays["upi"]["status"] == "unverified"        # never a claimed settlement
    assert on_hand(db, w, w.s1) == (before[0] - 2, before[1]) and moves(db, "POS_SALE", sale["id"]) == 2
    # a retried request (lost response) bills nothing twice; the same key with a different basket is refused
    again = client.post(f"{API}/pos/sales", headers=w.h(w.cashier, "sale-key-0001"), json=body)
    assert again.status_code == 201 and again.json()["id"] == sale["id"] and again.json()["replayed"]
    assert moves(db, "POS_SALE", sale["id"]) == 2 and on_hand(db, w, w.s1)[0] == before[0] - 2
    assert client.post(f"{API}/pos/sales", headers=w.h(w.cashier, "sale-key-0001"),
                       json={**body, "lines": [{"sku_id": w.s1, "quantity": 1}]}).status_code == 409
    # client-supplied prices are not part of the contract (ignored); the next receipt number follows without a gap
    r2 = sell(client, w, w.cashier, sid, [{"sku_id": w.s2, "quantity": 1, "unit_price": "0.01"}], [cash("51.98")])
    assert r2.status_code == 201 and r2.json()["grand_total"] == "51.98" and r2.json()["number"].endswith("/000002")
    # receipt and reprint (counted, audited, marked duplicate)
    rc = client.get(f"{API}/pos/sales/{sale['id']}/receipt", headers=w.h(w.cashier)).json()
    assert rc["copy_number"] == 0 and rc["header"] == "Thank you for shopping at DealsMart" and rc["register_code"] == "HYD-T1"
    assert {t["method"]: t["verified"] for t in rc["tenders"]} == {"cash": True, "upi": False}
    assert rc["tax_breakdown"] == [{"rate_pct": "5.00", "taxable": "249.50", "tax": "12.48"}]
    assert client.post(f"{API}/pos/sales/{sale['id']}/reprint", headers=w.h(w.cashier)).json()["copy_number"] == 1
    ev = [e["event"] for e in client.get(f"{API}/pos/events", headers=w.h(w.br_admin), params={"sale_id": sale["id"]}).json()]
    assert ev == ["receipt_reprinted", "sale"]
    # registered customer selection: exact phone / e-mail only, masked
    c = customer(client, "regular@example.com")
    assert client.get(f"{API}/pos/customers", headers=w.h(w.cashier), params={"q": "regular"}).json() == []
    [found] = client.get(f"{API}/pos/customers", headers=w.h(w.cashier), params={"q": "Regular@example.com"}).json()
    assert found["id"] == c["id"] and "regular@" not in found["email_masked"]
    r3 = sell(client, w, w.cashier, sid, [{"sku_id": w.s1, "quantity": 1}], [{"method": "card", "amount": "105.00", "reference": "AUTH-7781"}],
              customer_id=c["id"])
    assert r3.status_code == 201 and r3.json()["customer_name"] == "Regular"
    # transaction history: the cashier sees their own sales, newest first
    hist = client.get(f"{API}/pos/sales", headers=w.h(w.cashier)).json()
    assert [s["id"] for s in hist] == [r3.json()["id"], r2.json()["id"], sale["id"]]
    assert client.get(f"{API}/pos/sales", headers=w.h(w.cashier2)).json() == []


def test_prices_include_tax_branch(client, pos):
    w = pos
    client.put(f"{API}/pos/settings/{w.hyd_branch.id}", headers=w.h(w.hyd_admin), json={"enabled": True, "prices_include_tax": True})
    sid = open_s(client, w, w.cashier, w.r1)
    q = client.post(f"{API}/pos/quote", headers=w.h(w.cashier), json={"session_id": sid, "lines": [{"sku_id": w.s2, "quantity": 1}]}).json()
    # 49.50 includes 5%: tax = 49.50 - 49.50 / 1.05 = 2.357 -> 2.36
    assert (q["grand_total"], q["tax_total"]) == ("49.50", "2.36")


def test_discounts_and_price_overrides_need_authorization(client, pos):
    w = pos
    sid = open_s(client, w, w.cashier, w.r1)
    small = [{"sku_id": w.s1, "quantity": 1, "discount_pct": "5", "discount_reason": "Loyal customer"}]
    r = sell(client, w, w.cashier, sid, small, [cash("99.75")])           # 95.00 + 4.75 tax: within the cashier limit
    assert r.status_code == 201 and r.json()["discount_total"] == "5.00" and r.json()["discount_approved_by"] == w.cashier.id
    big = [{"sku_id": w.s1, "quantity": 1, "discount_pct": "10", "discount_reason": "Damaged box"}]
    assert sell(client, w, w.cashier, sid, [{"sku_id": w.s1, "quantity": 1, "discount_pct": "10"}], [cash("94.50")]).status_code == 422  # reason
    r = sell(client, w, w.cashier, sid, big, [cash("94.50")])
    assert r.status_code == 403 and r.json()["detail"]["approval_required"] == "discount"
    assert client.post(f"{API}/pos/approvals", headers=w.h(w.cashier), json={"session_id": sid, "kind": "discount", "max_discount_pct": "10",
                                                                             "reason": "self"}).status_code == 403
    low = approval(client, w, sid, "discount", max_discount_pct="8")
    assert sell(client, w, w.cashier, sid, big, [cash("94.50")], approval_code=low).status_code == 403     # covers 8% only
    code = approval(client, w, sid, "discount", max_discount_pct="10")
    assert sell(client, w, w.cashier, sid, big, [cash("94.50")], approval_code="WRONG123").status_code == 403
    ok = sell(client, w, w.cashier, sid, big, [cash("94.50")], approval_code=code)
    assert ok.status_code == 201 and ok.json()["discount_approved_by"] == w.br_admin.id
    assert sell(client, w, w.cashier, sid, big, [cash("94.50")], approval_code=code).status_code == 403    # single use
    # price overrides only lower the price, need a reason, and count as discounts against the limit
    assert sell(client, w, w.cashier, sid, [{"sku_id": w.s1, "quantity": 1, "override_unit_price": "120.00", "discount_reason": "x"}],
                [cash("126.00")]).status_code == 422
    code = approval(client, w, sid, "discount", max_discount_pct="20")
    ov = sell(client, w, w.cashier, sid, [{"sku_id": w.s1, "quantity": 1, "override_unit_price": "80.00", "discount_reason": "Shelf price"}],
              [cash("84.00")], approval_code=code)
    assert ov.status_code == 201 and ov.json()["lines"][0]["unit_price"] == "80.00" and ov.json()["lines"][0]["line_discount"] == "20.00"
    # a supervisor billing on their own session applies a large discount directly (recorded as approved by them)
    w.hyd_branch_admin_reg = client.post(f"{API}/pos/registers", headers=w.h(w.hyd_admin), json={"location_id": w.hyd_branch.id, "code": "HYD-T3",
                                                                                                  "name": "Office"}).json()["id"]
    sup = open_s(client, w, w.br_admin, w.hyd_branch_admin_reg)
    r = sell(client, w, w.br_admin, sup, [{"sku_id": w.s1, "quantity": 1, "discount_pct": "50", "discount_reason": "Clearance"}], [cash("52.50")])
    assert r.status_code == 201 and r.json()["discount_approved_by"] == w.br_admin.id


def test_concurrent_billing_never_oversells_and_respects_online_reservations(client, pos, db):
    w = pos
    s1, s2 = open_s(client, w, w.cashier, w.r1), open_s(client, w, w.cashier2, w.r2)
    # an online customer reserves 1 of the 3 A2 units: the till can only sell the other 2
    from .test_commerce import fill_cart
    c = customer(client, "online@example.com")
    fill_cart(client, w, c, [(w.s2, 1)])
    assert place(client, c).status_code == 201
    assert sell(client, w, w.cashier, s1, [{"sku_id": w.s2, "quantity": 3}], [cash("155.93")]).status_code == 409
    codes, barrier = [], threading.Barrier(2)

    def go(user, sid):
        barrier.wait()
        with TestClient(app) as tc:
            codes.append(sell(tc, w, user, sid, [{"sku_id": w.s2, "quantity": 2}], [cash("103.95")]).status_code)
    ts = [threading.Thread(target=go, args=a) for a in ((w.cashier, s1), (w.cashier2, s2))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes) == [201, 409]
    assert on_hand(db, w, w.s2) == (1, 1) and moves(db, "POS_SALE") == 1                  # 3 - 2 sold; the online unit is intact
    # the same Idempotency-Key sent three times at once bills once
    codes, ids, barrier = [], [], threading.Barrier(3)

    def same():
        barrier.wait()
        with TestClient(app) as tc:
            r = sell(tc, w, w.cashier, s1, [{"sku_id": w.s1, "quantity": 1}], [cash("105.00")], key="race-sale-0001")
            codes.append(r.status_code)
            ids.append(r.json().get("id"))
    ts = [threading.Thread(target=same) for _ in range(3)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert codes == [201, 201, 201] and len(set(ids)) == 1 and on_hand(db, w, w.s1)[0] == 9


# --- returns ----------------------------------------------------------------------------------------------------------

def test_receipt_based_return_restocks_sellable_once_and_caps_refunds_by_tender(client, pos, db):
    w = pos
    sid = open_s(client, w, w.cashier, w.r1)
    sale = sell(client, w, w.cashier, sid, [{"sku_id": w.s1, "quantity": 3}], [cash("215.00"), {"method": "upi", "amount": "100.00",
                                                                                              "reference": "UPI-9001"}]).json()
    num, line = sale["number"], sale["lines"][0]["id"]
    look = client.get(f"{API}/pos/sales/by-number", headers=w.h(w.cashier), params={"number": num}).json()
    assert not look["lines"][0]["eligible"] and "no return policy" in look["lines"][0]["reason"]        # no policy configured
    policy(db, w)
    look = client.get(f"{API}/pos/sales/by-number", headers=w.h(w.cashier), params={"number": num}).json()
    assert look["lines"][0]["returnable_quantity"] == 3 and look["refundable_by_method"] == {"cash": "215.00", "upi": "100.00", "card": "0.00"}
    before = on_hand(db, w, w.s1)

    def ret(user, lines, refunds, key, code=None, sess=sid):
        return client.post(f"{API}/pos/returns", headers=w.h(user, key), json={"session_id": sess, "sale_id": sale["id"], "reason": "defective",
                                                                              "lines": lines, "refunds": refunds, "approval_code": code})
    one_sellable = [{"sale_line_id": line, "quantity": 1, "condition": "sellable"}]
    r = ret(w.cashier, one_sellable, [{"method": "cash", "amount": "105.00"}], "ret-key-0001")
    assert r.status_code == 403 and r.json()["detail"]["approval_required"] == "return"
    small = approval(client, w, sid, "return", max_amount="50")
    assert ret(w.cashier, one_sellable, [{"method": "cash", "amount": "105.00"}], "ret-key-0001", small).status_code == 403
    code = approval(client, w, sid, "return", max_amount="105")
    assert ret(w.cashier, one_sellable, [{"method": "cash", "amount": "100.00"}], "ret-key-0001", code).status_code == 422  # must equal the refund due
    assert ret(w.cashier, one_sellable, [{"method": "card", "amount": "105.00", "reference": "REV-1"}], "ret-key-0001", code).status_code == 409
    r = ret(w.cashier, one_sellable, [{"method": "cash", "amount": "105.00"}], "ret-key-0001", code)
    assert r.status_code == 201, r.text
    first = r.json()
    assert first["number"].startswith("HYD-BR1-R/") and first["approved_by"] == w.br_admin.id and first["lines"][0]["restocked_quantity"] == 1
    assert on_hand(db, w, w.s1)[0] == before[0] + 1 and moves(db, "RETURN_RESTOCK", first["id"]) == 1
    replay = ret(w.cashier, one_sellable, [{"method": "cash", "amount": "105.00"}], "ret-key-0001", code)
    assert replay.status_code == 201 and replay.json()["replayed"] and moves(db, "RETURN_RESTOCK", first["id"]) == 1
    # supervisor return of a damaged unit to UPI (reference required; recorded unverified, never restocked)
    sup_reg = client.post(f"{API}/pos/registers", headers=w.h(w.hyd_admin), json={"location_id": w.hyd_branch.id, "code": "HYD-T9", "name": "Desk"}).json()["id"]
    sup = open_s(client, w, w.br_admin, sup_reg)
    dmg = [{"sale_line_id": line, "quantity": 1, "condition": "damaged"}]
    assert ret(w.br_admin, dmg, [{"method": "upi", "amount": "105.00"}], "ret-key-0002", sess=sup).status_code == 409   # UPI paid only 100
    assert ret(w.br_admin, dmg, [{"method": "upi", "amount": "100.00"}, {"method": "cash", "amount": "5.00"}], "ret-key-0002",
               sess=sup).status_code == 422                                                                           # reference
    r = ret(w.br_admin, dmg, [{"method": "upi", "amount": "100.00", "reference": "UPI-RFND-1"}, {"method": "cash", "amount": "5.00"}],
            "ret-key-0002", sess=sup)
    assert r.status_code == 201, r.text
    assert {p["method"]: p["status"] for p in r.json()["payments"]} == {"upi": "unverified", "cash": "received"}
    assert r.json()["lines"][0]["restocked_quantity"] == 0 and on_hand(db, w, w.s1)[0] == before[0] + 1
    assert client.get(f"{API}/pos/sales/{sale['id']}", headers=w.h(w.cashier)).json()["status"] == "partially_returned"
    # the last unit: two returns at once with different keys -> exactly one
    codes, barrier = [], threading.Barrier(2)

    def go(i):
        barrier.wait()
        with TestClient(app) as tc:
            codes.append(tc.post(f"{API}/pos/returns", headers=w.h(w.br_admin, f"race-ret-{i:04d}"), json={
                "session_id": sup, "sale_id": sale["id"], "reason": "changed_mind", "lines": [{"sale_line_id": line, "quantity": 1, "condition": "sellable"}],
                "refunds": [{"method": "cash", "amount": "105.00"}]}).status_code)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes) == [201, 409]
    assert client.get(f"{API}/pos/sales/{sale['id']}", headers=w.h(w.cashier)).json()["status"] == "returned"
    assert moves(db, "RETURN_RESTOCK") == 2 and on_hand(db, w, w.s1)[0] == before[0] + 2
    assert ret(w.br_admin, one_sellable, [{"method": "cash", "amount": "105.00"}], "ret-key-0004", sess=sup).status_code == 409   # nothing left
    # returns are taken at the branch of the sale only
    blr_reg = client.post(f"{API}/pos/registers", headers=w.h(w.super), json={"location_id": w.blr_branch.id, "code": "BLR-T1", "name": "Till"}).json()["id"]
    client.put(f"{API}/pos/settings/{w.blr_branch.id}", headers=w.h(w.super), json={"enabled": True, "prices_include_tax": False})
    blr = open_s(client, w, w.blr_cashier, blr_reg)
    assert client.post(f"{API}/pos/returns", headers=w.h(w.blr_cashier, "ret-key-0005"), json={
        "session_id": blr, "sale_id": sale["id"], "reason": "other", "lines": one_sellable, "refunds": []}).status_code == 404
    assert client.get(f"{API}/pos/sales/by-number", headers=w.h(w.blr_cashier), params={"number": num}).status_code == 404


# --- drawer and tender reconciliation, reports ------------------------------------------------------------------------

def test_cash_drawer_reconciliation_paid_outs_and_review(client, pos, db):
    w = pos
    policy(db, w)
    sid = open_s(client, w, w.cashier, w.r1, float_="1000.00")
    sale = sell(client, w, w.cashier, sid, [{"sku_id": w.s1, "quantity": 2}], [cash("210.00", tendered="500.00")]).json()
    sell(client, w, w.cashier, sid, [{"sku_id": w.s2, "quantity": 1}], [{"method": "card", "amount": "51.98", "reference": "AUTH-1"}])
    assert client.post(f"{API}/pos/sessions/{sid}/cash", headers=w.h(w.cashier), json={"kind": "paid_in", "amount": "50", "reason": "Float top-up"}).status_code == 201
    r = client.post(f"{API}/pos/sessions/{sid}/cash", headers=w.h(w.cashier), json={"kind": "paid_out", "amount": "100", "reason": "Courier"})
    assert r.status_code == 403
    code = approval(client, w, sid, "paid_out", max_amount="100")
    assert client.post(f"{API}/pos/sessions/{sid}/cash", headers=w.h(w.cashier), json={"kind": "paid_out", "amount": "100", "reason": "Courier",
                                                                                      "approval_code": code}).status_code == 201
    code = approval(client, w, sid, "return", max_amount="105")
    assert client.post(f"{API}/pos/returns", headers=w.h(w.cashier, "drawer-ret-01"), json={
        "session_id": sid, "sale_id": sale["id"], "reason": "changed_mind", "approval_code": code,
        "lines": [{"sale_line_id": sale["lines"][0]["id"], "quantity": 1, "condition": "sellable"}],
        "refunds": [{"method": "cash", "amount": "105.00"}]}).status_code == 201
    # expected = 1000 float + 210 cash sale (net of 290 change) + 50 paid in - 100 paid out - 105 cash refund = 1055.00
    t = client.get(f"{API}/pos/sessions/{sid}", headers=w.h(w.br_admin)).json()["totals"]
    assert (t["expected_cash"], t["by_method"]["card"]["unverified"], t["sales_count"], t["refunds_total"]) == ("1055.00", "51.98", 2, "105.00")
    closed = client.post(f"{API}/pos/sessions/{sid}/close", headers=w.h(w.cashier), json={"counted_cash": "1054.50", "note": "Counted twice"}).json()
    assert (closed["status"], closed["expected_cash"], closed["variance"]) == ("reconciled", "1055.00", "-0.50")   # within the 1.00 tolerance
    assert client.post(f"{API}/pos/sessions/{sid}/close", headers=w.h(w.cashier), json={"counted_cash": "1054.50"}).json()["status"] == "reconciled"
    assert client.post(f"{API}/pos/sessions/{sid}/close", headers=w.h(w.cashier), json={"counted_cash": "1000"}).status_code == 409
    assert sell(client, w, w.cashier, sid, [{"sku_id": w.s1, "quantity": 1}], [cash("105.00")]).status_code == 409    # closed session
    # a short drawer waits for a supervisor review (never the cashier)
    s2 = open_s(client, w, w.cashier, w.r1, float_="500.00")
    sell(client, w, w.cashier, s2, [{"sku_id": w.s1, "quantity": 1}], [cash("105.00")])
    short = client.post(f"{API}/pos/sessions/{s2}/close", headers=w.h(w.cashier), json={"counted_cash": "580.00"}).json()
    assert (short["status"], short["variance"]) == ("closed", "-25.00")
    assert client.post(f"{API}/pos/sessions/{s2}/review", headers=w.h(w.cashier), json={"note": "ok"}).status_code == 403
    rv = client.post(f"{API}/pos/sessions/{s2}/review", headers=w.h(w.br_admin), json={"note": "Shortage noted; cashier briefed"}).json()
    assert rv["status"] == "reconciled" and rv["reviewed_by"] == w.br_admin.id
    # reports (supervisor), tender matching (finance only)
    rep = client.get(f"{API}/pos/reports/summary", headers=w.h(w.br_admin), params={"location_id": w.hyd_branch.id}).json()
    assert (rep["sales_count"], rep["net_sales"], rep["refunds"], rep["net_after_refunds"]) == (3, "366.98", "105.00", "261.98")
    assert client.get(f"{API}/pos/reports/summary", headers=w.h(w.cashier)).status_code == 403
    [card] = client.get(f"{API}/pos/payments", headers=w.h(w.br_admin), params={"status": "unverified"}).json()
    assert card["method"] == "card" and card["document_number"].endswith("/000002")
    assert client.post(f"{API}/pos/payments/{card['id']}/match", headers=w.h(w.br_admin), json={"statement_reference": "STMT-1"}).status_code == 403
    m = client.post(f"{API}/pos/payments/{card['id']}/match", headers=w.h(w.hyd_admin), json={"statement_reference": "HDFC-SETTLE-0921"})
    assert m.status_code == 200 and m.json()["status"] == "matched"
    assert client.post(f"{API}/pos/payments/{card['id']}/match", headers=w.h(w.hyd_admin), json={"statement_reference": "OTHER"}).status_code == 409
    cash_pay = client.get(f"{API}/pos/payments", headers=w.h(w.br_admin), params={"method": "cash"}).json()[0]
    assert client.post(f"{API}/pos/payments/{cash_pay['id']}/match", headers=w.h(w.hyd_admin), json={"statement_reference": "X-1"}).status_code == 409


def test_isolation_and_append_only_audit(client, pos, db):
    w = pos
    sid = open_s(client, w, w.cashier, w.r1)
    sale = sell(client, w, w.cashier, sid, [{"sku_id": w.s1, "quantity": 1}], [cash("105.00")]).json()
    for user in (w.blr_cashier, w.other_super):
        assert client.get(f"{API}/pos/sales/{sale['id']}", headers=w.h(user)).status_code == 404
        assert client.get(f"{API}/pos/sales/{sale['id']}/receipt", headers=w.h(user)).status_code == 404
        assert client.get(f"{API}/pos/sessions/{sid}", headers=w.h(user)).status_code == 404
        assert client.get(f"{API}/pos/sales", headers=w.h(user)).json() == []
        assert client.post(f"{API}/pos/quote", headers=w.h(user), json={"session_id": sid, "lines": [{"sku_id": w.s1, "quantity": 1}]}).status_code in (404, 409)
    assert client.get(f"{API}/pos/registers", headers=w.h(w.other_super)).json() == []
    assert client.get(f"{API}/pos/events", headers=w.h(w.cashier)).status_code == 403
    assert db.scalar(text("SELECT count(*) FROM audit_events WHERE action = 'pos.sale'")) == 1
    with pytest.raises(Exception, match="append-only"):
        db.execute(text("UPDATE pos_events SET event = 'tampered'"))
    db.rollback()
    with pytest.raises(Exception, match="append-only"):
        db.execute(text("DELETE FROM pos_events"))
    db.rollback()


# --- offline billing --------------------------------------------------------------------------------------------------

def offline_sale(pack, seq, lines, *, tenders=None, client_id=None, total=None, enrollment=None, prefix=None):
    """What the browser till stores and later uploads (cash only)."""
    grand = total or str(sum((Decimal(ln["unit_price"]) * ln["quantity"] * (1 + Decimal(ln["tax_rate_pct"]) / 100)).quantize(Decimal("0.01"), ROUND_HALF_UP)
                             for ln in lines))
    return {"client_id": client_id or str(uuid.uuid4()), "enrollment_id": enrollment or pack["enrollment_id"], "seq": seq,
            "number": f"{prefix or pack['receipt_prefix']}-{seq:05d}", "session_id": pack["session_id"], "sold_at": datetime.now(UTC).isoformat(),
            "lines": lines, "tenders": tenders or [{"method": "cash", "amount": grand, "tendered": grand}], "grand_total": grand}


def test_offline_enrollment_allocation_and_idempotent_sync(client, pos, db):
    w = pos
    sid = open_s(client, w, w.cashier, w.r1)
    assert client.get(f"{API}/pos/registers/{w.r1}/offline-pack", headers=w.h(w.cashier)).status_code == 409        # not enrolled
    assert client.post(f"{API}/pos/registers/{w.r1}/offline/enroll", headers=w.h(w.cashier)).status_code == 403
    assert client.post(f"{API}/pos/registers/{w.r1}/offline/enroll", headers=w.h(w.br_admin)).status_code == 403    # pos:manage only
    st = client.post(f"{API}/pos/registers/{w.r1}/offline/enroll", headers=w.h(w.hyd_admin)).json()
    assert st["enrolled"] and st["receipt_prefix"].startswith("OFF-HYD-T1-")
    assert client.post(f"{API}/pos/registers/{w.r1}/allocations", headers=w.h(w.cashier), json={"items": [{"sku_id": w.s1, "quantity": 3}]}).status_code == 403
    assert client.post(f"{API}/pos/registers/{w.r1}/allocations", headers=w.h(w.br_admin), json={"items": [{"sku_id": w.s1, "quantity": 30}]}).status_code == 409
    st = client.post(f"{API}/pos/registers/{w.r1}/allocations", headers=w.h(w.br_admin), json={"items": [{"sku_id": w.s1, "quantity": 3}]}).json()
    assert st["allocations"] == [{"sku_id": w.s1, "sku_code": "A1", "held": 3}] and on_hand(db, w, w.s1) == (10, 3)
    pack = client.get(f"{API}/pos/registers/{w.r1}/offline-pack", headers=w.h(w.cashier)).json()
    assert pack["session_id"] == sid and [(i["sku_id"], i["allocated"], i["unit_price"]) for i in pack["items"]] == [(w.s1, 3, "100.00")]
    a1 = {"sku_id": w.s1, "quantity": 2, "unit_price": "100.00", "tax_rate_pct": "5.00"}
    first = offline_sale(pack, 1, [a1])
    sync = lambda sales, user=None: client.post(f"{API}/pos/registers/{w.r1}/sync", headers=w.h(user or w.cashier), json={"sales": sales})  # noqa: E731
    [res] = sync([first]).json()
    assert (res["status"], res["number"], res["conflicts"]) == ("recorded", first["number"], [])
    assert on_hand(db, w, w.s1) == (8, 1)                                   # consumed from the allocation: reserved 3 -> 1
    [again] = sync([first]).json()
    assert again["status"] == "duplicate" and again["sale_id"] == res["sale_id"] and on_hand(db, w, w.s1) == (8, 1)
    sale = client.get(f"{API}/pos/sales/{res['sale_id']}", headers=w.h(w.cashier)).json()
    assert (sale["source"], sale["grand_total"], sale["payments"][0]["status"]) == ("offline", "210.00", "received")
    # seq 3 arrives before seq 2: the gap is an open conflict until seq 2 is synchronized
    third = offline_sale(pack, 3, [{**a1, "quantity": 1}])
    assert sync([third]).json()[0]["status"] == "recorded"
    gaps = [c for c in client.get(f"{API}/pos/conflicts", headers=w.h(w.br_admin)).json() if c["kind"] == "sequence_gap"]
    assert [g["details"]["missing_number"] for g in gaps] == [f"{pack['receipt_prefix']}-00002"]
    # an over-allocation is recorded and flagged (extra units from free stock); UPI offline and wrong totals are rejected
    second = offline_sale(pack, 2, [{**a1, "quantity": 1}])
    upi = offline_sale(pack, 4, [a1], tenders=[{"method": "upi", "amount": "210.00"}])
    bad = offline_sale(pack, 5, [a1], total="1.00", tenders=[{"method": "cash", "amount": "1.00"}])
    out = {r["client_id"]: r for r in sync([second, upi, bad]).json()}
    assert out[second["client_id"]]["status"] == "recorded" and out[second["client_id"]]["conflicts"] == ["over_allocation"]
    assert out[upi["client_id"]]["status"] == "rejected" and "cash only" in out[upi["client_id"]]["reason"]
    assert out[bad["client_id"]]["status"] == "rejected"
    assert on_hand(db, w, w.s1) == (6, 0)
    open_kinds = sorted(c["kind"] for c in client.get(f"{API}/pos/conflicts", headers=w.h(w.br_admin)).json())
    assert open_kinds == ["over_allocation", "rejected", "rejected"]                                  # the gap at 2 closed itself
    rejected = [c for c in client.get(f"{API}/pos/conflicts", headers=w.h(w.br_admin)).json() if c["kind"] == "rejected"]
    assert {c["details"]["payload"]["client_id"] for c in rejected} == {upi["client_id"], bad["client_id"]}   # nothing silently dropped
    # a price changed in the catalog after the pack: recorded at the charged price, flagged for review
    db.execute(update(Sku).where(Sku.id == w.s1).values(price=Decimal("110.00")))
    db.commit()
    six = offline_sale(pack, 6, [{**a1, "quantity": 1}])
    assert sync([six]).json()[0]["conflicts"] == ["over_allocation", "price_mismatch"]
    # 4 and 5 were rejected, so they are also missing numbers now: flagged, never silently skipped
    gaps = sorted(c["details"]["missing_number"][-5:] for c in client.get(f"{API}/pos/conflicts", headers=w.h(w.br_admin)).json() if c["kind"] == "sequence_gap")
    assert gaps == ["00004", "00005"]
    ev = [e["event"] for e in client.get(f"{API}/pos/events", headers=w.h(w.br_admin), params={"session_id": sid}).json()]
    assert ev.count("offline_sale_synced") == 4
    st = client.get(f"{API}/pos/registers/{w.r1}/offline", headers=w.h(w.br_admin)).json()
    assert (st["last_synced_seq"], st["synced_sales"]) == (6, 4)


def test_offline_stock_shortfall_closed_session_revocation_and_concurrent_sync(client, pos, db):
    w = pos
    sid = open_s(client, w, w.cashier, w.r1)
    client.post(f"{API}/pos/registers/{w.r1}/offline/enroll", headers=w.h(w.hyd_admin))
    client.post(f"{API}/pos/registers/{w.r1}/allocations", headers=w.h(w.br_admin), json={"items": [{"sku_id": w.s2, "quantity": 1}]})
    pack = client.get(f"{API}/pos/registers/{w.r1}/offline-pack", headers=w.h(w.cashier)).json()
    a2 = {"sku_id": w.s2, "quantity": 1, "unit_price": "49.50", "tax_rate_pct": "5.00"}
    # meanwhile the other two A2 units are sold at the other till
    s2 = open_s(client, w, w.cashier2, w.r2)
    assert sell(client, w, w.cashier2, s2, [{"sku_id": w.s2, "quantity": 2}], [cash("103.95")]).status_code == 201
    # two concurrent uploads of the same offline batch record each sale once
    batch = [offline_sale(pack, 1, [a2]), offline_sale(pack, 2, [{**a2, "quantity": 2}])]
    results, barrier = [], threading.Barrier(2)

    def go():
        barrier.wait()
        with TestClient(app) as tc:
            results.append(tc.post(f"{API}/pos/registers/{w.r1}/sync", headers=w.h(w.cashier), json={"sales": batch}).json())
    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    statuses = sorted(r["status"] for res in results for r in res)
    assert statuses == ["duplicate", "duplicate", "recorded", "recorded"]
    # seq 1 took the allocated unit; seq 2 (2 units) found no stock: recorded with stock pending and an open conflict
    rec2 = next(r for res in results for r in res if r["client_id"] == batch[1]["client_id"] and r["status"] == "recorded")
    assert rec2["conflicts"] == ["insufficient_stock"] and on_hand(db, w, w.s2) == (0, 0)
    sale2 = client.get(f"{API}/pos/sales/{rec2['sale_id']}", headers=w.h(w.cashier)).json()
    assert sale2["lines"][0]["stock_deducted"] is False and moves(db, "POS_SALE", rec2["sale_id"]) == 0
    [conf] = [c for c in client.get(f"{API}/pos/conflicts", headers=w.h(w.br_admin)).json() if c["kind"] == "insufficient_stock"]
    assert client.post(f"{API}/pos/conflicts/{conf['id']}/resolve", headers=w.h(w.br_admin), json={"resolution": "Recount", "retry_stock": True}).status_code == 409
    assert client.post(f"{API}/inventory/receipts", headers=w.h(w.super, "late-receipt-01"),
                       json={"location_id": w.hyd_branch.id, "sku_id": w.s2, "quantity": 2}).status_code == 201
    ok = client.post(f"{API}/pos/conflicts/{conf['id']}/resolve", headers=w.h(w.br_admin), json={"resolution": "Stock received", "retry_stock": True})
    assert ok.status_code == 200 and on_hand(db, w, w.s2) == (0, 0) and moves(db, "POS_SALE", rec2["sale_id"]) == 1
    assert client.post(f"{API}/pos/conflicts/{conf['id']}/resolve", headers=w.h(w.br_admin), json={"resolution": "again", "retry_stock": True}).status_code == 200
    assert moves(db, "POS_SALE", rec2["sale_id"]) == 1                                                  # never deducted twice
    # the session is counted, then a late offline sale arrives: recorded into that session, flagged
    client.post(f"{API}/pos/sessions/{sid}/close", headers=w.h(w.cashier), json={"counted_cash": "1000.00"})
    client.post(f"{API}/inventory/receipts", headers=w.h(w.super, "late-receipt-02"), json={"location_id": w.hyd_branch.id, "sku_id": w.s2, "quantity": 5})
    late = offline_sale(pack, 3, [a2])
    assert client.post(f"{API}/pos/registers/{w.r1}/sync", headers=w.h(w.cashier), json={"sales": [late]}).json()[0]["conflicts"] == [
        "over_allocation", "session_closed"]
    # revoked enrollment: sales made before the revocation still synchronize (flagged); an unknown enrollment is rejected
    client.post(f"{API}/pos/registers/{w.r1}/offline/revoke", headers=w.h(w.hyd_admin))
    after = offline_sale(pack, 4, [a2])
    assert client.post(f"{API}/pos/registers/{w.r1}/sync", headers=w.h(w.cashier), json={"sales": [after]}).json()[0]["conflicts"] == [
        "enrollment_revoked", "over_allocation", "session_closed"]
    fake = str(uuid.uuid4())
    forged = offline_sale(pack, 1, [a2], enrollment=fake, prefix=f"OFF-HYD-T1-{fake.replace('-', '')[:6].upper()}")
    assert client.post(f"{API}/pos/registers/{w.r1}/sync", headers=w.h(w.cashier), json={"sales": [forged]}).json()[0]["status"] == "rejected"
    # the BLR cashier cannot upload to a HYD register
    assert client.post(f"{API}/pos/registers/{w.r1}/sync", headers=w.h(w.blr_cashier), json={"sales": [late]}).status_code == 404
    # releasing allocations returns held units to the branch
    client.post(f"{API}/pos/registers/{w.r1}/offline/enroll", headers=w.h(w.hyd_admin))
    client.post(f"{API}/pos/registers/{w.r1}/allocations", headers=w.h(w.br_admin), json={"items": [{"sku_id": w.s1, "quantity": 4}]})
    assert on_hand(db, w, w.s1) == (10, 4)
    released = client.post(f"{API}/pos/registers/{w.r1}/allocations/release", headers=w.h(w.br_admin)).json()["allocations"]
    assert {a["held"] for a in released} == {0}
    assert on_hand(db, w, w.s1) == (10, 0)
