"""Phase 5: price comparison and regional products.

All competitor data here is SYNTHETIC test data pushed through test-only sources (codes TEST-*, fictional brand
"Sunfield"). Nothing represents a real retailer's price.

Covers: four-eyes source approval and licence gating; feed validation (currency, future timestamps, regions, GTIN check
digit); false-match protection (brand, unit, variant, different GTIN); pack normalization (2 x 500 g == 1 kg) and
different-pack unit pricing; freshness and tax-basis exclusion; savings and the "never cheapest" claim; delivered-price
honesty; display licence; price history; undercut alerts and price-drop watches; the provider API adapter; regional
origin, collections, language, discovery, shipping lanes and restrictions, unsupported regions; tenant isolation.
"""
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select, update

from app.core.permissions import Role
from app.models import (
    Customer, CustomerNotification, ExternalPriceObservation, Location, LocationType, Notification, PriceSource, Product, Region, Sku,
)
from app.models.common import utcnow
from app.services import price_sources

from .test_commerce import API, H, reset_auth_limiter, shop  # noqa: F401
from .test_transfers import env  # noqa: F401

SHOP = f"{API}/shop/DM"


def gtin(body12: str) -> str:
    """Append a valid GS1 check digit to 12 digits."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body12)))
    return body12 + str((10 - total % 10) % 10)


GTIN_A1, GTIN_OTHER = gtin("890000000001"), gtin("890000000002")


def row(ext, title, price, hours_ago=1, **kw):
    return {"external_id": ext, "title": title, "price": str(price), "currency": "INR", "observed_at": (utcnow() - timedelta(hours=hours_ago)).isoformat(),
            "tax_included": True, **kw}


@pytest.fixture
def pr(shop, client, db):  # noqa: F811
    """A1 = Sunfield Whole Wheat Atta 1 kg at 100 + 5% tax (105 incl.); A2 = the 5 kg pack at 450 + tax. One approved licensed
    feed (customer display allowed) created by the product manager and approved by the regional admin."""
    w = shop
    w.pm = w.user(Role.PRODUCT_MANAGER, locations=[w.hyd_branch])
    w.approver = w.user(Role.REGIONAL_ADMIN, regions=[w.hyd])
    db.execute(update(Product).where(Product.org_id == w.org.id).values(name="Whole Wheat Atta"))
    db.commit()
    for sid, price in ((w.s1, "100"), (w.s2, "450")):
        assert client.post(f"{API}/skus/{sid}/price", headers=w.h(w.super), json={"price": price, "currency": "INR"}).status_code == 201
    for sid, qty in ((w.s1, 1), (w.s2, 5)):
        r = client.put(f"{API}/pricing/skus/{sid}/pack", headers=w.h(w.pm), json={"brand": "Sunfield", "net_quantity": qty, "unit": "kg"})
        assert r.status_code == 200, r.text
    w.src = new_source(client, w, "TEST-FEED", display_allowed=True)
    return w


def new_source(client, w, code, approve=True, **over):
    body = {"code": code, "name": f"{code} (synthetic)", "kind": "licensed_feed", "adapter": "licensed_feed",
            "license_reference": "TEST LICENCE - synthetic test data", "license_expires_at": (utcnow() + timedelta(days=365)).isoformat(),
            "max_age_hours": 24, **over}
    r = client.post(f"{API}/pricing/sources", headers=w.h(w.pm), json=body)
    assert r.status_code == 201, r.text
    if approve:
        assert client.post(f"{API}/pricing/sources/{r.json()['id']}/approve", headers=w.h(w.approver),
                           json={"note": "licence checked"}).status_code == 200
    return r.json()["id"]


def feed(client, w, src, rows):
    r = client.post(f"{API}/pricing/sources/{src}/feed", headers=w.h(w.pm), json={"rows": rows})
    assert r.status_code == 200, r.text
    return r.json()


def matches(client, w, sku, status=None):
    q = f"?sku_id={sku}" + (f"&status={status}" if status else "")
    return client.get(f"{API}/pricing/matches{q}", headers=w.h(w.pm)).json()


def confirm_all(client, w, sku):
    for m in matches(client, w, sku, "suggested"):
        assert client.post(f"{API}/pricing/matches/{m['id']}/confirm", headers=w.h(w.pm), json={"note": "same item"}).status_code == 200


def compare(client, w, sku, pin="500001", staff=False):
    if staff:
        return client.get(f"{API}/pricing/skus/{sku}/comparison?location_id={w.hyd_branch.id}&postal_code={pin}", headers=w.h(w.pm)).json()
    return client.get(f"{SHOP}/skus/{sku}/compare?location_id={w.hyd_branch.id}&postal_code={pin}").json()


# --- sources --------------------------------------------------------------------------------------------------------------------

def test_source_approval_licence_and_permissions(client, pr, db):
    w = pr
    sid = new_source(client, w, "TEST-PENDING", approve=False)
    assert client.post(f"{API}/pricing/sources/{sid}/approve", headers=w.h(w.pm), json={"note": "self"}).status_code == 403   # no perm
    w.pm2 = w.user(Role.REGIONAL_ADMIN, regions=[w.hyd])
    db.commit()
    r = client.post(f"{API}/pricing/sources", headers=w.h(w.pm2), json={
        "code": "TEST-SELF", "name": "Self approval", "kind": "licensed_feed", "adapter": "licensed_feed", "license_reference": "TEST LICENCE",
        "license_expires_at": (utcnow() + timedelta(days=5)).isoformat()})
    assert client.post(f"{API}/pricing/sources/{r.json()['id']}/approve", headers=w.h(w.pm2), json={"note": "self"}).status_code == 403
    assert client.post(f"{API}/pricing/sources/{sid}/feed", headers=w.h(w.pm), json={"rows": [row("X", "Sunfield Atta 1 kg", 1)]}).status_code == 409
    expired = {"code": "TEST-OLD", "name": "x", "kind": "licensed_feed", "adapter": "licensed_feed", "license_reference": "TEST LICENCE",
               "license_expires_at": (utcnow() - timedelta(days=1)).isoformat()}
    assert client.post(f"{API}/pricing/sources", headers=w.h(w.pm), json=expired).status_code == 422
    assert client.post(f"{API}/pricing/sources", headers=w.h(w.pm), json={**expired, "code": "TEST-SCRAPE", "adapter": "web_scraper",
                       "license_expires_at": (utcnow() + timedelta(days=1)).isoformat()}).status_code == 422          # no scraping adapter
    for u in (w.br_admin, w.c1):
        hdr = w.h(u) if u is not w.c1 else H(w.c1)
        assert client.post(f"{API}/pricing/sources", headers=hdr, json={**expired, "code": "TEST-NOPE"}).status_code in (401, 403)
    assert client.get(f"{API}/pricing/sources", headers=w.h(w.other_super)).json() == []                                 # tenant


def test_feed_validation_and_idempotency(client, pr, db):
    w = pr
    good = row("X1", "Sunfield Whole Wheat Atta 1 kg", "110.00", brand="Sunfield", net_quantity="1", unit="kg")
    out = feed(client, w, w.src, [
        good,
        {**good, "external_id": "BAD1", "currency": "USD"},
        {**good, "external_id": "BAD2", "observed_at": (utcnow() + timedelta(days=1)).isoformat()},
        {**good, "external_id": "BAD3", "region_code": "Atlantis"},
        {**good, "external_id": "BAD4", "gtin": "8900000000010"[:-1] + "9"},
        {**good, "external_id": "BAD5", "price": "-3"},
        {**good, "external_id": "BAD6", "observed_at": "2026-01-01T10:00:00"},                                   # no timezone
    ])
    assert out["accepted"] == 1 and len(out["rejected"]) == 6
    assert feed(client, w, w.src, [good])["duplicates"] == 1                                                      # replay
    with pytest.raises(Exception):
        with db.begin_nested():
            db.execute(update(ExternalPriceObservation).values(price=Decimal("1")))                               # append-only
    db.rollback()


# --- matching ---------------------------------------------------------------------------------------------------------------------

def test_false_matches_are_refused_and_packs_normalized(client, pr, db):
    w = pr
    feed(client, w, w.src, [
        row("SAME", "Sunfield Whole Wheat Atta 1 kg", "110", brand="Sunfield", net_quantity="1", unit="kg"),
        row("TITLEPACK", "Sunfield Whole Wheat Atta 2 x 500 g", "108", brand="Sunfield"),          # 2 x 500 g parsed = 1 kg
        row("BIG", "Sunfield Whole Wheat Atta 10 kg", "900", brand="Sunfield", net_quantity="10", unit="kg"),
        row("OTHERBRAND", "Goldleaf Whole Wheat Atta 1 kg", "60", brand="Goldleaf", net_quantity="1", unit="kg"),
        row("OIL", "Sunfield Whole Wheat Oil 1 L", "70", brand="Sunfield", net_quantity="1", unit="l"),
        row("VARIANT", "Sunfield Multigrain Atta 1 kg", "65", brand="Sunfield", net_quantity="1", unit="kg"),
        row("NOSIZE", "Sunfield Whole Wheat Atta family pack", "50", brand="Sunfield"),
        row("NOBRAND", "Whole Wheat Atta 1 kg", "55", net_quantity="1", unit="kg"),
    ])
    out = client.post(f"{API}/pricing/skus/{w.s1}/match", headers=w.h(w.pm)).json()
    found = {m["listing_title"]: m for m in matches(client, w, w.s1)}
    assert set(found) == {"Sunfield Whole Wheat Atta 1 kg", "Sunfield Whole Wheat Atta 2 x 500 g", "Sunfield Whole Wheat Atta 10 kg"}
    assert found["Sunfield Whole Wheat Atta 2 x 500 g"]["pack_relation"] == "same_pack"
    assert found["Sunfield Whole Wheat Atta 10 kg"]["pack_relation"] == "different_pack"
    assert all(m["status"] == "suggested" for m in found.values()) and out["auto_confirmed"] == 0   # people confirm attribute matches
    # a person cannot confirm a listing onto a SKU whose unit no longer agrees
    m = found["Sunfield Whole Wheat Atta 1 kg"]
    assert client.put(f"{API}/pricing/skus/{w.s1}/pack", headers=w.h(w.pm), json={"brand": "Sunfield", "net_quantity": 1, "unit": "l"}).status_code == 200
    r = client.post(f"{API}/pricing/matches/{m['id']}/confirm", headers=w.h(w.pm), json={"note": "looks same"})
    assert r.status_code == 409 and "unit mismatch" in r.text
    assert client.post(f"{API}/pricing/matches/{m['id']}/confirm", headers=w.h(w.other_super), json={"note": "other tenant"}).status_code == 404


def test_gtin_auto_confirm_and_different_gtin_refused(client, pr, db):
    w = pr
    assert client.patch(f"{API}/skus/{w.s1}", headers=w.h(w.super), json={"barcode": GTIN_A1}).status_code == 200
    feed(client, w, w.src, [
        row("G-SAME", "Sunfield Atta 1kg", "111", brand="Sunfield", gtin=GTIN_A1, net_quantity="1", unit="kg"),
        row("G-OTHER", "Sunfield Whole Wheat Atta 1 kg", "60", brand="Sunfield", gtin=GTIN_OTHER, net_quantity="1", unit="kg"),
    ])
    out = client.post(f"{API}/pricing/sources/{w.src}/match", headers=w.h(w.pm)).json()
    assert out["auto_confirmed"] == 1
    got = {m["listing_title"]: m["status"] for m in matches(client, w, w.s1)}
    assert got == {"Sunfield Atta 1kg": "confirmed"}                                    # the different-GTIN listing is not a match
    # the same listing can never be confirmed as two SKUs
    second = [m for m in matches(client, w, w.s2)]
    assert all(m["listing_title"] != "Sunfield Atta 1kg" or m["status"] != "confirmed" for m in second)


# --- comparison ------------------------------------------------------------------------------------------------------------------

def test_comparison_claims_freshness_tax_and_delivery(client, pr, db):
    w = pr
    tax_unknown = new_source(client, w, "TEST-NOTAX", display_allowed=True)
    feed(client, w, w.src, [
        row("SAME", "Sunfield Whole Wheat Atta 1 kg", "110", brand="Sunfield", net_quantity="1", unit="kg", delivery_fee="30", in_stock=True),
        row("STALE", "Sunfield Whole Wheat Atta 1kg pouch", "90", hours_ago=48, brand="Sunfield", net_quantity="1", unit="kg"),
    ])
    feed(client, w, tax_unknown, [row("NT", "Sunfield Whole Wheat Atta 1 kg", "80", brand="Sunfield", net_quantity="1", unit="kg",
                                      tax_included=None)])
    client.post(f"{API}/pricing/skus/{w.s1}/match", headers=w.h(w.pm))
    confirm_all(client, w, w.s1)
    c = compare(client, w, w.s1)
    assert c["dealsmart"]["price_incl_tax"] == "105.00" and c["dealsmart"]["unit_price"] == "105.00"
    issues = {o["listing_title"]: o["issues"] for o in c["offers"]}
    assert issues["Sunfield Whole Wheat Atta 1kg pouch"] == ["outdated"]
    assert "tax_basis_unknown" in [i for v in issues.values() for i in v]
    assert c["verified_sources"] == 1 and c["verdict"] == "lowest_among_checked"
    assert "cheapest" not in (c["claim_text"] or "").lower() and "1 verified source" in c["claim_text"]
    assert c["savings"]["amount"] == "5.00" and c["savings"]["versus"] == "TEST-FEED (synthetic)"
    # delivered: 105 + 40 vs 110 + 30 -> the other source is lower once delivery is included, and we say so
    d = c["delivered_comparison"]
    assert d["dealsmart_delivered_price"] == "145.00" and d["lowest_other_delivered_price"] == "140.00" and d["dealsmart_is_lowest"] is False
    # outside the delivery area our fee is unknown: no delivered comparison
    assert compare(client, w, w.s1, pin="999999")["delivered_comparison"] is None
    # when every fresh offer goes stale there is no claim at all
    db.execute(update(PriceSource).values(max_age_hours=0))
    db.commit()
    c2 = compare(client, w, w.s1)
    assert c2["verdict"] == "no_verified_comparison" and c2["claim"] is None and c2["savings"] is None


def test_different_pack_unit_price_and_lower_price_elsewhere_with_staff_alert(client, pr, db):
    w = pr
    feed(client, w, w.src, [row("BIG", "Sunfield Whole Wheat Atta 10 kg", "900", brand="Sunfield", net_quantity="10", unit="kg")])
    client.post(f"{API}/pricing/skus/{w.s1}/match", headers=w.h(w.pm))
    confirm_all(client, w, w.s1)
    c = compare(client, w, w.s1)
    big = c["offers"][0]
    assert big["pack_relation"] == "different_pack" and big["unit_price"] == "90.00" and big["unit_price_basis"] == "per_kg"
    assert c["verdict"] == "lower_price_elsewhere" and c["savings"] is None and "lower unit price" in c["claim_text"]
    # a new observation from a confirmed listing undercutting us alerts pricing staff in scope (not the branch admin)
    out = feed(client, w, w.src, [row("BIG", "Sunfield Whole Wheat Atta 10 kg", "880", hours_ago=0.5, brand="Sunfield", net_quantity="10", unit="kg")])
    assert out["undercut_alerts"] >= 1
    kinds = {(n.user_id, n.kind) for n in db.scalars(select(Notification).where(Notification.kind == "pricing.undercut"))}
    assert (w.pm.id, "pricing.undercut") in kinds and (w.br_admin.id, "pricing.undercut") not in kinds


def test_display_licence_suspension_expiry_and_history(client, pr, db):
    w = pr
    internal = new_source(client, w, "TEST-INTERNAL", display_allowed=False)
    feed(client, w, internal, [row("I1", "Sunfield Whole Wheat Atta 1 kg", "120", brand="Sunfield", net_quantity="1", unit="kg")])
    feed(client, w, w.src, [row("S1", "Sunfield Whole Wheat Atta 1 kg", "115", brand="Sunfield", net_quantity="1", unit="kg")])
    client.post(f"{API}/pricing/skus/{w.s1}/match", headers=w.h(w.pm))
    confirm_all(client, w, w.s1)
    assert {o["source_code"] for o in compare(client, w, w.s1)["offers"]} == {"TEST-FEED"}                     # customer
    assert {o["source_code"] for o in compare(client, w, w.s1, staff=True)["offers"]} == {"TEST-FEED", "TEST-INTERNAL"}
    assert client.post(f"{API}/pricing/sources/{w.src}/suspend", headers=w.h(w.approver), json={"note": "licence dispute"}).status_code == 200
    assert compare(client, w, w.s1)["offers"] == []
    db.execute(update(PriceSource).where(PriceSource.id == internal).values(license_expires_at=utcnow() - timedelta(minutes=1)))
    db.commit()
    assert compare(client, w, w.s1, staff=True)["offers"] == []
    assert client.post(f"{API}/pricing/sources/{internal}/feed", headers=w.h(w.pm), json={"rows": [row("I1", "x atta", 1)]}).status_code == 409
    h = client.get(f"{API}/pricing/skus/{w.s1}/history", headers=w.h(w.pm)).json()
    assert [x["price"] for x in h["dealsmart"]][-1] == "100.00" and len(h["external"]) == 2                       # history kept
    assert client.get(f"{API}/pricing/skus/{w.s1}/history", headers=w.h(w.other_super)).status_code == 404
    assert client.get(f"{API}/shop/OTHER/skus/{w.s1}/compare?location_id={w.hyd_branch.id}").status_code == 404


def test_best_deal_and_price_drop_watch(client, pr, db):
    w = pr
    b = client.get(f"{SHOP}/products/{db.get(Sku, w.s1).product_id}/best-deal?location_id={w.hyd_branch.id}").json()
    units = {s["sku_id"]: s["unit_price"] for s in b["skus"]}
    assert units == {w.s1: "105.00", w.s2: "94.50"} and b["best_value_sku_id"] == w.s2
    assert client.put(f"{API}/customer/price-watches/{w.s1}", headers=H(w.c1)).status_code == 200
    assert client.put(f"{API}/customer/price-watches/99999", headers=H(w.c1)).status_code == 404
    assert client.post(f"{API}/skus/{w.s1}/price", headers=w.h(w.super), json={"price": "120", "currency": "INR"}).status_code == 201
    assert client.post(f"{API}/skus/{w.s1}/price", headers=w.h(w.super), json={"price": "90", "currency": "INR"}).status_code == 201
    notes = db.scalars(select(CustomerNotification).where(CustomerNotification.kind == "price.dropped")).all()
    asha = db.scalar(select(Customer.id).where(Customer.email == "asha@example.com", Customer.org_id == w.org.id))
    assert len(notes) == 1 and notes[0].customer_id == asha                             # one drop alert, only for the watcher
    assert "90.00" in notes[0].body and "was 100.00" in notes[0].body
    assert client.get(f"{API}/customer/price-watches", headers=H(w.c2)).json() == []
    assert client.delete(f"{API}/customer/price-watches/{w.s1}", headers=H(w.c1)).status_code == 204


def test_provider_api_adapter(client, pr, db, monkeypatch):
    w = pr
    base = {"code": "TEST-API", "name": "TEST-API (synthetic)", "kind": "provider_api", "adapter": "provider_json_api",
            "license_reference": "TEST API TERMS - synthetic", "license_expires_at": (utcnow() + timedelta(days=30)).isoformat(),
            "prices_include_tax": True, "display_allowed": True}
    bad = [{"base_url": "http://prices.test.invalid", "api_key_env": "PRICE_SOURCE_TEST_KEY"},
           {"base_url": "https://prices.test.invalid", "api_key_env": "PRICE_SOURCE_TEST_KEY", "api_key": "secret"},
           {"base_url": "https://prices.test.invalid", "api_key_env": "HOME"}]
    for cfg in bad:
        assert client.post(f"{API}/pricing/sources", headers=w.h(w.pm), json={**base, "config": cfg}).status_code == 422
    sid = new_source(client, w, "TEST-API", **{k: v for k, v in base.items() if k != "code"},
                     config={"base_url": "https://prices.test.invalid", "api_key_env": "PRICE_SOURCE_TEST_KEY"})
    monkeypatch.delenv("PRICE_SOURCE_TEST_KEY", raising=False)
    assert client.post(f"{API}/pricing/sources/{sid}/sync", headers=w.h(w.pm)).status_code == 409             # no credential
    seen = {}

    def handler(request):
        seen["auth"], seen["url"] = request.headers.get("Authorization"), str(request.url)
        return httpx.Response(200, json={"items": [row("API-1", "Sunfield Whole Wheat Atta 1 kg", "112", brand="Sunfield",
                                                       net_quantity="1", unit="kg", tax_included=None)]})
    monkeypatch.setenv("PRICE_SOURCE_TEST_KEY", "test-key")
    monkeypatch.setattr(price_sources, "TRANSPORT", httpx.MockTransport(handler))
    r = client.post(f"{API}/pricing/sources/{sid}/sync", headers=w.h(w.pm))
    assert r.status_code == 200 and r.json()["accepted"] == 1
    assert seen == {"auth": "Bearer test-key", "url": "https://prices.test.invalid/prices"}
    assert client.post(f"{API}/pricing/sources/{sid}/feed", headers=w.h(w.pm), json={"rows": [row("x", "x atta", 1)]}).status_code == 409
    monkeypatch.setattr(price_sources, "TRANSPORT", httpx.MockTransport(lambda req: httpx.Response(503)))
    assert client.post(f"{API}/pricing/sources/{sid}/sync", headers=w.h(w.pm)).status_code == 502
    client.post(f"{API}/pricing/skus/{w.s1}/match", headers=w.h(w.pm))
    confirm_all(client, w, w.s1)
    offer = compare(client, w, w.s1)["offers"][0]
    assert offer["price_incl_tax"] == "112.00" and offer["comparable"]                     # source-level tax basis applied


# --- regional ----------------------------------------------------------------------------------------------------------------------

@pytest.fixture
def rg(pr, client, db):
    """Banana chips originating in Kerala, stocked only at a Kochi warehouse (weight 0.25 kg)."""
    w = pr
    w.kl = Region(org_id=w.org.id, code="KL", name="Kerala", country="IN", state="Kerala")
    db.add(w.kl)
    db.flush()
    w.kochi = Location(org_id=w.org.id, region_id=w.kl.id, type=LocationType.WAREHOUSE, code="KOCHI-WH", name="Kochi Godown", city="Kochi")
    db.add(w.kochi)
    db.commit()
    cat = client.get(f"{API}/categories", headers=w.h(w.super)).json()[0]["id"]
    p = client.post(f"{API}/products", headers=w.h(w.super), json={"category_id": cat, "name": "Banana Chips", "skus": [
        {"code": "BC1", "price": "50", "weight_kg": "0.25"}]}).json()
    db.execute(update(Product).where(Product.id == p["id"]).values(status="ACTIVE"))
    db.commit()
    w.chips = p["id"]
    w.bc1 = client.get(f"{API}/skus?product_id={p['id']}", headers=w.h(w.super)).json()[0]["id"]
    assert client.post(f"{API}/inventory/receipts", headers=w.h(w.super, "kochi-seed-0001"),
                       json={"location_id": w.kochi.id, "sku_id": w.bc1, "quantity": 20}).status_code == 201
    r = client.put(f"{API}/regional/products/{w.chips}/origin", headers=w.h(w.pm), json={
        "region_code": "kerala", "locality": "Kozhikode", "specialty": "Coconut-oil fried nendran chips", "is_regional_brand": True,
        "primary_language": "ml", "localized": {"ml": {"name": "ഏത്തക്കായ ചിപ്സ്"}, "en": {"name": "Banana Chips"}}})
    assert r.status_code == 200, r.text
    return w


def test_origin_metadata_collections_and_discovery(client, rg, db):
    w = rg
    assert client.put(f"{API}/regional/products/{w.chips}/origin", headers=w.h(w.pm), json={"region_code": "Atlantis"}).status_code == 422
    assert client.put(f"{API}/regional/products/{w.chips}/origin", headers=w.h(w.pm),
                      json={"region_code": "IN-KL", "localized": {"xx": {"name": "x"}}}).status_code == 422
    assert client.put(f"{API}/regional/products/{w.chips}/origin", headers=w.h(w.br_admin), json={"region_code": "IN-KL"}).status_code == 403
    assert client.put(f"{API}/regional/products/{w.chips}/origin", headers=w.h(w.other_super), json={"region_code": "IN-KL"}).status_code == 404
    assert client.get(f"{SHOP}/regions").json() == [{"region_code": "IN-KL", "region_name": "Kerala", "product_count": 1}]
    assert len(client.get(f"{SHOP}/regions?all=true").json()) == 36
    found = client.get(f"{SHOP}/regional-products?region=KL&lang=ml").json()
    assert [p["name"] for p in found] == ["Banana Chips"] and found[0]["origin"]["localized"]["name"] == "ഏത്തക്കായ ചിപ്സ്"
    assert client.get(f"{SHOP}/regional-products?region=Gujarat").json() == []
    assert client.get(f"{SHOP}/regional-products?region=Narnia").status_code == 422
    assert [p["name"] for p in client.get(f"{SHOP}/regional-products?q=ചിപ്സ്").json()] == ["Banana Chips"]   # localized search
    assert client.get(f"{API}/shop/OTHER/regional-products").json() == []                                          # tenant
    o = client.get(f"{SHOP}/products/{w.chips}/origin?lang=en").json()
    assert o["origin"]["region_name"] == "Kerala" and o["origin"]["locality"] == "Kozhikode"
    r = client.post(f"{API}/regional/collections", headers=w.h(w.pm), json={"region_code": "IN-KL", "slug": "kerala-snacks",
                                                                          "name": "Kerala snacks", "product_ids": [w.chips]})
    assert r.status_code == 201
    atta = db.get(Sku, w.s1).product_id
    assert client.post(f"{API}/regional/collections/{r.json()['id']}/items", headers=w.h(w.pm), json={"product_id": atta}).status_code == 409
    assert [p["name"] for p in client.get(f"{SHOP}/regional-products?collection=kerala-snacks").json()] == ["Banana Chips"]
    assert client.get(f"{SHOP}/regional-collections?region=Kerala").json()[0]["slug"] == "kerala-snacks"


def test_fulfillment_origin_lanes_restrictions_and_unsupported_regions(client, rg, db):
    w = rg
    url = f"{SHOP}/skus/{w.bc1}/delivery-options"
    # Hyderabad customer: the local branch serves the PIN but has no chips; no lane yet -> nothing to promise
    d = client.get(f"{url}?postal_code=500001").json()
    assert d["status"] == "out_of_stock" and d["destination_region_code"] == "IN-TG" and not any(o["orderable_online"] for o in d["options"])
    lane = client.post(f"{API}/regional/lanes", headers=w.h(w.super), json={"origin_location_id": w.kochi.id, "destination_region_code": "Telangana",
                                                                        "base_fee": "60", "per_kg_fee": "20", "eta_min_days": 3, "eta_max_days": 5})
    assert lane.status_code == 201
    assert client.post(f"{API}/regional/lanes", headers=w.h(w.pm), json={"origin_location_id": w.kochi.id, "destination_region_code": "IN-KA",
                                                                       "base_fee": "1", "eta_min_days": 1, "eta_max_days": 2}).status_code == 403
    d = client.get(f"{url}?postal_code=500001").json()
    cross = d["selected_origin"]
    assert d["status"] == "quote_only" and cross["kind"] == "cross_region" and cross["fee"] == "80.00"     # 60 + 20 x ceil(0.25 kg)
    assert cross["orderable_online"] is False and "not yet available at checkout" in cross["note"] and cross["eta_days"] == [3, 5]
    assert client.get(f"{url}?postal_code=500001&quantity=30").json()["status"] == "out_of_stock"                # only 20 at Kochi
    # a perishable restriction into Telangana blocks the lane, with the reason
    r = client.post(f"{API}/regional/restrictions", headers=w.h(w.super), json={"product_id": w.chips, "destination_region_code": "IN-TG",
                                                                              "reason": "Test restriction: shelf life too short for transit"})
    assert r.status_code == 201
    d = client.get(f"{url}?postal_code=500001").json()
    assert d["status"] == "out_of_stock" and d["restricted"][0]["reason"].startswith("Test restriction")
    # a region with no branch and no lane is unsupported, never implied as served
    d = client.get(f"{url}?postal_code=110001&region=Delhi").json()
    assert d["status"] == "not_available_in_your_area" and d["options"] == [] and d["selected_origin"] is None
    assert client.get(f"{url}?postal_code=110001&region=Wakanda").status_code == 422
    # stock arrives at the Hyderabad branch: local delivery is selected and orderable
    assert client.post(f"{API}/inventory/receipts", headers=w.h(w.super, "hyd-chips-0001"),
                       json={"location_id": w.hyd_branch.id, "sku_id": w.bc1, "quantity": 5}).status_code == 201
    d = client.get(f"{url}?postal_code=500001").json()
    assert d["status"] == "deliverable" and d["selected_origin"]["kind"] == "local_delivery" and d["selected_origin"]["fee"] == "40.00"
    found = client.get(f"{SHOP}/regional-products?region=IN-KL&location_id={w.hyd_branch.id}&postal_code=500001").json()
    assert found[0]["delivery_to_you"] == {"status": "deliverable", "orderable_online": True}
    assert client.get(f"{API}/regional/lanes", headers=w.h(w.other_super)).json() == []
