# Demo Target Applications (`shop`, `tasks`, `bookings`)

Three isolated web applications with realistic multi-step workflows and **18 toggleable planted bugs** (6 per app) used to evaluate Kintsugi-QA's **Break**, **Watch**, and **Heal** loops.

| App | Host URL | Key Features | Containers | Planted Bugs |
|---|---|---|---|---|
| **Shop** | `http://localhost:8001` | Category catalog, cart, coupons (`SAVE10`/`WELCOME20`), stock enforcement, order history | `shop-api`, `shop-db`, `shop-redis` | `B01`–`B06` |
| **Tasks** | `http://localhost:8002` | Login/redirect, Kanban statuses (`todo`/`in_progress`/`done`), priorities, filters, stats bar | `tasks-api`, `tasks-redis` | `B07`–`B12` |
| **Bookings** | `http://localhost:8003` | Multi-service slots (`consultation`/`dental`/`physio`), booking lookup, cancellation & slot release | `bookings-api`, `bookings-db` | `B13`–`B18` |

## Running with Docker Compose

```powershell
# Start all 3 apps:
docker compose up -d --build

# Or start just one app (Compose automatically brings up its backing DB/Redis):
docker compose up -d --build shop-api
```

## Toggling Planted Bugs

1. **Via environment variables at startup:**
   ```powershell
   $env:SHOP_BUGS="B03_CHECKOUT_HTTP_500,B05_WRONG_CART_TOTAL"
   docker compose up -d shop-api
   ```
2. **At runtime via `/admin/bugs`:**
   ```powershell
   curl -X POST http://localhost:8001/admin/bugs -H "Content-Type: application/json" -d '{"enable": ["B05_WRONG_CART_TOTAL"]}'
   curl -X DELETE http://localhost:8001/admin/bugs
   ```

See `demo_app/bugs.yaml` for the full 18-bug ground-truth catalog.
