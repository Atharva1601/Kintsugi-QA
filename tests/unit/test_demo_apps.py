"""Unit tests for the 3 demo apps (shop, tasks, bookings), 18 planted bugs, and YAML configs."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from demo_app.bookings.app import BOOKINGS_BUGS
from demo_app.bookings.app import create_app as create_bookings_app
from demo_app.shop.app import SHOP_BUGS
from demo_app.shop.app import create_app as create_shop_app
from demo_app.tasks.app import TASKS_BUGS
from demo_app.tasks.app import create_app as create_tasks_app
from kintsugi_qa.config import load_app_config

pytestmark = pytest.mark.unit


SLACK_ENV = {"SLACK_APPROVER_USER_ID": "U01234567", "SLACK_CHANNEL_ID": "C01234567"}


# Verify all 3 demo app YAML configs load cleanly through AppConfig.
@pytest.mark.parametrize("cfg_file", ["shop.yaml", "tasks.yaml", "bookings.yaml"])
def test_all_three_app_configs_validate(project_root: Path, cfg_file: str) -> None:
    cfg = load_app_config(project_root / "apps" / cfg_file, env=SLACK_ENV)
    assert cfg.app == cfg_file.removesuffix(".yaml")


# Verify bugs.yaml defines all 18 planted bugs matching code definitions and journey names.
def test_bugs_catalog_matches_code_and_journeys(project_root: Path) -> None:
    catalog = yaml.safe_load((project_root / "demo_app" / "bugs.yaml").read_text(encoding="utf-8"))
    entries = catalog["bugs"]
    catalog_ids = {entry["id"] for entry in entries}
    code_ids = SHOP_BUGS | TASKS_BUGS | BOOKINGS_BUGS
    assert len(entries) == 18
    assert catalog_ids == code_ids

    journeys_by_app: dict[str, set[str]] = {}
    for app_name in ("shop", "tasks", "bookings"):
        cfg = load_app_config(project_root / "apps" / f"{app_name}.yaml", env=SLACK_ENV)
        journeys_by_app[app_name] = {j.name for j in cfg.journeys}

    for entry in entries:
        assert entry["journey"] in journeys_by_app[entry["app"]]


# Verify Shop workflows (catalog, cart, coupons, stock, orders) and planted bugs B01-B06.
def test_shop_app_and_bugs(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", lambda s: slept.append(s))

    client = TestClient(create_shop_app({"DEMO_IN_MEMORY": "1"}))
    assert client.get("/health").status_code == 200
    assert len(client.get("/api/products").json()["items"]) == 4
    assert len(client.get("/api/products?category=peripherals").json()["items"]) == 2

    # Steady-state cart + SAVE10 coupon + checkout + order history
    assert client.post("/api/cart/add", json={"item_id": "kbd-01", "quantity": 1}).status_code == 200
    cart_res = client.post("/api/coupons/apply", json={"code": "SAVE10"})
    assert cart_res.status_code == 200
    assert cart_res.json()["total"] == 90.0

    # Out-of-stock item rejected normally (409)
    assert client.post("/api/cart/add", json={"item_id": "mon-04", "quantity": 1}).status_code == 409

    # Invalid email rejected normally (422), valid email checks out cart
    assert client.post("/api/checkout", json={"email": "bad-email"}).status_code == 422
    order_res = client.post("/api/checkout", json={"email": "buyer@example.com"})
    assert order_res.status_code == 200
    assert order_res.json()["total"] == 90.0
    assert len(client.get("/api/orders").json()["orders"]) == 1

    # B01: broken checkout button flag in HTML
    client.post("/admin/bugs", json={"enable": ["B01_BROKEN_CHECKOUT_BTN"]})
    assert "const brokenBtn = true;" in client.get("/").text

    # B02: invalid email accepted
    client.post("/admin/bugs", json={"enable": ["B02_INVALID_EMAIL_ACCEPTED"]})
    assert client.post("/api/checkout", json={"email": "bad-email", "item_id": "mse-02"}).status_code == 200

    # B03: checkout returns HTTP 500
    client.post("/admin/bugs", json={"enable": ["B03_CHECKOUT_HTTP_500"]})
    assert client.post("/api/checkout", json={"email": "a@b.com", "item_id": "mse-02"}).status_code == 500
    client.post("/admin/bugs", json={"disable": ["B03_CHECKOUT_HTTP_500"]})

    # B04: slow catalog sleeps 3.5s
    client.post("/admin/bugs", json={"enable": ["B04_SLOW_CATALOG"]})
    client.get("/api/products")
    assert slept == [3.5]

    # B05: wrong cart total adds discount instead of subtracting (100 + 10 = 110)
    client.post("/admin/bugs", json={"enable": ["B05_WRONG_CART_TOTAL"]})
    wrong_order = client.post(
        "/api/checkout",
        json={"email": "a@b.com", "item_id": "kbd-01", "quantity": 1, "coupon": "SAVE10"},
    )
    assert wrong_order.status_code == 200
    assert wrong_order.json()["total"] == 110.0

    # B06: out-of-stock item allowed into cart and checkout
    client.post("/admin/bugs", json={"enable": ["B06_OUT_OF_STOCK_ALLOWED"]})
    assert client.post("/api/cart/add", json={"item_id": "mon-04", "quantity": 1}).status_code == 200
    assert client.delete("/admin/bugs").json() == {"active": []}


# Verify Tasks workflows (login, create, patch status, filter, stats, delete) and bugs B07-B12.
def test_tasks_app_and_bugs() -> None:
    client = TestClient(create_tasks_app({"DEMO_IN_MEMORY": "1"}))
    assert client.get("/health").status_code == 200

    login_res = client.post("/login", data={"username": "atharva"}, follow_redirects=False)
    assert login_res.status_code == 303
    assert login_res.headers["location"] == "/board"

    t1 = client.post("/api/tasks", json={"title": "Fix flaky test", "priority": "high", "assignee": "atharva"}).json()["task"]
    t2 = client.post("/api/tasks", json={"title": "Update docs", "priority": "low"}).json()["task"]
    assert client.patch(f"/api/tasks/{t1['id']}", json={"status": "done"}).status_code == 200

    # Steady-state status filter and stats
    assert len(client.get("/api/tasks?status=done").json()["tasks"]) == 1
    stats = client.get("/api/stats").json()
    assert stats == {"total": 2, "todo": 1, "in_progress": 0, "done": 1, "high_priority": 1}

    # B07 + B08: console.error and missing 404 asset injected on /board
    client.post("/admin/bugs", json={"enable": ["B07_CONSOLE_ERROR_ON_LOAD", "B08_MISSING_ASSET_404"]})
    board_html = client.get("/board").text
    assert "ReferenceError: boardTelemetry" in board_html
    assert "/static/missing-board-icons.js" in board_html
    assert client.get("/static/missing-board-icons.js").status_code == 404

    # B09: broken login redirect
    client.post("/admin/bugs", json={"enable": ["B09_BROKEN_LOGIN_REDIRECT"]})
    assert client.post("/login", data={"username": "atharva"}, follow_redirects=False).headers["location"] == "/404-broken-board"

    # B10: silent task drop
    client.post("/admin/bugs", json={"enable": ["B10_SILENT_TASK_DROP"]})
    assert client.post("/api/tasks", json={"title": "Dropped"}).status_code == 200
    assert client.get("/api/stats").json()["total"] == 2

    # B11: marking a task done crashes with HTTP 500
    client.post("/admin/bugs", json={"enable": ["B11_STATUS_UPDATE_500"]})
    assert client.patch(f"/api/tasks/{t2['id']}", json={"status": "done"}).status_code == 500

    # B12: status filter ignored (returns both todo and done tasks)
    client.post("/admin/bugs", json={"enable": ["B12_FILTER_IGNORES_STATUS"]})
    assert len(client.get("/api/tasks?status=done").json()["tasks"]) == 2

    assert client.delete(f"/api/tasks/{t2['id']}").status_code == 200


# Verify Bookings workflows (services, slots, book, lookup, cancel) and bugs B13-B18.
def test_bookings_app_and_bugs(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", lambda s: slept.append(s))

    client = TestClient(create_bookings_app({"DEMO_IN_MEMORY": "1"}))
    assert client.get("/health").status_code == 200
    assert len(client.get("/api/services").json()["services"]) == 3

    # Steady-state validation, booking, lookup, duplicate 409, and cancel freeing the slot
    assert client.post(
        "/api/book", json={"name": "Atharva", "service": "dental", "day": "2020-01-01", "slot": "09:00"}
    ).status_code == 422

    booked = client.post(
        "/api/book", json={"name": "Atharva", "service": "dental", "day": "2099-01-15", "slot": "09:00"}
    )
    assert booked.status_code == 200
    code = booked.json()["confirmation"]["code"]
    assert client.get(f"/api/bookings/{code}").status_code == 200
    assert client.get("/api/bookings/BKG-9999").status_code == 404

    assert client.post(
        "/api/book", json={"name": "Guest2", "service": "dental", "day": "2099-01-15", "slot": "09:00"}
    ).status_code == 409

    # Normal cancel frees 09:00 so it appears in available slots again
    assert client.delete(f"/api/bookings/{code}").status_code == 200
    assert "09:00" in client.get("/api/slots?day=2099-01-15&service=dental").json()["available"]

    # B13: past date accepted
    client.post("/admin/bugs", json={"enable": ["B13_PAST_DATE_ACCEPTED"]})
    assert client.post(
        "/api/book", json={"name": "Atharva", "service": "dental", "day": "2020-01-01", "slot": "11:00"}
    ).status_code == 200

    # B14: double booking crashes with HTTP 500 instead of 409
    b2 = client.post(
        "/api/book", json={"name": "Atharva", "service": "physio", "day": "2099-01-15", "slot": "14:00"}
    ).json()["confirmation"]["code"]
    client.post("/admin/bugs", json={"enable": ["B14_DOUBLE_BOOKING_500"]})
    assert client.post(
        "/api/book", json={"name": "Guest2", "service": "physio", "day": "2099-01-15", "slot": "14:00"}
    ).status_code == 500

    # B15: DB query timeout sleeps 4.0s
    client.post("/admin/bugs", json={"enable": ["B15_DB_QUERY_TIMEOUT"]})
    client.get("/api/slots?day=2099-01-15&service=physio")
    assert slept == [4.0]

    # B16: missing confirmation code returns confirmation=None
    client.post("/admin/bugs", json={"enable": ["B16_MISSING_CONFIRMATION_CODE"]})
    b16 = client.post(
        "/api/book", json={"name": "Atharva", "service": "physio", "day": "2099-01-15", "slot": "16:00"}
    )
    assert b16.status_code == 200
    assert b16.json()["confirmation"] is None

    # B17: cancel leaks slot lock (14:00 stays unavailable even after DELETE)
    client.post("/admin/bugs", json={"enable": ["B17_CANCEL_LEAKS_SLOT"]})
    assert client.delete(f"/api/bookings/{b2}").status_code == 200
    assert "14:00" not in client.get("/api/slots?day=2099-01-15&service=physio").json()["available"]

    # B18: unknown booking lookup crashes with HTTP 500 instead of 404
    client.post("/admin/bugs", json={"enable": ["B18_LOOKUP_WRONG_STATUS_500"]})
    assert client.get("/api/bookings/BKG-UNKNOWN").status_code == 500
