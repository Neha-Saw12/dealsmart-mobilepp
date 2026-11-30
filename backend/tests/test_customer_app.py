"""Phase 8A: customer-app API checks (sorting, visibility, ownership, org separation, serviceability)."""
from decimal import Decimal

from sqlalchemy import update

from app.models import Product, Sku

from .test_commerce import API, H, customer, fill_cart, reset_auth_limiter, shop  # noqa: F401
from .test_transfers import env  # noqa: F401


def test_shop_sorting_and_visibility(client, shop, db):
    w = shop
    base = db.get(Product, db.get(Sku, w.s2).product_id)
    second = Product(org_id=base.org_id, category_id=base.category_id, name="Zz Second product", status="ACTIVE", tax_rate_pct=Decimal(5))
    db.add(second)
    db.flush()
    db.execute(update(Sku).where(Sku.id == w.s2).values(price=Decimal("9.00"), product_id=second.id))
    db.commit()
    names = lambda sort: [p["id"] for p in client.get(f"{API}/shop/DM/products", params={"sort": sort}).json()]  # noqa: E731
    low, high = names("price_low"), names("price_high")
    assert low == list(reversed(high)) and len(low) >= 2
    assert client.get(f"{API}/shop/DM/products", params={"sort": "popular"}).status_code == 422   # no invented popularity
    assert sorted(names("newest")) == sorted(names("name"))
    # draft products are never visible to customers
    db.execute(update(Product).values(status="DRAFT"))
    db.commit()
    assert client.get(f"{API}/shop/DM/products").json() == []


def test_customer_ownership_org_separation_and_serviceability(client, shop, db):
    w = shop
    other = customer(client, "zara@example.com", org="OTHER")
    assert client.get(f"{API}/shop/OTHER/products").json() == []                          # org catalogs are separate
    assert client.put(f"{API}/customer/cart/location", headers=H(other), json={"location_id": w.hyd_branch.id}).status_code == 422
    assert client.get(f"{API}/customer/addresses", headers=H(w.c1)).json() == []
    a = client.post(f"{API}/customer/addresses", headers=H(w.c1), json={"label": "Home", "recipient_name": "Asha", "phone": "+91 90000 00000",
                                                                       "line1": "1 MG Road", "city": "Hyderabad", "state": "Telangana",
                                                                       "postal_code": "500001"}).json()
    assert client.put(f"{API}/customer/addresses/{a['id']}", headers=H(w.c2), json={**{k: a[k] for k in ("label", "recipient_name", "phone",
                      "line1", "city", "state", "postal_code")}}).status_code == 404       # another customer's address
    assert client.get(f"{API}/customer/me", headers=w.h(w.super)).status_code == 401       # staff token is not a customer
    r = client.patch(f"{API}/customer/me", headers=H(w.c1), json={"full_name": "Asha K", "role": "super_admin"})
    assert r.status_code == 200 and "role" not in r.json()
    assert client.get(f"{API}/shop/DM/products", params={"location_id": w.blr_wh.id}).status_code == 422   # not a selling store
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    assert client.get(f"{API}/customer/cart", headers=H(w.c1)).json()["estimate"]["currency"] == "INR"
