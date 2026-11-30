def test_location_scoping(client, world):
    codes = lambda u: {loc["code"] for loc in client.get("/api/v1/locations", headers=world.h(u)).json()}  # noqa: E731
    assert codes(world.super) == {"HYD-WH1", "BLR-WH1"}
    assert codes(world.hyd_admin) == {"HYD-WH1"}
    assert codes(world.blr_wm) == {"BLR-WH1"}
    assert codes(world.other_super) == set()
    # Out-of-scope and cross-org lookups look like "not found".
    assert client.get(f"/api/v1/locations/{world.hyd_wh.id}", headers=world.h(world.blr_wm)).status_code == 404
    assert client.get(f"/api/v1/locations/{world.hyd_wh.id}", headers=world.h(world.other_super)).status_code == 404


def test_create_location_validations(client, world):
    base = {"region_id": world.hyd.id, "type": "warehouse", "code": "HYD-WH2", "name": "G2",
            "city": "Hyderabad", "capacity_unit": "pallet_slots", "capacity_total": 500}
    assert client.post("/api/v1/locations", headers=world.h(world.hyd_admin), json=base).status_code == 201
    assert client.post("/api/v1/locations", headers=world.h(world.hyd_admin), json=base).status_code == 409
    other_region = {**base, "code": "X1", "region_id": world.blr.id}
    assert client.post("/api/v1/locations", headers=world.h(world.hyd_admin), json=other_region).status_code == 422
    bad_thresholds = {**base, "code": "X2", "alert_threshold_pct": 90, "critical_threshold_pct": 80}
    assert client.post("/api/v1/locations", headers=world.h(world.super), json=bad_thresholds).status_code == 422
    half_capacity = {**base, "code": "X3", "capacity_total": None}
    assert client.post("/api/v1/locations", headers=world.h(world.super), json=half_capacity).status_code == 422


def test_only_super_admin_creates_regions(client, world):
    body = {"code": "CHN", "name": "Chennai", "country": "IN"}
    assert client.post("/api/v1/regions", headers=world.h(world.hyd_admin), json=body).status_code == 403
    assert client.post("/api/v1/regions", headers=world.h(world.super), json=body).status_code == 201


def test_catalog_flow_and_org_isolation(client, world):
    h = world.h(world.pm)
    cat = client.post("/api/v1/categories", headers=h, json={"name": "Groceries", "slug": "groceries"}).json()
    sub = client.post("/api/v1/categories", headers=h,
                      json={"name": "Rice", "slug": "rice", "parent_id": cat["id"]})
    assert sub.status_code == 201
    p = client.post("/api/v1/products", headers=h, json={
        "category_id": sub.json()["id"], "name": "Basmati 5kg", "tax_rate_pct": "5",
        "skus": [{"code": "RICE-5KG", "barcode": "8901234567890", "price": "499.00"}]})
    assert p.status_code == 201
    found = client.get("/api/v1/skus?barcode=8901234567890", headers=h).json()
    assert [s["code"] for s in found] == ["RICE-5KG"]
    dup = client.post(f"/api/v1/products/{p.json()['id']}/skus", headers=h,
                      json={"code": "RICE-5KG", "price": "1"})
    assert dup.status_code == 409
    other = world.h(world.other_super)
    assert client.get(f"/api/v1/products/{p.json()['id']}", headers=other).status_code == 404
    assert client.post("/api/v1/products", headers=other,
                       json={"category_id": cat["id"], "name": "Steal"}).status_code == 404
