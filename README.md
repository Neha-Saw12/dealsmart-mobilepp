# DealsMart Customer App

The Customer Application package is organized into dedicated `frontend/` and `backend/` subdirectories:

```
customer_app/
├── frontend/                 # Flutter mobile customer application (Android & iOS)
│   ├── lib/                  # Dart application source code (UI, business logic, state)
│   ├── android/              # Native Android project with Google Maps SDK integration
│   ├── ios/                  # Native iOS project
│   ├── assets/               # Product images, category icons, brand assets
│   ├── test/                 # 93 passing unit & widget tests
│   ├── pubspec.yaml          # Flutter dependencies
│   └── .env                  # Mobile configuration (Google Maps API Key)
│
├── backend/                  # FastAPI backend powering the Customer App
│   ├── app/                  # Application code (API routers, models, schemas, services)
│   ├── alembic/              # Database schema migrations
│   ├── scripts/              # Seed scripts & jobs
│   ├── tests/                # Pytest suite
│   ├── requirements.txt      # Python dependencies
│   └── .env                  # Backend configuration (Database URL, JWT Secret)
│
├── start_frontend.sh         # Helper to run the Flutter mobile app
├── start_backend.sh          # Helper to initialize and run the FastAPI server
└── README.md                 # Package documentation
```

---

## 🚀 Quickstart

### 1. Start the Backend Server

```bash
cd customer_app
./start_backend.sh
```

API documentation will be available at `http://localhost:8000/docs`.

### 2. Start the Frontend Mobile App

```bash
cd customer_app
./start_frontend.sh
```

Or run directly with Flutter CLI:
```bash
cd customer_app/frontend
flutter pub get
flutter run --dart-define=API_BASE_URL=http://10.0.2.2:8000 --dart-define=ORG_CODE=DM
```

---

## 🧪 Testing

- **Frontend tests**:
  ```bash
  cd customer_app/frontend
  flutter analyze   # 0 issues
  flutter test      # 93 tests passing
  ```

- **Backend tests**:
  ```bash
  cd customer_app/backend
  pytest
  ```
