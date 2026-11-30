from app.core.permissions import Role


def test_login_and_me(client, world):
    r = client.post("/api/v1/auth/login", json={
        "org_code": "DM", "email": world.hyd_wm.email, "password": "password-123"})
    assert r.status_code == 200
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert me.json()["role"] == "warehouse_manager"
    assert "inventory:receive" in me.json()["permissions"]
    assert me.json()["organization"] == {"id": world.org.id, "code": "DM", "name": "DealsMart"}


def test_login_wrong_password_and_wrong_org(client, world):
    assert client.post("/api/v1/auth/login", json={
        "org_code": "DM", "email": world.hyd_wm.email, "password": "nope-nope-nope"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={
        "org_code": "OTHER", "email": world.hyd_wm.email, "password": "password-123"}).status_code == 401


def test_unauthenticated_and_bad_token(client, world):
    assert client.get("/api/v1/locations").status_code == 401
    assert client.get("/api/v1/locations", headers={"Authorization": "Bearer junk"}).status_code == 401


def test_deactivated_user_rejected(client, world, db):
    world.hyd_wm.is_active = False
    db.commit()
    assert client.get("/api/v1/locations", headers=world.h(world.hyd_wm)).status_code == 401


def test_permission_denied(client, world):
    r = client.post("/api/v1/categories", headers=world.h(world.hyd_wm), json={"name": "X", "slug": "x"})
    assert r.status_code == 403


def test_regional_admin_cannot_create_super_admin(client, world):
    r = client.post("/api/v1/users", headers=world.h(world.hyd_admin), json={
        "email": "x@example.com", "full_name": "X", "password": "password-123",
        "role": Role.SUPER_ADMIN})
    assert r.status_code == 403


def test_regional_admin_cannot_assign_out_of_region_location(client, world):
    r = client.post("/api/v1/users", headers=world.h(world.hyd_admin), json={
        "email": "x@example.com", "full_name": "X", "password": "password-123",
        "role": "warehouse_manager", "location_ids": [world.blr_wh.id]})
    assert r.status_code == 422


def test_regional_admin_creates_in_region_user_and_sees_only_region_users(client, world):
    r = client.post("/api/v1/users", headers=world.h(world.hyd_admin), json={
        "email": "New@Example.com", "full_name": "New", "password": "password-123",
        "role": "branch_admin", "location_ids": [world.hyd_wh.id]})
    assert r.status_code == 201 and r.json()["email"] == "new@example.com"
    emails = {u["email"] for u in client.get("/api/v1/users", headers=world.h(world.hyd_admin)).json()}
    assert "new@example.com" in emails and world.hyd_wm.email in emails
    assert world.blr_wm.email not in emails and world.super.email not in emails


def test_duplicate_email_conflict(client, world):
    body = {"email": world.hyd_wm.email, "full_name": "Dup", "password": "password-123",
            "role": "warehouse_manager", "location_ids": [world.hyd_wh.id]}
    assert client.post("/api/v1/users", headers=world.h(world.super), json=body).status_code == 409


def test_user_creation_is_audited(client, world):
    client.post("/api/v1/users", headers=world.h(world.super), json={
        "email": "a@example.com", "full_name": "A", "password": "password-123",
        "role": "driver", "location_ids": [world.hyd_wh.id]})
    events = client.get("/api/v1/audit-events?action=user.create", headers=world.h(world.super)).json()
    assert len(events) == 1 and events[0]["actor_id"] == world.super.id
