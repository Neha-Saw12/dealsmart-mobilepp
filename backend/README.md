# DealsMart Customer App Backend

This folder contains the complete backend services, database models, and API endpoints required to power the DealsMart Customer Mobile App.

---

## 🚀 How to Run the Backend

From this directory (`customer_app/backend`):

```bash
# Using the helper script:
./run_backend.sh

# Or manually:
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

---

## 📡 API Endpoints Provided for Customer App

- **Auth & Account**: `/api/v1/customer/auth/*`, `/api/v1/customer/account/*`, `/api/v1/customer/me`
- **Catalog & Stores**: `/api/v1/shop/{org_code}/branches`, `/api/v1/shop/{org_code}/categories`, `/api/v1/shop/{org_code}/products`
- **Cart & Checkout**: `/api/v1/customer/cart/*`, `/api/v1/customer/checkout/preview`
- **Orders & Deliveries**: `/api/v1/customer/orders/*`, `/api/v1/customer/orders/{order_id}/delivery`
- **Live GPS Tracking**: `/api/v1/customer/orders/{order_id}/tracking/stream` (SSE)
- **Product Subscriptions**: `/api/v1/customer/product-subscriptions/*`, `/calendar`
- **Membership Plans**: `/api/v1/shop/{org_code}/subscription-plans`, `/api/v1/customer/subscriptions/*`
- **Family & Households**: `/api/v1/customer/households/*`
- **Feedback & Returns**: `/api/v1/customer/returns/*`, `/api/v1/customer/reviews/*`
- **Customer Care**: `/api/v1/customer/support/tickets/*`
