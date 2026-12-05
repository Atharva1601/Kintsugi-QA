"""Bookings demo app (port 8003): Multi-service appointments, lookup & cancel with bugs B13-B18."""

from __future__ import annotations

import os
import time
from collections.abc import Mapping
from datetime import date
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from demo_app.common import BugController, check_tcp_dependency, register_bug_routes

BOOKINGS_BUGS = {
    "B13_PAST_DATE_ACCEPTED",
    "B14_DOUBLE_BOOKING_500",
    "B15_DB_QUERY_TIMEOUT",
    "B16_MISSING_CONFIRMATION_CODE",
    "B17_CANCEL_LEAKS_SLOT",
    "B18_LOOKUP_WRONG_STATUS_500",
}

SERVICES: dict[str, dict[str, Any]] = {
    "consultation": {"id": "consultation", "name": "General Consultation", "duration_min": 30, "price": 60.0},
    "dental": {"id": "dental", "name": "Dental Checkup", "duration_min": 45, "price": 95.0},
    "physio": {"id": "physio", "name": "Physiotherapy Session", "duration_min": 60, "price": 110.0},
}

DEFAULT_SLOTS = ["09:00", "11:00", "14:00", "16:00"]


class BookingRequest(BaseModel):
    """Payload for reserving a service appointment slot."""

    name: str
    email: str = "guest@example.com"
    service: str = "consultation"
    day: str
    slot: str


