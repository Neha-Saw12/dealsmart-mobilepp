"""Users & roles management: editing, role changes, reassignment, activation, session invalidation, history."""
from app.core.permissions import Role
from app.core.security import create_access_token
from app.models import User

API = "/api/v1"


def tok(db, user):
    db.expire_all()
    u = db.get(User, user.id)
    return {"Authorization": f"Bearer {create_access_token(u.id, u.org_id, u.token_version, amr=("pwd", "otp", "mfa"))}"}


def test_detail_filters_and_org_isolation(client, world, db):
    w = world
    r = client.get(f"{API}/users/{w.hyd_wm.id}", headers=w.h(w.super))
    assert r.status_code == 200 and r.json()["location_ids"] == [w.hyd_wh.id] and r.json()["created_at"]
    rows = client.get(f"{API}/users", headers=w.h(w.super), params={"role": "warehouse_manager"}).json()
    assert {u["id"] for u in rows} == {w.hyd_wm.id, w.blr_wm.id}
    assert [u["id"] for u in client.get(f"{API}/users", headers=w.h(w.super), params={"q": w.pm.email[:8]}).json()] == [w.pm.id]
    assert client.get(f"{API}/users/{w.hyd_wm.id}", headers=w.h(w.other_super)).status_code == 404
    assert client.get(f"{API}/users/{w.blr_wm.id}", headers=w.h(w.hyd_admin)).status_code == 404          # outside region
    assert client.get(f"{API}/users/{w.hyd_wm.id}/history", headers=w.h(w.hyd_wm)).status_code == 403     # no users:read


def test_role_change_revokes_sessions_and_is_audited(client, world, db):
    w = world
    old = w.h(w.hyd_wm)
    assert client.get(f"{API}/auth/me", headers=old).status_code == 200
    r = client.put(f"{API}/users/{w.hyd_wm.id}/role", headers=w.h(w.super),
                   json={"role": "logistics_manager", "location_ids": [w.hyd_wh.id], "reason": "Moved to fleet team"})
    assert r.status_code == 200 and r.json()["role"] == "logistics_manager"
    assert client.get(f"{API}/auth/me", headers=old).status_code == 401                                   # old session dead
    me = client.get(f"{API}/auth/me", headers=tok(db, w.hyd_wm)).json()
    assert me["role"] == "logistics_manager" and "fleet:manage" in me["permissions"]
    hist = client.get(f"{API}/users/{w.hyd_wm.id}/history", headers=w.h(w.super)).json()
    ev = hist[0]
    assert ev["action"] == "user.role_change" and ev["actor_id"] == w.super.id
    assert ev["data"]["before"]["role"] == "warehouse_manager" and ev["data"]["after"]["role"] == "logistics_manager"
    assert ev["data"]["reason"] == "Moved to fleet team"
    assert client.put(f"{API}/users/{w.hyd_wm.id}/role", headers=w.h(w.super), json={"role": "branch_admin"}).status_code == 422


def test_privilege_escalation_and_scope_are_enforced(client, world, db):
    w = world
    a = w.h(w.hyd_admin)
    for role in ("regional_admin", "super_admin"):
        assert client.put(f"{API}/users/{w.hyd_wm.id}/role", headers=a, json={"role": role, "region_ids": [w.hyd.id]}).status_code == 403
    assert client.put(f"{API}/users/{w.hyd_wm.id}/assignments", headers=a, json={"location_ids": [w.blr_wh.id]}).status_code == 422
    peer = w.user(Role.REGIONAL_ADMIN, regions=[w.hyd])
    db.commit()
    assert client.patch(f"{API}/users/{peer.id}", headers=a, json={"is_active": False}).status_code == 403   # same-rank admin
    split = w.user(Role.WAREHOUSE_MANAGER, locations=[w.hyd_wh, w.blr_wh])
    db.commit()
    r = client.put(f"{API}/users/{split.id}/assignments", headers=a, json={"location_ids": [w.hyd_wh.id]})
    assert r.status_code == 403 and "outside your scope" in r.json()["detail"]                               # cannot strip other regions
    assert client.patch(f"{API}/users/{split.id}", headers=a, json={"is_active": False}).status_code == 403
    assert client.put(f"{API}/users/{w.hyd_wm.id}/role", headers=w.h(w.other_super),
                      json={"role": "product_manager", "location_ids": [w.hyd_wh.id]}).status_code == 404      # other org
    assert client.put(f"{API}/users/{w.hyd_wm.id}/role", headers=w.h(w.pm),
                      json={"role": "product_manager", "location_ids": [w.hyd_wh.id]}).status_code == 403      # no users:write
    ok = client.put(f"{API}/users/{w.hyd_wm.id}/role", headers=a, json={"role": "product_manager", "location_ids": [w.hyd_wh.id]})
    assert ok.status_code == 200


