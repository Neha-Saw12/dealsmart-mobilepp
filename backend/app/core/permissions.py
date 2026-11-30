"""Role -> permission map. Enforced server-side by `require_permission`."""
from enum import StrEnum


class Role(StrEnum):
    SUPER_ADMIN = "super_admin"
    REGIONAL_ADMIN = "regional_admin"
    BRANCH_ADMIN = "branch_admin"
    WAREHOUSE_MANAGER = "warehouse_manager"
    PRODUCT_MANAGER = "product_manager"
    LOGISTICS_MANAGER = "logistics_manager"
    DRIVER = "driver"
    CASHIER = "cashier"                    # Store POS only: bills at the branches it is assigned to
    PHARMACIST = "pharmacist"              # Licensed pharmacist: prescription review, dispensing oversight


class Perm(StrEnum):
    USERS_READ = "users:read"
    USERS_WRITE = "users:write"
    LOCATIONS_READ = "locations:read"
    LOCATIONS_WRITE = "locations:write"
    CATALOG_READ = "catalog:read"
    CATALOG_WRITE = "catalog:write"
    INVENTORY_READ = "inventory:read"
    INVENTORY_RECEIVE = "inventory:receive"
    INVENTORY_ADJUST_REQUEST = "inventory:adjust_request"
    INVENTORY_ADJUST_APPROVE = "inventory:adjust_approve"
    AUDIT_READ = "audit:read"
    TRANSFERS_READ = "transfers:read"
    TRANSFERS_REQUEST = "transfers:request"
    TRANSFERS_APPROVE = "transfers:approve"
    TRANSFERS_DISPATCH = "transfers:dispatch"
    TRANSFERS_RECEIVE = "transfers:receive"
    TRANSFERS_RECONCILE = "transfers:reconcile"
    SHIPMENTS_UPDATE = "shipments:update"
    CAPACITY_OVERRIDE = "capacity:override"
    CAPACITY_READ = "capacity:read"
    ALERTS_READ = "alerts:read"
    ALERTS_ACKNOWLEDGE = "alerts:acknowledge"
    STOCK_LEVELS_WRITE = "stock_levels:write"
    REDISTRIBUTION_READ = "redistribution:read"
    FLEET_READ = "fleet:read"
    FLEET_MANAGE = "fleet:manage"          # create / edit vehicles and driver profiles
    FLEET_ASSIGN = "fleet:assign"          # book vehicles and drivers for shipments
    ROBOTS_READ = "robots:read"            # Phase 7: robot fleet, missions, telemetry, incidents
    ROBOTS_MANAGE = "robots:manage"        # register robots / zones, credentials, maintenance, resume after an e-stop
    ROBOTS_DISPATCH = "robots:dispatch"    # assign / cancel / reassign robot delivery missions
    ROBOTS_SAFETY = "robots:safety"        # emergency stop, intervention requests (deliberately widely granted)
    DRIVER_PII_READ = "drivers:pii"        # licence numbers and phone numbers
    ORDERS_READ = "orders:read"
    ORDERS_FULFILL = "orders:fulfill"      # confirm, pick, pack, dispatch, deliver; sees customer contact data
    ORDERS_CANCEL = "orders:cancel"
    PAYMENTS_RECORD = "payments:record"    # record offline (cash) payments
    COMMERCE_CONFIGURE = "commerce:configure"
    PAYMENTS_READ = "payments:read"        # online payment transactions, attempts, refund status
    REFUNDS_INITIATE = "refunds:initiate"  # send refunds to the provider (designated finance roles only)
    INVOICES_READ = "invoices:read"
    INVOICES_ISSUE = "invoices:issue"      # issue invoices / credit notes
    RECONCILIATION_MANAGE = "reconciliation:manage"  # run reconciliation, provider sync, resolve findings
    REPORTS_SALES = "reports:sales"            # sales / branch / product analytics (recognized sales only)
    REPORTS_OPERATIONS = "reports:operations"  # warehouse, transfer, fleet and delivery reports
    SUBSCRIPTIONS_READ = "subscriptions:read"      # plans, members, renewals, subscription reports
    SUBSCRIPTIONS_MANAGE = "subscriptions:manage"  # plans and member actions (cancel, suspend, reinstate, migrate terms)
    FEEDBACK_MODERATE = "feedback:moderate"   # reviews moderation / responses, order feedback and complaints
    RETURNS_MANAGE = "returns:manage"         # return requests: decide, pickup, receive, inspect, policies
    ANALYTICS_READ = "analytics:read"             # AI analytics & BI dashboards (aggregates within the caller's scope)
    ANALYTICS_CUSTOMERS = "analytics:customers"   # aggregated customer intelligence (no personal data is ever returned)
    AI_ASSISTANT = "ai:assistant"                 # run the AI business assistant over approved aggregates
    AI_RECOMMENDATIONS = "ai:recommendations"     # generate / acknowledge / dismiss recommendations (never executes them)
    SUPPORT_MANAGE = "support:manage"             # customer support tickets: read, reply, assign, resolve (within scope)
    POS_SELL = "pos:sell"                         # Store POS: open a register session, bill, reprint, start returns
    POS_SUPERVISE = "pos:supervise"               # approvals (discounts, returns, paid-outs), session review, POS reports
    POS_MANAGE = "pos:manage"                     # registers, POS branch settings, offline enrollment and stock allocations
    MOBILE_MANAGE = "mobile:manage"               # mobile stores, service zones and stops, runs (route manifests), run costs, insights
    MOBILE_STOCK = "mobile:stock"                 # van loading / replenishment / unloading and van stock counts
    PHARMACY_READ = "pharmacy:read"               # pharmacy catalog, licenses, batches and orders read
    PHARMACY_REVIEW = "pharmacy:review"           # licensed pharmacist prescription review (approve / reject / request clarification)
    PHARMACY_DISPENSE = "pharmacy:dispense"       # pharmacist dispensing, batch allocation, tamper-seal and cold-chain logging
    PHARMACY_MANAGE = "pharmacy:manage"           # pharmacy license management, drug recalls and compliance reports
    PRICING_READ = "pricing:read"                 # competitor price sources, matches, observations and comparisons
    PRICING_MANAGE = "pricing:manage"             # register sources, ingest / sync licensed data, confirm / reject matches
    PRICING_APPROVE = "pricing:approve"           # approve / suspend a price source (licence check; never its own creator)


