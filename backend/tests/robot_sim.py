"""Simulated delivery robot for Phase 7 tests (no hardware). It speaks only the public robot channel
(X-Robot-Key, telemetry, commands, acknowledgements, milestone reports) exactly as a real robot integration would,
and moves by straight-line interpolation - a software stand-in, NOT a model of real navigation or physics."""
import itertools
import math
from datetime import timedelta

from app.models.common import utcnow

API = "/api/v1"
BASE = (17.385000, 78.486700)   # zone centre used by the tests (Hyderabad branch)


def offset(lat, lng, north_m=0.0, east_m=0.0):
    return (round(lat + north_m / 111_320, 6), round(lng + east_m / (111_320 * math.cos(math.radians(lat))), 6))


class SimRobot:
    def __init__(self, client, robot: dict):
        self.client, self.id, self.code = client, robot["id"], robot["code"]
        self.key = robot["credentials"]["api_key"]
        self.signing_key = robot["credentials"]["command_signing_key"]
        self._seq = itertools.count(1)
        self.lat, self.lng = BASE
        self.battery, self.charging, self.connected = 90, False, True
        self.received_commands: list[dict] = []
        self.speed_limit = None

    @property
    def h(self):
        return {"X-Robot-Key": self.key}

    def heartbeat(self, **over):
        """Push one telemetry sample (what the robot itself reports). Returns the HTTP response."""
        if not self.connected:
            return None
        ev = {"seq": next(self._seq), "recorded_at": utcnow().isoformat(), "lat": self.lat, "lng": self.lng,
              "battery_pct": self.battery, "speed_kmh": 4.0, "charging": self.charging, "compartment_locked": True}
        ev.update(over)
        return self.client.post(f"{API}/robot/telemetry", headers=self.h, json={"events": [ev]})

    def drive_to(self, lat, lng, steps=4, battery_per_step=2, speed=4.5):
        for i in range(1, steps + 1):
            self.lat = round(self.lat + (lat - self.lat) / (steps - i + 1), 6)
            self.lng = round(self.lng + (lng - self.lng) / (steps - i + 1), 6)
            self.battery = max(0, self.battery - battery_per_step)
            r = self.heartbeat(speed_kmh=speed)
            assert r is None or r.status_code == 200, r.text

    def poll_and_ack(self, accept=True):
        r = self.client.get(f"{API}/robot/commands", headers=self.h)
        assert r.status_code == 200, r.text
        cmds = r.json()
        for c in cmds:
            self.received_commands.append(c)
            if c["kind"] == "set_speed_limit":
                self.speed_limit = c["payload"]["max_speed_kmh"]
            a = self.client.post(f"{API}/robot/commands/{c['id']}/ack", headers=self.h,
                                 json={"nonce": c["nonce"], "accepted": accept, **({} if accept else {"message": "unable"})})
            assert a.status_code == 200, a.text
        return cmds

    def mission(self):
        return self.client.get(f"{API}/robot/mission", headers=self.h).json()

    def report(self, mission_id, what, key=None, **body):
        return self.client.post(f"{API}/robot/missions/{mission_id}/report/{what}",
                                headers={**self.h, "Idempotency-Key": key or f"{self.code}-{mission_id}-{what}-0001"}, json=body or None)


def age(db, model, row_id, field, seconds):
    """Move a timestamp into the past (simulated elapsed time; no real waiting)."""
    from sqlalchemy import update
    db.execute(update(model).where(model.id == row_id).values({field: utcnow() - timedelta(seconds=seconds)}))
    db.commit()
