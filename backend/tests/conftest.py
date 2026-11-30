import itertools
import os

os.environ.setdefault("JWT_SECRET", "test-secret-not-for-production-0123456789")
os.environ.setdefault("DATABASE_URL", "sqlite:///dealsmart_test.db")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.db import Base, SessionLocal, engine  # noqa: E402
from app.core.permissions import Role  # noqa: E402
from app.core.security import create_access_token, hash_password  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Location, LocationType, Organization, Region, User  # noqa: E402

assert "test" in str(engine.url.database), "Refusing to run tests against a non-test database"


@pytest.fixture(scope="session", autouse=True)
def schema():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield


@pytest.fixture(autouse=True)
def clean_tables():
    from app.core.ratelimit import limiter
    limiter.clear()
    yield
    if "sqlite" in engine.url.drivername:
        with engine.begin() as conn:
            for table in reversed(Base.metadata.sorted_tables):
                conn.execute(table.delete())
    else:
        names = ", ".join(t.name for t in reversed(Base.metadata.sorted_tables))
        with engine.begin() as conn:
            conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))


@pytest.fixture
def db():
    with SessionLocal() as s:
        yield s


@pytest.fixture
def client():
    return TestClient(app)


class World:
    """Two orgs; org A has Hyderabad and Bengaluru regions, each with one warehouse."""

    def __init__(self, db):
        self.db = db
        self._seq = itertools.count()
        self.org = Organization(code="DM", name="DealsMart")
        self.other_org = Organization(code="OTHER", name="Other Org")
        db.add_all([self.org, self.other_org])
        db.flush()
        self.hyd = Region(org_id=self.org.id, code="HYD", name="Hyderabad", country="IN", state="TS")
        self.blr = Region(org_id=self.org.id, code="BLR", name="Bengaluru", country="IN", state="KA")
        db.add_all([self.hyd, self.blr])
        db.flush()
        self.hyd_wh = Location(org_id=self.org.id, region_id=self.hyd.id, type=LocationType.WAREHOUSE,
                               code="HYD-WH1", name="HYD Godown 1", city="Hyderabad")
        self.blr_wh = Location(org_id=self.org.id, region_id=self.blr.id, type=LocationType.WAREHOUSE,
                               code="BLR-WH1", name="BLR Godown 1", city="Bengaluru")
        db.add_all([self.hyd_wh, self.blr_wh])
        db.flush()
        self.super = self.user(Role.SUPER_ADMIN)
        self.hyd_admin = self.user(Role.REGIONAL_ADMIN, regions=[self.hyd])
        self.hyd_wm = self.user(Role.WAREHOUSE_MANAGER, locations=[self.hyd_wh])
        self.blr_wm = self.user(Role.WAREHOUSE_MANAGER, locations=[self.blr_wh])
        self.pm = self.user(Role.PRODUCT_MANAGER, locations=[self.hyd_wh])
        self.other_super = self.user(Role.SUPER_ADMIN, org=self.other_org)
        db.commit()

    def user(self, role, regions=(), locations=(), org=None):
        org = org or self.org
        u = User(org_id=org.id, email=f"{role.value}{next(self._seq)}@example.com", full_name=role.value,
                 password_hash=hash_password("password-123"), role=role,
                 regions=list(regions), locations=list(locations))
        self.db.add(u)
        self.db.flush()
        return u

    @staticmethod
    def h(user, idem: str | None = None) -> dict:
        # a session that completed two-factor authentication (required for super / regional admins)
        headers = {"Authorization": f"Bearer {create_access_token(user.id, user.org_id, user.token_version, amr=('pwd', 'otp', 'mfa'))}"}
        if idem:
            headers["Idempotency-Key"] = idem
        return headers


@pytest.fixture
def world(db):
    return World(db)
