import time
import uuid
from decimal import Decimal
from datetime import datetime, timezone

from app.core.db import SessionLocal
from app.models import DriverLocationEvent, CustomerDelivery
from app.models.common import utcnow

def simulate_order_5_driver(duration_seconds=300, step_interval=3):
    """
    Simulates live driver GPS movement for Order 5 along 100 Feet Road, Indiranagar, Bengaluru.
    Emits continuous live pings so the customer tracking screen displays:
      - Live green GPS status
      - Moving driver vehicle pin
      - Live dynamic ETA countdown
      - Blue road route polyline to destination
    """
    print(f"Starting driver GPS simulation for Order 5 (duration={duration_seconds}s, interval={step_interval}s)...")
    
    # Indiranagar 100 Feet Rd route points from Domlur flyover towards 12th Main
    start_lat, start_lng = 12.968000, 77.636000
    end_lat, end_lng = 12.978500, 77.648500
    
    total_steps = int(duration_seconds / step_interval)
    
    with SessionLocal() as db:
        d = db.get(CustomerDelivery, 4)
        if not d:
            print("Delivery 4 not found!")
            return
        org_id = d.org_id
        driver_user_id = d.driver_user_id

    for i in range(total_steps):
        frac = (i % 60) / 60.0  # Loops smoothly every 3 minutes
        cur_lat = start_lat + (end_lat - start_lat) * frac
        cur_lng = start_lng + (end_lng - start_lng) * frac
        
        with SessionLocal() as db:
            now = utcnow()
            evt = DriverLocationEvent(
                org_id=org_id,
                driver_user_id=driver_user_id,
                lat=Decimal(f"{cur_lat:.6f}"),
                lng=Decimal(f"{cur_lng:.6f}"),
                accuracy_m=Decimal("5.0"),
                heading_deg=Decimal("45.0"),
                speed_kmh=Decimal("26.0"),
                recorded_at=now,
                event_id=str(uuid.uuid4()),
            )
            db.add(evt)
            db.commit()
            
        print(f"[{i+1}/{total_steps}] Emitted live GPS ping: ({cur_lat:.5f}, {cur_lng:.5f}) - speed: 26 km/h")
        time.sleep(step_interval)
    
    print("Simulation finished.")

if __name__ == "__main__":
    simulate_order_5_driver()
