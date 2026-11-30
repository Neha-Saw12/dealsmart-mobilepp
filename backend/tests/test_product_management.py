"""Product management: categories, product editing / visibility, images, SKU pricing, bulk imports. Real PostgreSQL."""
import base64
import io
import threading
from datetime import timedelta
from decimal import Decimal

import pytest
from PIL import Image
from sqlalchemy import func, select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import OrderItem, Order, Sku, SkuPriceChange
from app.models.common import utcnow
from app.services import catalog, media, outbox
from app.services.exports import _write_xlsx

from .test_commerce import H, place, reset_auth_limiter, shop, fill_cart  # noqa: F401
from .test_transfers import env  # noqa: F401

API = "/api/v1"


@pytest.fixture(autouse=True)
def tmp_media(tmp_path):
    media.set_storage(media.LocalMediaStorage(str(tmp_path / "media")))
    yield
    media.set_storage(None)


def png(w=64, h=48, color=(30, 120, 200)) -> str:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def drain():
    return outbox.run_until_idle(SessionLocal)


# --- categories -----------------------------------------------------------------------------------------------------

def test_category_editing_hierarchy_ordering_activation_and_delete_policy(client, env, db):
    w = env
    h = w.h(w.super)
    mk = lambda name, parent=None: client.post(f"{API}/categories", headers=h, json={"name": name, "slug": name.lower(), "parent_id": parent}).json()  # noqa: E731
    a = mk("Grocery")
    b = mk("Staples", a["id"])
    c = mk("Rice", b["id"])
    assert client.patch(f"{API}/categories/{a['id']}", headers=h, json={"parent_id": c["id"]}).status_code == 422   # cycle
    assert client.patch(f"{API}/categories/{a['id']}", headers=h, json={"parent_id": a["id"]}).status_code == 422   # self
    assert client.patch(f"{API}/categories/{c['id']}", headers=h, json={"slug": "staples"}).status_code == 409
    r = client.patch(f"{API}/categories/{c['id']}", headers=h, json={"name": "Rice & Grains", "parent_id": a["id"], "sort_order": 5})
    assert r.status_code == 200 and r.json()["parent_id"] == a["id"] and r.json()["sort_order"] == 5
    food = next(x for x in client.get(f"{API}/categories", headers=h).json() if x["slug"] == "food")
    assert client.delete(f"{API}/categories/{food['id']}", headers=h).status_code == 409          # has products
    assert client.delete(f"{API}/categories/{a['id']}", headers=h).status_code == 409             # has subcategories
    assert client.delete(f"{API}/categories/{b['id']}", headers=h).status_code == 204             # empty
    assert client.patch(f"{API}/categories/{c['id']}", headers=w.h(w.hyd_wm), json={"name": "x"}).status_code == 403
    assert client.patch(f"{API}/categories/{c['id']}", headers=w.h(w.other_super), json={"name": "x"}).status_code == 404
    up = client.put(f"{API}/categories/{c['id']}/image", headers=h, json={"data_base64": png()})
    assert up.status_code == 200 and up.json()["image_url"].endswith(f"/categories/{c['id']}/image")
    assert client.get(up.json()["image_url"].replace("/api/v1", API), headers=h).headers["content-type"] == "image/webp"
    hist = client.get(f"{API}/audit-events", headers=h, params={"entity_type": "category"}).json()
    assert any(e["action"] == "category.update" and e["data"]["before"]["name"] == "Rice" for e in hist)


# --- products, visibility, images ----------------------------------------------------------------------------------