ROLE_PERMISSIONS: dict[Role, frozenset[Perm]] = {
    Role.SUPER_ADMIN: frozenset(Perm),
    Role.REGIONAL_ADMIN: frozenset({
        Perm.USERS_READ, Perm.USERS_WRITE, Perm.LOCATIONS_READ, Perm.LOCATIONS_WRITE,
        Perm.CATALOG_READ, Perm.INVENTORY_READ, Perm.INVENTORY_ADJUST_APPROVE, Perm.AUDIT_READ,
        Perm.TRANSFERS_READ, Perm.TRANSFERS_REQUEST, Perm.TRANSFERS_APPROVE,
        Perm.TRANSFERS_RECONCILE, Perm.CAPACITY_OVERRIDE,
        Perm.CAPACITY_READ, Perm.ALERTS_READ, Perm.ALERTS_ACKNOWLEDGE, Perm.STOCK_LEVELS_WRITE,
        Perm.REDISTRIBUTION_READ, Perm.FLEET_READ, Perm.FLEET_MANAGE, Perm.FLEET_ASSIGN, Perm.DRIVER_PII_READ,
        Perm.ORDERS_READ, Perm.ORDERS_FULFILL, Perm.ORDERS_CANCEL, Perm.PAYMENTS_RECORD, Perm.COMMERCE_CONFIGURE,
        Perm.PAYMENTS_READ, Perm.REFUNDS_INITIATE, Perm.INVOICES_READ, Perm.INVOICES_ISSUE, Perm.RECONCILIATION_MANAGE,
        Perm.REPORTS_SALES, Perm.REPORTS_OPERATIONS, Perm.SUBSCRIPTIONS_READ, Perm.FEEDBACK_MODERATE, Perm.RETURNS_MANAGE,
        Perm.ANALYTICS_READ, Perm.ANALYTICS_CUSTOMERS, Perm.AI_ASSISTANT, Perm.AI_RECOMMENDATIONS, Perm.SUPPORT_MANAGE,
        Perm.POS_SELL, Perm.POS_SUPERVISE, Perm.POS_MANAGE, Perm.MOBILE_MANAGE, Perm.MOBILE_STOCK,
        Perm.PHARMACY_READ, Perm.PHARMACY_MANAGE, Perm.ROBOTS_READ, Perm.ROBOTS_MANAGE, Perm.ROBOTS_DISPATCH, Perm.ROBOTS_SAFETY,
        Perm.PRICING_READ, Perm.PRICING_MANAGE, Perm.PRICING_APPROVE,
    }),
    Role.BRANCH_ADMIN: frozenset({
        Perm.USERS_READ, Perm.LOCATIONS_READ, Perm.CATALOG_READ, Perm.INVENTORY_READ,
        Perm.INVENTORY_RECEIVE, Perm.INVENTORY_ADJUST_REQUEST,
        Perm.TRANSFERS_READ, Perm.TRANSFERS_REQUEST, Perm.TRANSFERS_RECEIVE,
        Perm.ORDERS_READ, Perm.ORDERS_FULFILL, Perm.ORDERS_CANCEL, Perm.PAYMENTS_RECORD,
        Perm.PAYMENTS_READ, Perm.INVOICES_READ, Perm.INVOICES_ISSUE, Perm.REPORTS_SALES, Perm.REPORTS_OPERATIONS,
        Perm.SUBSCRIPTIONS_READ, Perm.FEEDBACK_MODERATE, Perm.RETURNS_MANAGE,
        Perm.CAPACITY_READ, Perm.ALERTS_READ, Perm.REDISTRIBUTION_READ,
        Perm.ANALYTICS_READ, Perm.AI_ASSISTANT, Perm.AI_RECOMMENDATIONS, Perm.SUPPORT_MANAGE,
        Perm.POS_SELL, Perm.POS_SUPERVISE, Perm.MOBILE_MANAGE, Perm.MOBILE_STOCK,
        Perm.PHARMACY_READ, Perm.PHARMACY_REVIEW, Perm.PHARMACY_DISPENSE,
        Perm.ROBOTS_READ, Perm.ROBOTS_DISPATCH, Perm.ROBOTS_SAFETY, Perm.PRICING_READ,
    }),
    Role.WAREHOUSE_MANAGER: frozenset({
        Perm.LOCATIONS_READ, Perm.CATALOG_READ, Perm.INVENTORY_READ,
        Perm.INVENTORY_RECEIVE, Perm.INVENTORY_ADJUST_REQUEST,
        Perm.TRANSFERS_READ, Perm.TRANSFERS_REQUEST, Perm.TRANSFERS_DISPATCH,
        Perm.TRANSFERS_RECEIVE, Perm.SHIPMENTS_UPDATE,
        Perm.CAPACITY_READ, Perm.ALERTS_READ, Perm.ALERTS_ACKNOWLEDGE, Perm.STOCK_LEVELS_WRITE,
        Perm.REDISTRIBUTION_READ, Perm.FLEET_READ, Perm.FLEET_ASSIGN, Perm.ORDERS_READ, Perm.ORDERS_FULFILL,
        Perm.REPORTS_OPERATIONS, Perm.MOBILE_STOCK, Perm.ROBOTS_READ, Perm.ROBOTS_SAFETY,
    }),
    Role.PRODUCT_MANAGER: frozenset({
        Perm.LOCATIONS_READ, Perm.CATALOG_READ, Perm.CATALOG_WRITE, Perm.INVENTORY_READ,
        Perm.INVENTORY_ADJUST_REQUEST, Perm.TRANSFERS_READ, Perm.TRANSFERS_REQUEST, Perm.ORDERS_READ,
        Perm.CAPACITY_READ, Perm.ALERTS_READ, Perm.ALERTS_ACKNOWLEDGE, Perm.STOCK_LEVELS_WRITE,
        Perm.REDISTRIBUTION_READ, Perm.PHARMACY_READ, Perm.PRICING_READ, Perm.PRICING_MANAGE,
    }),
    Role.LOGISTICS_MANAGER: frozenset({
        Perm.LOCATIONS_READ, Perm.CATALOG_READ, Perm.INVENTORY_READ,
        Perm.TRANSFERS_READ, Perm.TRANSFERS_DISPATCH, Perm.SHIPMENTS_UPDATE,
        Perm.CAPACITY_READ, Perm.ALERTS_READ, Perm.ALERTS_ACKNOWLEDGE, Perm.REDISTRIBUTION_READ,
        Perm.FLEET_READ, Perm.FLEET_MANAGE, Perm.FLEET_ASSIGN, Perm.DRIVER_PII_READ, Perm.ORDERS_READ, Perm.ORDERS_FULFILL,
        Perm.REPORTS_OPERATIONS, Perm.MOBILE_MANAGE, Perm.ROBOTS_READ, Perm.ROBOTS_MANAGE, Perm.ROBOTS_DISPATCH, Perm.ROBOTS_SAFETY,
    }),
    Role.DRIVER: frozenset(),
    Role.CASHIER: frozenset({Perm.POS_SELL, Perm.LOCATIONS_READ}),
    Role.PHARMACIST: frozenset({
        Perm.PHARMACY_READ, Perm.PHARMACY_REVIEW, Perm.PHARMACY_DISPENSE,
        Perm.CATALOG_READ, Perm.INVENTORY_READ, Perm.INVENTORY_RECEIVE, Perm.LOCATIONS_READ, Perm.ORDERS_READ,
    }),
}

# Roles a given role may create/assign. Prevents privilege escalation.
ASSIGNABLE_ROLES: dict[Role, frozenset[Role]] = {
    Role.SUPER_ADMIN: frozenset(Role),
    Role.REGIONAL_ADMIN: frozenset(Role) - {Role.SUPER_ADMIN, Role.REGIONAL_ADMIN},
}


def has_permission(role: Role, perm: Perm) -> bool:
    return perm in ROLE_PERMISSIONS.get(role, frozenset())
