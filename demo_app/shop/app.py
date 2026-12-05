"""Shop demo app (port 8001): Storefront, cart, coupons & checkout with bugs B01-B06."""

from __future__ import annotations

import os
import time
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from demo_app.common import BugController, check_tcp_dependency, register_bug_routes

SHOP_BUGS = {
    "B01_BROKEN_CHECKOUT_BTN",
    "B02_INVALID_EMAIL_ACCEPTED",
    "B03_CHECKOUT_HTTP_500",
    "B04_SLOW_CATALOG",
    "B05_WRONG_CART_TOTAL",
    "B06_OUT_OF_STOCK_ALLOWED",
}

INITIAL_CATALOG: list[dict[str, Any]] = [
    {"id": "kbd-01", "name": "Mechanical Keyboard", "category": "peripherals", "price": 100.0, "stock": 5},
    {"id": "mse-02", "name": "Wireless Mouse", "category": "peripherals", "price": 50.0, "stock": 8},
    {"id": "hub-03", "name": "USB-C Dock", "category": "accessories", "price": 80.0, "stock": 3},
    {"id": "mon-04", "name": "4K Studio Display", "category": "displays", "price": 400.0, "stock": 0},
]

COUPONS: dict[str, float] = {"SAVE10": 0.10, "WELCOME20": 0.20}


class CartItemRequest(BaseModel):
    """Payload to add an item to the shopping cart."""

    item_id: str
    quantity: int = Field(default=1, ge=1, le=20)


class CouponRequest(BaseModel):
    """Payload to apply a discount coupon code."""

    code: str


class CheckoutRequest(BaseModel):
    """Payload to place an order from the current cart or direct item."""

    email: str
    item_id: str | None = None
    quantity: int = Field(default=1, ge=1, le=20)
    coupon: str | None = None