def test_self_changes_and_sign_out_everywhere(client, world, db):
    w = world
    s = w.h(w.super)
    assert client.put(f"{API}/users/{w.super.id}/role", headers=s, json={"role": "regional_admin", "region_ids": [w.hyd.id]}).status_code == 422
    assert client.patch(f"{API}/users/{w.super.id}", headers=s, json={"is_active": False}).status_code == 422
    assert client.patch(f"{API}/users/{w.super.id}", headers=s, json={"full_name": "Sana A."}).json()["full_name"] == "Sana A."
    assert client.post(f"{API}/auth/sessions/revoke", headers=s).status_code == 204
    assert client.get(f"{API}/auth/me", headers=s).status_code == 401
    assert client.get(f"{API}/auth/me", headers=tok(db, w.super)).status_code == 200


def test_super_admin_changes_and_last_super_guard(client, world, db):
    w = world
    second = w.user(Role.SUPER_ADMIN)
    db.commit()
    assert client.put(f"{API}/users/{w.super.id}/role", headers=w.h(second),
                      json={"role": "regional_admin", "region_ids": [w.hyd.id]}).status_code == 200
    assert client.get(f"{API}/auth/me", headers=w.h(w.super)).status_code == 401                        # demoted: old token revoked
    r = client.patch(f"{API}/users/{second.id}", headers=tok(db, w.super), json={"is_active": False})
    assert r.status_code == 404                                                                          # super admins are outside a regional admin's scope
    # an acting super admin is always another active super admin, so the API path can never remove the last one;
    # the guard still protects against concurrent / direct changes
    import pytest
    from fastapi import HTTPException

    from app.api.v1.users import _keep_a_super_admin
    with pytest.raises(HTTPException) as e:
        _keep_a_super_admin(db, db.get(User, second.id))
    assert e.value.status_code == 409


def test_deactivation_and_reassignment_end_sessions(client, world, db):
    w = world
    old = w.h(w.hyd_wm)
    assert client.patch(f"{API}/users/{w.hyd_wm.id}", headers=w.h(w.super), json={"is_active": False}).json()["is_active"] is False
    assert client.patch(f"{API}/users/{w.hyd_wm.id}", headers=w.h(w.super), json={"is_active": True}).json()["is_active"] is True
    assert client.get(f"{API}/auth/me", headers=old).status_code == 401                                   # reactivation does not revive old tokens
    assert client.get(f"{API}/auth/me", headers=tok(db, w.hyd_wm)).status_code == 200
    before = tok(db, w.hyd_wm)
    r = client.put(f"{API}/users/{w.hyd_wm.id}/assignments", headers=w.h(w.super), json={"location_ids": [w.blr_wh.id], "reason": "Transfer to BLR"})
    assert r.status_code == 200 and r.json()["location_ids"] == [w.blr_wh.id]
    assert client.get(f"{API}/auth/me", headers=before).status_code == 401
    assert client.get(f"{API}/users/{w.hyd_wm.id}", headers=w.h(w.hyd_admin)).status_code == 404         # left the HYD admin's scope
    actions = [e["action"] for e in client.get(f"{API}/users/{w.hyd_wm.id}/history", headers=w.h(w.super)).json()]
    assert actions[:3] == ["user.reassign", "user.update", "user.update"]
    assert client.post(f"{API}/users/{w.blr_wm.id}/revoke-sessions", headers=w.h(w.super)).status_code == 204
    assert client.get(f"{API}/auth/me", headers=w.h(w.blr_wm)).status_code == 401
    super_list = client.get(f"{API}/users", headers=w.h(w.super), params={"is_active": False}).json()
    assert super_list == []