def test_product_editing_visibility_and_images(client, shop, db):
    w = shop
    h = w.h(w.super)
    pid = db.get(Sku, w.s1).product_id
    shop_ids = lambda: [p["id"] for p in client.get(f"{API}/shop/DM/products").json()]  # noqa: E731
    assert pid in shop_ids()
    r = client.patch(f"{API}/products/{pid}", headers=h, json={"name": "Chakki Atta", "description": "Stone-ground", "tax_rate_pct": "12"})
    assert r.status_code == 200 and r.json()["name"] == "Chakki Atta"
    assert client.patch(f"{API}/products/{pid}", headers=h, json={"is_visible": False}).json()["is_visible"] is False
    assert pid not in shop_ids() and client.get(f"{API}/shop/DM/products/{pid}").status_code == 404
    client.patch(f"{API}/products/{pid}", headers=h, json={"is_visible": True})
    empty = client.post(f"{API}/products", headers=h, json={"category_id": client.get(f"{API}/categories", headers=h).json()[0]["id"], "name": "Empty"}).json()
    assert client.patch(f"{API}/products/{empty['id']}", headers=h, json={"status": "active"}).status_code == 422   # no SKUs
    # images: validated, re-encoded, primary handling, staff + public access rules
    first = client.post(f"{API}/products/{pid}/images", headers=h, json={"data_base64": png(2400, 1200), "alt_text": "Front"})
    assert first.status_code == 201 and first.json()["is_primary"] and first.json()["width"] == settings.image_max_side
    second = client.post(f"{API}/products/{pid}/images", headers=h, json={"data_base64": png(color=(250, 170, 40))}).json()
    assert second["is_primary"] is False
    blob = client.get(first.json()["thumb_url"].replace("/api/v1", API), headers=h)
    assert blob.status_code == 200 and blob.content[:4] == b"RIFF" and blob.content[8:12] == b"WEBP"
    assert client.patch(f"{API}/products/{pid}/images/{second['id']}", headers=h, json={"is_primary": True}).json()["is_primary"]
    imgs = client.get(f"{API}/products/{pid}/images", headers=h).json()
    assert [i["is_primary"] for i in imgs] == [True, False] and imgs[0]["id"] == second["id"]
    shop_p = client.get(f"{API}/shop/DM/products/{pid}").json()
    assert len(shop_p["images"]) == 2 and shop_p["primary_image_url"].startswith("/api/v1/media/")
    assert {"id", "name", "skus", "category_id", "tax_rate_pct"} <= set(shop_p)                    # Phase 8A contract intact
    assert "on_hand" not in str(shop_p) and "reserved" not in str(shop_p)
    public = client.get(shop_p["primary_image_url"].replace("/api/v1", API))
    assert public.status_code == 200 and public.headers["cache-control"].startswith("public")
    client.patch(f"{API}/products/{pid}", headers=h, json={"status": "draft"})
    assert client.get(shop_p["primary_image_url"].replace("/api/v1", API)).status_code == 404       # hidden product: no public image
    assert client.get(first.json()["url"].replace("/api/v1", API), headers=w.h(w.other_super)).status_code == 404
    rep = client.put(f"{API}/products/{pid}/images/{second['id']}", headers=h, json={"data_base64": png(color=(0, 0, 0))})
    assert rep.status_code == 200 and rep.json()["is_primary"]
    assert client.delete(f"{API}/products/{pid}/images/{second['id']}", headers=h).status_code == 204
    assert client.get(f"{API}/products/{pid}/images", headers=h).json()[0]["is_primary"]            # next image promoted
    assert client.get(f"{API}/products/{pid}", headers=h).json()["primary_image_url"] is not None


