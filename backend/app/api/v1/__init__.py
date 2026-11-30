from fastapi import APIRouter

from app.api.v1 import (
    aftersales, audit, auth, customer_care, deliveries, driver, family, intelligence, capacity, catalog, commerce, fleet, inventory, locations, mobile, payments,
    pharmacy, pos, pricing, product_subscriptions, reports, robotics, subscriptions, tracking, transfers, users, whatsapp,
)

api_router = APIRouter(prefix="/api/v1")
for module in (auth, users, locations, catalog, inventory, transfers, capacity, fleet, tracking, driver, audit, reports, intelligence, pos, whatsapp, pharmacy):
    api_router.include_router(module.router)
for r in (commerce.shop, commerce.customer, commerce.orders, payments.customer_pay, payments.webhooks, payments.staff,
          payments.invoice_router, subscriptions.shop_plans, subscriptions.customer_subs, subscriptions.admin,
          aftersales.shop_reviews, aftersales.customer_fr, aftersales.feedback, aftersales.returns,
          customer_care.customer_care, customer_care.staff_support, deliveries.staff, deliveries.driver, deliveries.customer,
          family.router, product_subscriptions.customer_subs, product_subscriptions.admin_subs,
          mobile.staff, mobile.driver, mobile.public, mobile.customer, robotics.staff, robotics.robot, robotics.customer,
          pricing.staff, pricing.shop, pricing.customer):
    api_router.include_router(r)

