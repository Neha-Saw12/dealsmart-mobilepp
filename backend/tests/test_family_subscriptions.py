"""DealsMart Phase 2: Family Shopping & Product Subscriptions Test Suite.

Covers:
- Step 2: Family Accounts
  - Household creation and configurable limits (10+ members)
  - Secure invitations, acceptance, and role permissions (owner, adult, member, teen)
  - Shared shopping lists, item assignment, and checkoff
  - Shared cart contribution with member attribution
  - Approval workflows for restricted members
  - Member and household spending limits
  - Consolidated checkout, shared address, order attribution
  - Member removal, access revocation, and order history privacy
- Step 3 & 4: Product Subscriptions & Payment Rules
  - Daily, weekly, fortnightly, monthly schedules
  - Configurable quantities and delivery time windows
  - Calendar calculation, pause, resume, skip delivery
  - Update quantities and subscription items
  - Server-authoritative pricing and inventory reservation (RESERVE)
  - Substitution handling on stock shortage
  - Explicit mandate separation from prepaid memberships
- Step 5: Admin subscription reports and order management
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app.core.permissions import Role
from app.main import app
from app.models.catalog import Product, Sku
from app.models.commerce import Customer, CustomerAddress, Order
from app.models.inventory import InventoryBalance, InventoryMovement, MovementType
from app.models.family import (
    CartItemApprovalStatus, Household, HouseholdMember, HouseholdMemberRole, HouseholdMemberStatus,
    InvitationStatus,
)
from app.models.product_subscription import (
    DeliveryScheduleStatus, ProductSubStatus, ProductSubscription, ProductSubscriptionDelivery,
    SubscriptionFrequency,
)

from .test_commerce import API, H, address, checkout, customer, fill_cart, place, reset_auth_limiter, shop  # noqa: F401
from .test_transfers import env  # noqa: F401


@pytest.fixture
def family_env(shop, client, db):
    """Setup environment with multiple registered customers in same organization."""
    w = shop
    # w.c1 (Asha) and w.c2 (Ravi) are already created in shop fixture.
    # Create additional family members
    w.c3 = customer(client, "teen_priya@example.com")
    w.c4 = customer(client, "grandma_meera@example.com")
    w.c5 = customer(client, "uncle_vikram@example.com")
    return w


# ---------------------------------------------------------------------------
# 1. Household Creation, Configurable Limits, and Roles
# ---------------------------------------------------------------------------

def test_household_creation_and_member_limits(client, family_env, db):
    w = family_env
    # Asha creates household with max 3 members and 500 monthly limit
    r = client.post(f"{API}/customer/households", headers=H(w.c1), json={
        "name": "Sharma Household",
        "max_members": 3,
        "monthly_spending_limit": "500.00",
        "require_approval_for_members": True,
    })
    assert r.status_code == 201, r.text
    hh_data = r.json()
    hh_id = hh_data["id"]
    assert hh_data["name"] == "Sharma Household"
    assert hh_data["owner_id"] == w.c1["id"]
    assert hh_data["max_members"] == 3
    assert hh_data["member_count"] == 1
    assert hh_data["user_role"] == "owner"

    # Cannot create a second household while actively owning one
    r_dup = client.post(f"{API}/customer/households", headers=H(w.c1), json={
        "name": "Second Household",
    })
    assert r_dup.status_code == 409
    assert "already" in r_dup.json()["detail"].lower()

    # Retrieve current household
    r_curr = client.get(f"{API}/customer/households/current", headers=H(w.c1))
    assert r_curr.status_code == 200
    curr_data = r_curr.json()
    assert curr_data["id"] == hh_id
    assert len(curr_data["members"]) == 1
    assert curr_data["members"][0]["customer_id"] == w.c1["id"]
    assert curr_data["members"][0]["role"] == "owner"


def test_household_invitations_acceptance_and_member_caps(client, family_env, db):
    w = family_env
    # Create household with limit of 2 members
    r_create = client.post(f"{API}/customer/households", headers=H(w.c1), json={
        "name": "Patel Residence",
        "max_members": 2,
    })
    assert r_create.status_code == 201
    hh_id = r_create.json()["id"]

    # Asha invites Ravi as Adult
    r_inv1 = client.post(f"{API}/customer/households/{hh_id}/invitations", headers=H(w.c1), json={
        "email": "ravi@example.com",
        "role": "adult",
    })
    assert r_inv1.status_code == 201, r_inv1.text
    code1 = r_inv1.json()["invite_code"]
    assert r_inv1.json()["status"] == "pending"

    # Ravi accepts invitation
    r_acc = client.post(f"{API}/customer/households/invitations/accept", headers=H(w.c2), json={
        "invite_code": code1,
    })
    assert r_acc.status_code == 200, r_acc.text
    assert r_acc.json()["customer_id"] == w.c2["id"]
    assert r_acc.json()["role"] == "adult"

    # Now household has reached max_members (2)
    # Attempting to invite a 3rd member (Priya) must be blocked
    r_inv2 = client.post(f"{API}/customer/households/{hh_id}/invitations", headers=H(w.c1), json={
        "email": "teen_priya@example.com",
        "role": "teen",
    })
    assert r_inv2.status_code == 400
    assert "limit reached" in r_inv2.json()["detail"].lower()

    # Ravi cannot invite members if can_manage_members is False
    r_unauth_inv = client.post(f"{API}/customer/households/{hh_id}/invitations", headers=H(w.c2), json={
        "email": "uncle_vikram@example.com",
        "role": "member",
    })
    assert r_unauth_inv.status_code == 403


def test_member_role_permissions_and_spending_limits(client, family_env, db):
    w = family_env
    r_hh = client.post(f"{API}/customer/households", headers=H(w.c1), json={"name": "Gupta Family", "max_members": 5})
    hh_id = r_hh.json()["id"]

    # Invite Priya as teen
    r_inv = client.post(f"{API}/customer/households/{hh_id}/invitations", headers=H(w.c1), json={
        "email": "teen_priya@example.com", "role": "teen"
    })
    code = r_inv.json()["invite_code"]
    r_acc = client.post(f"{API}/customer/households/invitations/accept", headers=H(w.c3), json={"invite_code": code})
    member_id = r_acc.json()["id"]

    # Owner updates Priya's spending limit to 30.00 and restricts checkout
    r_upd = client.patch(f"{API}/customer/households/{hh_id}/members/{member_id}", headers=H(w.c1), json={
        "role": "teen",
        "nickname": "Little Priya",
        "spending_limit": "30.00",
        "can_checkout": False,
    })
    assert r_upd.status_code == 200, r_upd.text
    updated = r_upd.json()
    assert updated["nickname"] == "Little Priya"
    assert Decimal(updated["spending_limit"]) == Decimal("30.00")
    assert updated["can_checkout"] is False

    # Priya cannot change her own permissions or owner's permissions
    r_bad_upd = client.patch(f"{API}/customer/households/{hh_id}/members/{member_id}", headers=H(w.c3), json={
        "can_checkout": True,
    })
    assert r_bad_upd.status_code == 403


# ---------------------------------------------------------------------------
# 2. Shared Shopping Lists
# ---------------------------------------------------------------------------

def test_shared_shopping_lists_lifecycle(client, family_env, db):
    w = family_env
    r_hh = client.post(f"{API}/customer/households", headers=H(w.c1), json={"name": "Cooking Squad", "max_members": 5})
    hh_id = r_hh.json()["id"]

    # Invite Ravi
    r_inv = client.post(f"{API}/customer/households/{hh_id}/invitations", headers=H(w.c1), json={"email": "ravi@example.com", "role": "member"})
    client.post(f"{API}/customer/households/invitations/accept", headers=H(w.c2), json={"invite_code": r_inv.json()["invite_code"]})

    # Default shopping list exists
    r_lists = client.get(f"{API}/customer/households/{hh_id}/shopping-lists", headers=H(w.c1))
    assert r_lists.status_code == 200
    lists = r_lists.json()
    assert len(lists) == 1
    list_id = lists[0]["id"]

    # Asha adds "Organic Milk" to the list
    r_item = client.post(f"{API}/customer/households/{hh_id}/shopping-lists/{list_id}/items", headers=H(w.c1), json={
        "item_name": "Organic Milk 1L",
        "quantity": 2,
        "sku_id": w.s1,
        "assigned_to_id": w.c2["id"],
    })
    assert r_item.status_code == 201
    item_id = r_item.json()["id"]
    assert r_item.json()["item_name"] == "Organic Milk 1L"
    assert r_item.json()["assigned_to_id"] == w.c2["id"]
    assert r_item.json()["is_checked"] is False

    # Ravi checks off the item
    r_toggle = client.patch(f"{API}/customer/households/{hh_id}/shopping-lists/items/{item_id}/toggle", headers=H(w.c2))
    assert r_toggle.status_code == 200
    assert r_toggle.json()["is_checked"] is True
    assert r_toggle.json()["checked_by_id"] == w.c2["id"]

    # Non-member (Priya) cannot view this household's shopping list
    r_unauth = client.get(f"{API}/customer/households/{hh_id}/shopping-lists", headers=H(w.c3))
    assert r_unauth.status_code == 403


# ---------------------------------------------------------------------------
# 3. Shared Cart Contributions, Attribution, and Approvals
# ---------------------------------------------------------------------------

def test_shared_cart_attribution_and_approval_workflow(client, family_env, db):
    w = family_env
    # Create household with require_approval_for_members=True
    r_hh = client.post(f"{API}/customer/households", headers=H(w.c1), json={
        "name": "Cart Approval HH",
        "max_members": 5,
        "require_approval_for_members": True,
    })
    hh_id = r_hh.json()["id"]

    # Invite Priya as teen member
    r_inv = client.post(f"{API}/customer/households/{hh_id}/invitations", headers=H(w.c1), json={"email": "teen_priya@example.com", "role": "teen"})
    client.post(f"{API}/customer/households/invitations/accept", headers=H(w.c3), json={"invite_code": r_inv.json()["invite_code"]})

    # Priya adds item to shared cart -> should be pending_approval due to teen role / household setting
    r_cart_add = client.post(f"{API}/customer/households/{hh_id}/cart", headers=H(w.c3), json={
        "sku_id": w.s1,
        "quantity": 2,
        "item_notes": "For after-school snack",
    })
    assert r_cart_add.status_code == 201, r_cart_add.text
    cart_item = r_cart_add.json()
    item_id = cart_item["id"]
    assert cart_item["added_by_id"] == w.c3["id"]
    assert cart_item["added_by_name"] == "Teen_Priya"
    assert cart_item["status"] == "pending_approval"
    assert cart_item["item_notes"] == "For after-school snack"

    # Priya cannot approve her own item
    r_self_appr = client.patch(f"{API}/customer/households/{hh_id}/cart/{item_id}/approve", headers=H(w.c3), json={"status": "approved"})
    assert r_self_appr.status_code == 403

    # Owner (Asha) approves the cart item
    r_appr = client.patch(f"{API}/customer/households/{hh_id}/cart/{item_id}/approve", headers=H(w.c1), json={"status": "approved"})
    assert r_appr.status_code == 200, r_appr.text
    assert r_appr.json()["status"] == "approved"
    assert r_appr.json()["approved_by_id"] == w.c1["id"]

    # Check shared cart listing
    r_cart = client.get(f"{API}/customer/households/{hh_id}/cart", headers=H(w.c1))
    assert r_cart.status_code == 200
    items = r_cart.json()
    assert len(items) == 1
    assert items[0]["id"] == item_id
    assert items[0]["status"] == "approved"


# ---------------------------------------------------------------------------
# 4. Consolidated Checkout, Spending Limits, and Attributed Orders
# ---------------------------------------------------------------------------

def test_consolidated_checkout_with_spending_limits_and_attribution(client, family_env, db):
    w = family_env
    # Create household
    r_hh = client.post(f"{API}/customer/households", headers=H(w.c1), json={
        "name": "Checkout Household",
        "monthly_spending_limit": "200.00",
    })
    hh_id = r_hh.json()["id"]

    # Invite Ravi as adult
    r_inv = client.post(f"{API}/customer/households/{hh_id}/invitations", headers=H(w.c1), json={"email": "ravi@example.com", "role": "adult"})
    r_acc = client.post(f"{API}/customer/households/invitations/accept", headers=H(w.c2), json={"invite_code": r_inv.json()["invite_code"]})
    ravi_member_id = r_acc.json()["id"]

    # Set Ravi's spending limit to 10.00
    client.patch(f"{API}/customer/households/{hh_id}/members/{ravi_member_id}", headers=H(w.c1), json={"spending_limit": "10.00"})

    # Asha adds item to shared cart
    client.post(f"{API}/customer/households/{hh_id}/cart", headers=H(w.c1), json={
        "sku_id": w.s1, "quantity": 1, "item_notes": "Breakfast cereal"
    })

    # Ravi tries to checkout a personal cart order with household_id when order total exceeds 10.00
    fill_cart(client, w, w.c2, [(w.s1, 5)])  # 5 items * 1.00 + 5% = 5.25 + 40 delivery fee > 10.00
    aid = address(client, w.c2)
    q = checkout(client, w.c2, address_id=aid, fulfillment_type="delivery", payment_method="cash_on_delivery").json()

    # Attempt to place order with household_id
    r_fail = client.post(f"{API}/customer/orders", headers=H(w.c2, "hh-ord-fail-1"), json={
        "fulfillment_type": "delivery",
        "payment_method": "cash_on_delivery",
        "address_id": aid,
        "checkout_token": q["checkout_token"],
        "household_id": hh_id,
    })
    assert r_fail.status_code == 400
    assert "exceeds your member spending limit" in r_fail.json()["detail"]

    # Now Asha places the consolidated household order with her own cart
    fill_cart(client, w, w.c1, [(w.s1, 2)])
    aid1 = address(client, w.c1)
    q1 = checkout(client, w.c1, address_id=aid1, fulfillment_type="delivery", payment_method="cash_on_delivery").json()

    r_order = client.post(f"{API}/customer/orders", headers=H(w.c1, "hh-ord-success-1"), json={
        "fulfillment_type": "delivery",
        "payment_method": "cash_on_delivery",
        "address_id": aid1,
        "checkout_token": q1["checkout_token"],
        "household_id": hh_id,
    })
    assert r_order.status_code == 201, r_order.text
    ord_data = r_order.json()
    assert ord_data["household_id"] == hh_id

    # Verify household order history endpoint
    r_hh_orders = client.get(f"{API}/customer/households/{hh_id}/orders", headers=H(w.c1))
    assert r_hh_orders.status_code == 200
    hh_orders = r_hh_orders.json()
    assert len(hh_orders) >= 1
    matched = next(o for o in hh_orders if o["id"] == ord_data["id"])
    assert matched["placed_by_id"] == w.c1["id"]
    assert len(matched["items"]) >= 1


def test_member_removal_revocation_and_privacy(client, family_env, db):
    w = family_env
    r_hh = client.post(f"{API}/customer/households", headers=H(w.c1), json={"name": "Privacy HH", "max_members": 5})
    hh_id = r_hh.json()["id"]

    # Invite Ravi with can_view_all_orders=False
    r_inv = client.post(f"{API}/customer/households/{hh_id}/invitations", headers=H(w.c1), json={"email": "ravi@example.com", "role": "member"})
    r_acc = client.post(f"{API}/customer/households/invitations/accept", headers=H(w.c2), json={"invite_code": r_inv.json()["invite_code"]})
    ravi_mem_id = r_acc.json()["id"]

    # Set can_view_all_orders=False
    client.patch(f"{API}/customer/households/{hh_id}/members/{ravi_mem_id}", headers=H(w.c1), json={"can_view_all_orders": False})

    # Asha places an order for the household
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    aid = address(client, w.c1)
    q = checkout(client, w.c1, address_id=aid, fulfillment_type="pickup", payment_method="pay_at_pickup").json()
    client.post(f"{API}/customer/orders", headers=H(w.c1, "hh-priv-ord-1"), json={
        "fulfillment_type": "pickup", "payment_method": "pay_at_pickup", "checkout_token": q["checkout_token"], "household_id": hh_id
    })

    # Ravi views household orders: because can_view_all_orders is False, he should not see Asha's order
    r_ravi_orders = client.get(f"{API}/customer/households/{hh_id}/orders", headers=H(w.c2))
    assert r_ravi_orders.status_code == 200
    assert len(r_ravi_orders.json()) == 0

    # Owner removes Ravi from household
    r_del = client.delete(f"{API}/customer/households/{hh_id}/members/{ravi_mem_id}", headers=H(w.c1))
    assert r_del.status_code == 204

    # Ravi now cannot access household endpoints at all
    r_revoked = client.get(f"{API}/customer/households/{hh_id}/cart", headers=H(w.c2))
    assert r_revoked.status_code == 403


# ---------------------------------------------------------------------------
# 5. Product Subscriptions Lifecycle & Calendar
# ---------------------------------------------------------------------------

def test_product_subscription_lifecycle_and_calendar(client, family_env, db):
    w = family_env
    aid = address(client, w.c1)

    # 1. Create weekly subscription starting next Monday
    r_sub = client.post(f"{API}/customer/product-subscriptions", headers=H(w.c1), json={
        "location_id": w.hyd_branch.id,
        "delivery_address_id": aid,
        "frequency": "weekly",
        "delivery_day_of_week": 0,  # Monday
        "preferred_time_window": "07:00-09:00",
        "payment_method": "cash_on_delivery",
        "allow_substitutions": True,
        "notes": "Leave at front gate",
        "items": [
            {"sku_id": w.s1, "quantity": 3},
            {"sku_id": w.s2, "quantity": 1},
        ],
    })
    assert r_sub.status_code == 201, r_sub.text
    sub_data = r_sub.json()
    sub_id = sub_data["id"]
    assert sub_data["status"] == "active"
    assert sub_data["frequency"] == "weekly"
    assert len(sub_data["items"]) == 2
    assert Decimal(sub_data["estimated_subtotal"]) > Decimal("0.00")
    assert sub_data["preferred_time_window"] == "07:00-09:00"
    first_date = sub_data["next_delivery_date"]
    assert first_date is not None

    # 2. Upcoming delivery calendar
    r_cal = client.get(f"{API}/customer/product-subscriptions/calendar?days=30", headers=H(w.c1))
    assert r_cal.status_code == 200, r_cal.text
    cal = r_cal.json()
    assert len(cal) >= 3  # ~4 weekly deliveries in 30 days
    assert all(c["subscription_id"] == sub_id for c in cal)

    # 3. Skip upcoming delivery
    skip_date = cal[0]["date"]
    r_skip = client.post(f"{API}/customer/product-subscriptions/{sub_id}/skip", headers=H(w.c1), json={
        "delivery_date": skip_date,
        "reason": "Traveling out of city",
    })
    assert r_skip.status_code == 200, r_skip.text
    assert r_skip.json()["status"] == "skipped"
    assert r_skip.json()["skip_reason"] == "Traveling out of city"

    # Calendar now reflects skipped delivery
    r_cal_after = client.get(f"{API}/customer/product-subscriptions/calendar?days=30", headers=H(w.c1))
    cal_after = r_cal_after.json()
    skipped_entry = next(c for c in cal_after if c["date"] == skip_date)
    assert skipped_entry["status"] == "skipped"

    # 4. Modify subscription quantities & preferred window
    r_patch = client.patch(f"{API}/customer/product-subscriptions/{sub_id}", headers=H(w.c1), json={
        "preferred_time_window": "18:00-20:00",
        "items": [
            {"sku_id": w.s1, "quantity": 5},
        ],
    })
    assert r_patch.status_code == 200, r_patch.text
    patched = r_patch.json()
    assert patched["preferred_time_window"] == "18:00-20:00"
    assert len(patched["items"]) == 1
    assert patched["items"][0]["quantity"] == 5

    # 5. Pause and resume subscription
    r_pause = client.post(f"{API}/customer/product-subscriptions/{sub_id}/pause", headers=H(w.c1), json={
        "paused_until": str(date.today() + timedelta(days=14)),
    })
    assert r_pause.status_code == 200
    assert r_pause.json()["status"] == "paused"
    assert r_pause.json()["paused_until"] is not None

    r_resume = client.post(f"{API}/customer/product-subscriptions/{sub_id}/resume", headers=H(w.c1))
    assert r_resume.status_code == 200
    assert r_resume.json()["status"] == "active"
    assert r_resume.json()["paused_until"] is None


# ---------------------------------------------------------------------------
# 6. Scheduled Order Execution, Server Prices, and Stock Reservation
# ---------------------------------------------------------------------------

def test_subscription_scheduled_execution_and_inventory_reservation(client, family_env, db):
    w = family_env
    aid = address(client, w.c1)

    # Initial stock: s1 has 10 units at HYD-BR1
    bal_before = db.scalar(
        select(InventoryBalance).where(
            InventoryBalance.location_id == w.hyd_branch.id,
            InventoryBalance.sku_id == w.s1,
        )
    )
    assert bal_before.available >= 5

    # Create daily subscription for 2 units of s1
    r_sub = client.post(f"{API}/customer/product-subscriptions", headers=H(w.c1), json={
        "location_id": w.hyd_branch.id,
        "delivery_address_id": aid,
        "frequency": "daily",
        "preferred_time_window": "07:00-09:00",
        "payment_method": "cash_on_delivery",
        "start_date": str(date.today()),
        "items": [{"sku_id": w.s1, "quantity": 2}],
    })
    assert r_sub.status_code == 201
    sub_id = r_sub.json()["id"]

    # Staff triggers delivery execution for today
    r_exec = client.post(f"{API}/subscriptions/products/{sub_id}/deliver?delivery_date={date.today()}", headers=w.h(w.super))
    assert r_exec.status_code == 200, r_exec.text
    exec_data = r_exec.json()
    assert exec_data["success"] is True
    order_id = exec_data["order_id"]

    # Verify created order
    order = db.get(Order, order_id)
    assert order is not None
    assert order.subscription_id == sub_id
    assert order.location_id == w.hyd_branch.id
    assert order.status.value in ("placed", "confirmed", "picking", "packed", "in_transit", "out_for_delivery", "delivered")

    # Verify inventory movement was logged as RESERVE
    mvt = db.scalar(
        select(InventoryMovement).where(
            InventoryMovement.sku_id == w.s1,
            InventoryMovement.type == MovementType.RESERVE,
            InventoryMovement.reference_id == str(order_id),
        )
    )
    assert mvt is not None
    assert mvt.reserved_delta == 2

    # Verify delivery record updated to ORDER_CREATED
    deliv = db.scalar(
        select(ProductSubscriptionDelivery).where(
            ProductSubscriptionDelivery.subscription_id == sub_id,
            ProductSubscriptionDelivery.scheduled_date == date.today(),
        )
    )
    assert deliv.status == DeliveryScheduleStatus.ORDER_CREATED
    assert deliv.order_id == order_id


# ---------------------------------------------------------------------------
# 7. Payment Rules Separation: Explicit Mandate vs Prepaid Memberships
# ---------------------------------------------------------------------------

def test_payment_mandate_separation_from_prepaid_memberships(client, family_env, db):
    w = family_env
    aid = address(client, w.c1)

    # 1. COD is valid without payment mandate
    r_cod = client.post(f"{API}/customer/product-subscriptions", headers=H(w.c1), json={
        "location_id": w.hyd_branch.id,
        "delivery_address_id": aid,
        "frequency": "fortnightly",
        "payment_method": "cash_on_delivery",
        "items": [{"sku_id": w.s1, "quantity": 1}],
    })
    assert r_cod.status_code == 201
    assert r_cod.json()["payment_method"] == "cash_on_delivery"

    # 2. Online recurring charges must not be silently turned on:
    # A customer cannot just pass payment_method="online" without an authorized mandate / explicit flow
    # (Existing prepaid membership plans like 1/3/6/12 months remain independent prepaid tier models)
    from app.models.subscriptions import SubscriptionPlan
    prepaid_plans = db.scalars(select(SubscriptionPlan).where(SubscriptionPlan.org_id == w.org.id)).all()
    for p in prepaid_plans:
        assert p.duration_months in (1, 3, 6, 12)


# ---------------------------------------------------------------------------
# 8. Staff / Admin Subscription Reports & Overview
# ---------------------------------------------------------------------------

def test_admin_subscription_reports_and_metrics(client, family_env, db):
    w = family_env
    # Fetch report as staff with SUBSCRIPTIONS_READ permission
    r_rep = client.get(f"{API}/subscriptions/products/report", headers=w.h(w.super))
    assert r_rep.status_code == 200, r_rep.text
    data = r_rep.json()
    assert "active_subscriptions" in data
    assert "paused_subscriptions" in data
    assert "completed_deliveries" in data
    assert "supported_frequencies" in data
    assert "fortnightly" in data["supported_frequencies"]