# Create and configure the Shop FastAPI application instance.
def create_app(env: Mapping[str, str] | None = None) -> FastAPI:
    cfg = os.environ if env is None else env
    in_memory = cfg.get("DEMO_IN_MEMORY", "0") == "1"
    db_host, db_port = cfg.get("DB_HOST", "shop-db"), int(cfg.get("DB_PORT", "5432"))
    redis_host, redis_port = cfg.get("REDIS_HOST", "shop-redis"), int(cfg.get("REDIS_PORT", "6379"))

    bugs = BugController(SHOP_BUGS, env=cfg)
    catalog = {item["id"]: dict(item) for item in INITIAL_CATALOG}
    cart: dict[str, int] = {}
    active_coupon: dict[str, str | None] = {"code": None}
    orders: list[dict[str, Any]] = []

    app = FastAPI(title="Demo Shop App")
    app.state.bugs = bugs
    register_bug_routes(app, bugs)

    # Verify Postgres and Redis connectivity unless running in in-memory test mode.
    def _ensure_deps() -> dict[str, bool]:
        deps = (
            {"db": True, "redis": True}
            if in_memory
            else {
                "db": check_tcp_dependency(db_host, db_port),
                "redis": check_tcp_dependency(redis_host, redis_port),
            }
        )
        if not all(deps.values()):
            raise HTTPException(status_code=503, detail={"status": "degraded", "deps": deps})
        return deps

    # Calculate subtotal, discount, and final total (flips discount sign when B05 is active).
    def _compute_totals(items: list[tuple[dict[str, Any], int]], coupon_code: str | None) -> dict[str, float]:
        subtotal = round(sum(float(prod["price"]) * qty for prod, qty in items), 2)
        rate = COUPONS.get((coupon_code or "").upper(), 0.0)
        discount = round(subtotal * rate, 2)
        total = round(subtotal + discount if bugs.is_active("B05_WRONG_CART_TOTAL") else subtotal - discount, 2)
        return {"subtotal": subtotal, "discount": discount, "total": total}

    # Check service and backing dependency health.
    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "app": "shop", "deps": _ensure_deps()}

    # Reset catalog stock, cart, and coupon state so repeated synthetic journeys stay idempotent.
    @app.post("/api/reset")
    def reset_shop() -> dict[str, str]:
        _ensure_deps()
        catalog.clear()
        catalog.update({item["id"]: dict(item) for item in INITIAL_CATALOG})
        cart.clear()
        active_coupon["code"] = None
        return {"status": "reset"}

    # List catalog items with optional category filter (delayed when B04 is active).
    @app.get("/api/products")
    def list_products(category: str | None = None) -> dict[str, Any]:
        _ensure_deps()
        if bugs.is_active("B04_SLOW_CATALOG"):
            time.sleep(3.5)
        items = [p for p in catalog.values() if category is None or p["category"] == category]
        return {"items": items}

    # Return current cart contents and computed totals.
    @app.get("/api/cart")
    def get_cart() -> dict[str, Any]:
        _ensure_deps()
        pairs = [(catalog[iid], qty) for iid, qty in cart.items() if iid in catalog]
        totals = _compute_totals(pairs, active_coupon["code"])
        return {
            "items": [{"item_id": p["id"], "name": p["name"], "quantity": q, "price": p["price"]} for p, q in pairs],
            "coupon": active_coupon["code"],
            **totals,
        }

    # Add an item to the cart, enforcing stock limits unless B06 is active.
    @app.post("/api/cart/add")
    def add_to_cart(req: CartItemRequest) -> dict[str, Any]:
        _ensure_deps()
        product = catalog.get(req.item_id)
        if not product:
            raise HTTPException(status_code=404, detail="Item not found")
        new_qty = cart.get(req.item_id, 0) + req.quantity
        if not bugs.is_active("B06_OUT_OF_STOCK_ALLOWED") and new_qty > int(product["stock"]):
            raise HTTPException(status_code=409, detail="Insufficient stock")
        cart[req.item_id] = new_qty
        return get_cart()

    # Apply a promotional coupon code to the active cart.
    @app.post("/api/coupons/apply")
    def apply_coupon(req: CouponRequest) -> dict[str, Any]:
        _ensure_deps()
        code = req.code.strip().upper()
        if code not in COUPONS:
            raise HTTPException(status_code=404, detail="Invalid coupon code")
        active_coupon["code"] = code
        return get_cart()

    # Clear all items and active coupons from the cart.
    @app.delete("/api/cart")
    def clear_cart() -> dict[str, Any]:
        _ensure_deps()
        cart.clear()
        active_coupon["code"] = None
        return {"status": "cleared"}

    # Place an order from cart or direct item, triggering B02, B03, B05, or B06 when active.
    @app.post("/api/checkout")
    def checkout(req: CheckoutRequest) -> dict[str, Any]:
        _ensure_deps()
        if bugs.is_active("B03_CHECKOUT_HTTP_500"):
            raise HTTPException(status_code=500, detail="Unhandled payment gateway crash")
        if not bugs.is_active("B02_INVALID_EMAIL_ACCEPTED") and (
            "@" not in req.email or "." not in req.email.split("@")[-1]
        ):
            raise HTTPException(status_code=422, detail="Invalid email address")

        line_items: dict[str, int] = {req.item_id: req.quantity} if req.item_id else dict(cart)
        if not line_items:
            raise HTTPException(status_code=400, detail="Cart is empty")

        pairs: list[tuple[dict[str, Any], int]] = []
        for iid, qty in line_items.items():
            prod = catalog.get(iid)
            if not prod:
                raise HTTPException(status_code=404, detail=f"Item '{iid}' not found")
            if not bugs.is_active("B06_OUT_OF_STOCK_ALLOWED") and qty > int(prod["stock"]):
                raise HTTPException(status_code=409, detail=f"Item '{iid}' is out of stock")
            pairs.append((prod, qty))

        for prod, qty in pairs:
            prod["stock"] = max(0, int(prod["stock"]) - qty)

        coupon_used = req.coupon or active_coupon["code"]
        totals = _compute_totals(pairs, coupon_used)
        order = {
            "order_id": f"ORD-{len(orders) + 1001}",
            "email": req.email,
            "items": [{"item_id": p["id"], "quantity": q} for p, q in pairs],
            "coupon": coupon_used,
            **totals,
        }
        orders.append(order)
        if not req.item_id:
            cart.clear()
            active_coupon["code"] = None
        return order

    # Return all placed orders.
    @app.get("/api/orders")
    def list_orders() -> dict[str, Any]:
        _ensure_deps()
        return {"orders": orders}

    # Render the storefront, cart, coupon, and checkout web UI.
    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        broken_btn = "true" if bugs.is_active("B01_BROKEN_CHECKOUT_BTN") else "false"
        return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"><title>Kintsugi Demo Shop</title>
  <style>
    body {{ font-family: system-ui, sans-serif; max-width: 820px; margin: 2rem auto; padding: 0 1rem; }}
    .grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 1.5rem; }}
    .card {{ border: 1px solid #ddd; border-radius: 8px; padding: 1rem; }}
    button {{ cursor: pointer; padding: 0.4rem 0.8rem; }}
  </style>
</head>
<body>
  <h1>Demo Shop</h1>
  <div class="grid">
    <div class="card">
      <h2>Catalog</h2>
      <ul id="catalog"></ul>
    </div>
    <div class="card">
      <h2>Cart &amp; Checkout</h2>
      <div id="cart-summary">Cart empty ($0.00)</div>
      <div style="margin:0.75rem 0">
        <input id="coupon-code" placeholder="Coupon (SAVE10)" />
        <button id="apply-coupon-btn" type="button">Apply</button>
      </div>
      <form id="checkout-form">
        <input id="email" name="email" placeholder="you@example.com" required />
        <button id="checkout-btn" type="submit">Place Order</button>
      </form>
      <div id="result" style="margin-top:0.75rem;font-weight:600"></div>
    </div>
  </div>
  <script>
    const brokenBtn = {broken_btn};
    async function refreshAll() {{
      const [pRes, cRes] = await Promise.all([fetch('/api/products'), fetch('/api/cart')]);
      const pData = await pRes.json(), cData = await cRes.json();
      const ul = document.getElementById('catalog');
      ul.innerHTML = '';
      pData.items.forEach(i => {{
        const li = document.createElement('li');
        li.innerHTML = `${{i.name}} ($${{i.price}}) [stock: ${{i.stock}}] <button data-id="${{i.id}}" class="add-btn">Add</button>`;
        ul.appendChild(li);
      }});
      document.querySelectorAll('.add-btn').forEach(b => b.onclick = async () => {{
        const r = await fetch('/api/cart/add', {{
          method: 'POST', headers: {{'Content-Type': 'application/json'}},
          body: JSON.stringify({{item_id: b.dataset.id, quantity: 1}})
        }});
        if (!r.ok) document.getElementById('result').textContent = `Error: ${{(await r.json()).detail}}`;
        await refreshAll();
      }});
      document.getElementById('cart-summary').textContent =
        `Items: ${{cData.items.length}} | Subtotal: $${{cData.subtotal}} | Total: $${{cData.total}}`;
    }}
    refreshAll();
    document.getElementById('apply-coupon-btn').onclick = async () => {{
      const code = document.getElementById('coupon-code').value;
      const r = await fetch('/api/coupons/apply', {{
        method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{code}})
      }});
      if (!r.ok) document.getElementById('result').textContent = `Error: ${{(await r.json()).detail}}`;
      await refreshAll();
    }};
    document.getElementById('checkout-form').addEventListener('submit', async (e) => {{
      e.preventDefault();
      if (brokenBtn) return;
      const email = document.getElementById('email').value;
      const res = await fetch('/api/checkout', {{
        method: 'POST', headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{email}})
      }});
      const data = await res.json();
      document.getElementById('result').textContent = res.ok
        ? `Order confirmed: ${{data.order_id}} ($${{data.total}})`
        : `Error: ${{data.detail}}`;
      await refreshAll();
    }});
  </script>
</body>
</html>"""

    return app


app = create_app()