# Create and configure the Bookings FastAPI application instance.
def create_app(env: Mapping[str, str] | None = None) -> FastAPI:
    cfg = os.environ if env is None else env
    in_memory = cfg.get("DEMO_IN_MEMORY", "0") == "1"
    db_host, db_port = cfg.get("DB_HOST", "bookings-db"), int(cfg.get("DB_PORT", "5432"))

    bugs = BugController(BOOKINGS_BUGS, env=cfg)
    slot_locks: dict[tuple[str, str, str], str] = {}
    bookings_by_code: dict[str, dict[str, Any]] = {}
    seq = {"next_id": 501}

    app = FastAPI(title="Demo Bookings App")
    app.state.bugs = bugs
    register_bug_routes(app, bugs)

    # Verify Postgres connectivity unless running in in-memory test mode.
    def _ensure_db() -> None:
        if not in_memory and not check_tcp_dependency(db_host, db_port):
            raise HTTPException(status_code=503, detail={"status": "degraded", "deps": {"db": False}})

    # Check service and Postgres health.
    @app.get("/health")
    def health() -> dict[str, Any]:
        _ensure_db()
        return {"status": "ok", "app": "bookings", "deps": {"db": True}}

    # List bookable appointment services and prices.
    @app.get("/api/services")
    def list_services() -> dict[str, Any]:
        _ensure_db()
        return {"services": list(SERVICES.values())}

    # Return available time slots for a service and date (delayed when B15 is active).
    @app.get("/api/slots")
    def get_slots(day: str = "2099-01-15", service: str = "consultation") -> dict[str, Any]:
        _ensure_db()
        if service not in SERVICES:
            raise HTTPException(status_code=404, detail="Unknown service")
        if bugs.is_active("B15_DB_QUERY_TIMEOUT"):
            time.sleep(4.0)
        available = [s for s in DEFAULT_SLOTS if (service, day, s) not in slot_locks]
        return {"service": service, "day": day, "available": available}

    # Reserve a slot, triggering B13 (past date), B14 (500 on duplicate), or B16 (null confirmation).
    @app.post("/api/book")
    def book_slot(req: BookingRequest) -> dict[str, Any]:
        _ensure_db()
        if req.service not in SERVICES:
            raise HTTPException(status_code=404, detail="Unknown service")
        try:
            parsed_day = date.fromisoformat(req.day)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid ISO date") from exc

        if not bugs.is_active("B13_PAST_DATE_ACCEPTED") and parsed_day < date.today():
            raise HTTPException(status_code=422, detail="Cannot book a date in the past")
        if req.slot not in DEFAULT_SLOTS:
            raise HTTPException(status_code=422, detail="Invalid slot")

        key = (req.service, req.day, req.slot)
        if key in slot_locks:
            if bugs.is_active("B14_DOUBLE_BOOKING_500"):
                raise HTTPException(status_code=500, detail="Unhandled UniqueViolation on bookings_slot_key")
            raise HTTPException(status_code=409, detail="Slot already booked")

        code = f"BKG-{seq['next_id']}"
        seq["next_id"] += 1
        record = {
            "code": code,
            "name": req.name.strip(),
            "email": req.email.strip(),
            "service": req.service,
            "day": req.day,
            "slot": req.slot,
            "status": "confirmed",
        }
        slot_locks[key] = code
        bookings_by_code[code] = record

        if bugs.is_active("B16_MISSING_CONFIRMATION_CODE"):
            return {"status": "booked", "day": req.day, "slot": req.slot, "confirmation": None}
        return {
            "status": "booked",
            "day": req.day,
            "slot": req.slot,
            "confirmation": {"code": code, "guest": record["name"], "service": req.service},
        }

    # List all active and cancelled bookings.
    @app.get("/api/bookings")
    def list_bookings() -> dict[str, Any]:
        _ensure_db()
        return {"bookings": list(bookings_by_code.values())}

    # Look up a booking by confirmation code (crashes with HTTP 500 on unknown code when B18 is active).
    @app.get("/api/bookings/{code}")
    def get_booking(code: str) -> dict[str, Any]:
        _ensure_db()
        if code not in bookings_by_code:
            if bugs.is_active("B18_LOOKUP_WRONG_STATUS_500"):
                raise HTTPException(status_code=500, detail=f"Unhandled KeyError: '{code}'")
            raise HTTPException(status_code=404, detail="Booking not found")
        return bookings_by_code[code]

    # Cancel a booking and free its slot (leaks the slot lock when B17 is active).
    @app.delete("/api/bookings/{code}")
    def cancel_booking(code: str) -> dict[str, Any]:
        _ensure_db()
        record = bookings_by_code.get(code)
        if not record:
            raise HTTPException(status_code=404, detail="Booking not found")
        record["status"] = "cancelled"
        if not bugs.is_active("B17_CANCEL_LEAKS_SLOT"):
            slot_locks.pop((record["service"], record["day"], record["slot"]), None)
        return {"status": "cancelled", "code": code}

    # Reset in-memory bookings and slot locks so repeated synthetic checks stay idempotent.
    @app.post("/api/reset")
    def reset_bookings() -> dict[str, str]:
        _ensure_db()
        bookings_by_code.clear()
        slot_locks.clear()
        return {"status": "reset"}

    # Render the appointment booking, lookup, and cancellation web UI.
    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"><title>Demo Bookings</title>
  <style>
    body { font-family: system-ui, sans-serif; max-width: 820px; margin: 2rem auto; padding: 0 1rem; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 1.5rem; }
    .card { border: 1px solid #ddd; border-radius: 8px; padding: 1rem; }
  </style>
</head>
<body>
  <h1>Appointment Bookings</h1>
  <div class="grid">
    <div class="card">
      <h2>Reserve a Slot</h2>
      <form id="booking-form">
        <div><input id="guest-name" placeholder="Your name" required /></div>
        <div><input id="guest-email" placeholder="guest@example.com" required /></div>
        <div>
          <select id="booking-service">
            <option value="consultation">General Consultation ($60)</option>
            <option value="dental">Dental Checkup ($95)</option>
            <option value="physio">Physiotherapy ($110)</option>
          </select>
        </div>
        <div><input id="booking-day" type="date" value="2099-01-15" required /></div>
        <div>
          <select id="booking-slot">
            <option value="09:00">09:00</option>
            <option value="11:00">11:00</option>
            <option value="14:00">14:00</option>
            <option value="16:00">16:00</option>
          </select>
        </div>
        <button id="book-btn" type="submit">Confirm Booking</button>
      </form>
      <div id="confirmation-banner" style="margin-top:0.75rem;font-weight:600"></div>
    </div>
    <div class="card">
      <h2>Manage Bookings</h2>
      <ul id="booking-list"></ul>
    </div>
  </div>
  <script>
    async function refreshBookings() {
      const r = await fetch('/api/bookings');
      const d = await r.json();
      const ul = document.getElementById('booking-list');
      ul.innerHTML = '';
      d.bookings.forEach(b => {
        const li = document.createElement('li');
        li.innerHTML = `${b.code}: ${b.service} on ${b.day} @ ${b.slot} (${b.status}) ` +
          (b.status === 'confirmed' ? `<button data-code="${b.code}" class="cancel-btn">Cancel</button>` : '');
        ul.appendChild(li);
      });
      document.querySelectorAll('.cancel-btn').forEach(btn => btn.onclick = async () => {
        await fetch(`/api/bookings/${btn.dataset.code}`, {method: 'DELETE'});
        await refreshBookings();
      });
    }
    refreshBookings();
    document.getElementById('booking-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const payload = {
        name: document.getElementById('guest-name').value,
        email: document.getElementById('guest-email').value,
        service: document.getElementById('booking-service').value,
        day: document.getElementById('booking-day').value,
        slot: document.getElementById('booking-slot').value,
      };
      const res = await fetch('/api/book', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)
      });
      const data = await res.json();
      const banner = document.getElementById('confirmation-banner');
      if (!res.ok) {
        banner.textContent = `Error: ${data.detail}`;
        return;
      }
      banner.textContent = `Confirmed: ${data.confirmation.code.toUpperCase()}`;
      await refreshBookings();
    });
  </script>
</body>
</html>"""

    return app


app = create_app()