def test_image_upload_validation(client, env, db, monkeypatch):
    w = env
    h = w.h(w.super)
    pid = db.get(Sku, w.s1).product_id
    bad = {
        "text as png": b64(b"\x89PNG\r\n\x1a\n" + b"not really an image"),
        "gif": b64(b"GIF89a" + b"\x00" * 50),
        "svg": b64(b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"),
        "polyglot jpeg header": b64(b"\xff\xd8\xff" + b"<?php echo 1; ?>" * 10),
    }
    for name, data in bad.items():
        r = client.post(f"{API}/products/{pid}/images", headers=h, json={"data_base64": data})
        assert r.status_code == 422, name
    assert client.post(f"{API}/products/{pid}/images", headers=h, json={"data_base64": "!!!not-base64!!!"}).status_code == 422
    monkeypatch.setattr(settings, "max_image_pixels", 1000)
    assert "too large" in client.post(f"{API}/products/{pid}/images", headers=h, json={"data_base64": png(100, 100)}).json()["detail"]
    monkeypatch.setattr(settings, "max_image_pixels", 40_000_000)
    monkeypatch.setattr(settings, "max_image_bytes", 50)
    assert client.post(f"{API}/products/{pid}/images", headers=h, json={"data_base64": png()}).status_code == 422
    assert client.post(f"{API}/products/{pid}/images", headers=w.h(w.hyd_wm), json={"data_base64": png()}).status_code == 403


# --- pricing ---------------------------------------------------------------------------------------------------------

def test_price_changes_history_schedule_and_historical_integrity(client, shop, db):
    w = shop
    h = w.h(w.super)
    fill_cart(client, w, w.c1, [(w.s1, 2)])
    order = place(client, w.c1).json()
    before_total, before_unit = order["grand_total"], order["items"][0]["unit_price"]
    assert client.post(f"{API}/skus/{w.s1}/price", headers=h, json={"price": "5.00", "currency": "USD"}).status_code == 422
    assert client.post(f"{API}/skus/{w.s1}/price", headers=h, json={"price": "5.005", "currency": "INR"}).status_code == 422
    r = client.post(f"{API}/skus/{w.s1}/price", headers=h, json={"price": "99.00", "currency": "INR", "reason": "Supplier increase"})
    assert r.status_code == 201 and r.json()["status"] == "applied" and r.json()["old_price"] == "1.00"
    assert client.get(f"{API}/skus?code=A1", headers=h).json()[0]["price"] == "99.00"
    db.expire_all()
    o = db.get(Order, order["id"])
    item = db.scalar(select(OrderItem).where(OrderItem.order_id == o.id))
    assert (str(o.grand_total), str(item.unit_price)) == (before_total, before_unit)               # snapshots untouched
    future = (utcnow() + timedelta(days=2)).isoformat()
    sched = client.post(f"{API}/skus/{w.s1}/price", headers=h, json={"price": "80.00", "currency": "INR", "effective_from": future}).json()
    assert sched["status"] == "pending" and client.get(f"{API}/skus?code=A1", headers=h).json()[0]["price"] == "99.00"
    with SessionLocal() as s:
        assert catalog.apply_due_price_changes(s) == 0
        assert catalog.apply_due_price_changes(s, now=utcnow() + timedelta(days=3)) == 1
        s.commit()
    assert client.get(f"{API}/skus?code=A1", headers=h).json()[0]["price"] == "80.00"
    again = client.post(f"{API}/skus/{w.s1}/price", headers=h, json={"price": "70.00", "currency": "INR", "effective_from": future}).json()
    assert client.post(f"{API}/price-changes/{again['id']}/cancel", headers=h).json()["status"] == "cancelled"
    assert client.post(f"{API}/price-changes/{sched['id']}/cancel", headers=h).status_code == 409
    hist = client.get(f"{API}/skus/{w.s1}/price-history", headers=h).json()
    assert [x["status"] for x in hist][:3] == ["cancelled", "applied", "applied"] and hist[-1]["reason"] == "Initial price"
    assert client.post(f"{API}/skus/{w.s1}/price", headers=w.h(w.other_super), json={"price": "1", "currency": "INR"}).status_code == 404
    assert client.post(f"{API}/skus/{w.s1}/price", headers=w.h(w.hyd_wm), json={"price": "1", "currency": "INR"}).status_code == 403
    r = client.patch(f"{API}/skus/{w.s2}", headers=h, json={"barcode": "8901234567890", "attributes": {"size": "10 kg"}})
    assert r.status_code == 200
    assert client.patch(f"{API}/skus/{w.s1}", headers=h, json={"barcode": "8901234567890"}).status_code == 409


# --- bulk import -------------------------------------------------------------------------------------------------------

HEADER = "sku_code,product_name,category_slug,price,currency,barcode,tax_rate_pct,status,attributes,weight_kg\n"


def upload(client, h, text: str | bytes, name="products.csv"):
    data = text.encode() if isinstance(text, str) else text
    return client.post(f"{API}/catalog/imports", headers=h, json={"file_name": name, "data_base64": b64(data)})


def test_import_validation_preview_errors_and_malicious_files(client, env, db):
    w = env
    h = w.h(w.super)
    csv_text = HEADER + "\n".join([
        "RICE-5,Basmati Rice,food,640.00,INR,8901000000011,5,active,size=5 kg,5",
        "RICE-5,Basmati Rice,food,640.00,INR,,5,active,,",                 # duplicate code in file
        "OIL-1,Sunflower Oil,nope,120,INR,,5,draft,,",                       # unknown category
        "OIL-2,Sunflower Oil,food,12.345,INR,,5,draft,,",                    # 3 decimals
        "OIL-3,Sunflower Oil,food,120,USD,,5,draft,,",                       # currency
        "OIL-4,=HYPERLINK(\"http://x\"),food,120,INR,,5,draft,,",           # formula injection
        "OIL-5,Oil,food,120,INR,,150,draft,,-1",                             # tax and weight
        "A1,Atta,food,2.00,INR,,0,active,,",                                 # exists (update candidate)
    ])
    r = upload(client, h, csv_text)
    assert r.status_code == 201, r.text
    j = r.json()
    assert (j["status"], j["total_rows"], j["valid_rows"]) == ("validated", 8, 2)
    fields = {(e["row"], e["field"]) for e in j["errors"]}
    assert {(3, "sku_code"), (4, "category_slug"), (5, "price"), (6, "currency"), (7, "product_name"), (8, "tax_rate_pct"), (8, "weight_kg")} <= fields
    assert next(p for p in j["preview"] if p["sku_code"] == "A1")["exists"] is True
    assert upload(client, h, "foo,bar\n1,2\n").status_code == 422                                     # structure
    assert upload(client, h, b"\x00\x01\x02binary").status_code == 422
    assert upload(client, h, b"PK\x03\x04garbage", "x.xlsx").status_code == 422
    assert upload(client, h, "not,a,zip", "evil.xlsm").status_code == 422
    assert upload(client, h, HEADER, "empty.csv").json()["total_rows"] == 0
    assert upload(client, w.h(w.hyd_wm), csv_text).status_code == 403


def test_import_create_update_idempotent_xlsx_and_no_duplicates(client, env, db, tmp_path):
    w = env
    h = w.h(w.super)
    text = HEADER + "RICE-5,Basmati Rice,food,640.00,INR,8901000000011,5,active,size=5 kg,5\nRICE-10,Basmati Rice,food,1220,INR,,5,active,size=10 kg,10\n"
    j = upload(client, h, text).json()
    assert client.post(f"{API}/catalog/imports/{j['id']}/confirm", headers=h, json={"mode": "update"}).status_code == 422   # overwrite not confirmed
    c = client.post(f"{API}/catalog/imports/{j['id']}/confirm", headers=h, json={"mode": "create"})
    assert c.status_code == 200 and c.json()["status"] == "queued"
    assert client.post(f"{API}/catalog/imports/{j['id']}/confirm", headers=h, json={"mode": "create"}).json()["status"] == "queued"   # idempotent
    drain()
    done = client.get(f"{API}/catalog/imports/{j['id']}", headers=h).json()
    assert done["status"] == "done" and done["result"]["created"] == 2 and done["result"]["failed"] == []
    rice = client.get(f"{API}/products", headers=h, params={"q": "Basmati"}).json()
    assert len(rice) == 1                                                                              # two SKUs, one product
    # the same file again: flagged, and create mode never duplicates or overwrites
    again = upload(client, h, text).json()
    assert again["result"]["previously_imported"] == 1
    client.post(f"{API}/catalog/imports/{again['id']}/confirm", headers=h, json={"mode": "create"})
    drain()
    res = client.get(f"{API}/catalog/imports/{again['id']}", headers=h).json()["result"]
    assert res["created"] == 0 and len(res["failed"]) == 2
    assert db.scalar(select(func.count(Sku.id)).where(Sku.code.in_(["RICE-5", "RICE-10"]))) == 2
    # update via XLSX (authorized overwrite): price goes through price history with source=import
    path = tmp_path / "u.xlsx"
    _write_xlsx(path, HEADER.strip().split(","), [["RICE-5", "Basmati Rice Premium", "food", "700.00", "INR", "8901000000011", "5", "active", "", ""]])
    up = upload(client, h, path.read_bytes(), "update.xlsx").json()
    assert up["file_format"] == "xlsx" and up["valid_rows"] == 1
    client.post(f"{API}/catalog/imports/{up['id']}/confirm", headers=h, json={"mode": "update", "allow_overwrite": True})
    drain()
    assert client.get(f"{API}/catalog/imports/{up['id']}", headers=h).json()["result"]["updated"] == 1
    sku = client.get(f"{API}/skus?code=RICE-5", headers=h).json()[0]
    assert sku["price"] == "700.00"
    hist = client.get(f"{API}/skus/{sku['id']}/price-history", headers=h).json()
    assert hist[0]["source"] == "import" and hist[0]["old_price"] == "640.00"
    assert client.get(f"{API}/catalog/imports/{up['id']}", headers=w.h(w.other_super)).status_code == 404


def test_concurrent_imports_never_duplicate(client, env, db):
    w = env
    h = w.h(w.super)
    text = HEADER + "TEA-250,Masala Tea,food,180,INR,,5,active,,\n"
    jobs = [upload(client, h, text).json()["id"] for _ in range(2)]
    for jid in jobs:
        client.post(f"{API}/catalog/imports/{jid}/confirm", headers=h, json={"mode": "upsert", "allow_overwrite": True})
    ts = [threading.Thread(target=drain) for _ in range(3)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    drain()
    assert db.scalar(select(func.count(Sku.id)).where(Sku.code == "TEA-250")) == 1
    results = [client.get(f"{API}/catalog/imports/{j}", headers=h).json()["result"] for j in jobs]
    assert sorted((r["created"], r["updated"]) for r in results) == [(0, 1), (1, 0)]
    assert db.scalar(select(func.count(SkuPriceChange.id)).join(Sku).where(Sku.code == "TEA-250")) == 1   # same price: no change row
