"""Tasks demo app (port 8002): Kanban task board & stats with planted bugs B07-B12."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any, Literal

from fastapi import FastAPI, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

from demo_app.common import BugController, check_tcp_dependency, register_bug_routes

TASKS_BUGS = {
    "B07_CONSOLE_ERROR_ON_LOAD",
    "B08_MISSING_ASSET_404",
    "B09_BROKEN_LOGIN_REDIRECT",
    "B10_SILENT_TASK_DROP",
    "B11_STATUS_UPDATE_500",
    "B12_FILTER_IGNORES_STATUS",
}

TaskStatus = Literal["todo", "in_progress", "done"]
TaskPriority = Literal["low", "medium", "high"]


class TaskCreate(BaseModel):
    """Payload for creating a new task on the board."""

    title: str
    priority: TaskPriority = "medium"
    assignee: str = "unassigned"


class TaskPatch(BaseModel):
    """Payload for updating task status or priority."""

    status: TaskStatus | None = None
    priority: TaskPriority | None = None


# Create and configure the Tasks FastAPI application instance.
def create_app(env: Mapping[str, str] | None = None) -> FastAPI:
    cfg = os.environ if env is None else env
    in_memory = cfg.get("DEMO_IN_MEMORY", "0") == "1"
    redis_host, redis_port = cfg.get("REDIS_HOST", "tasks-redis"), int(cfg.get("REDIS_PORT", "6379"))

    bugs = BugController(TASKS_BUGS, env=cfg)
    tasks_store: dict[int, dict[str, Any]] = {}
    seq = {"next_id": 1}

    app = FastAPI(title="Demo Tasks App")
    app.state.bugs = bugs
    register_bug_routes(app, bugs)

    # Verify Redis connectivity unless running in in-memory test mode.
    def _ensure_redis() -> None:
        if not in_memory and not check_tcp_dependency(redis_host, redis_port):
            raise HTTPException(status_code=503, detail={"status": "degraded", "deps": {"redis": False}})

    # Check service and Redis health.
    @app.get("/health")
    def health() -> dict[str, Any]:
        _ensure_redis()
        return {"status": "ok", "app": "tasks", "deps": {"redis": True}}

    # Handle user login and redirect to `/board` (or broken route when B09 is active).
    @app.post("/login")
    def login(username: str = Form(...)) -> RedirectResponse:
        if not username.strip():
            raise HTTPException(status_code=422, detail="Username required")
        target = "/404-broken-board" if bugs.is_active("B09_BROKEN_LOGIN_REDIRECT") else "/board"
        return RedirectResponse(url=target, status_code=303)

    # List tasks with optional status and priority filters (status ignored when B12 is active).
    @app.get("/api/tasks")
    def list_tasks(status: TaskStatus | None = None, priority: TaskPriority | None = None) -> dict[str, Any]:
        _ensure_redis()
        items = list(tasks_store.values())
        if status is not None and not bugs.is_active("B12_FILTER_IGNORES_STATUS"):
            items = [t for t in items if t["status"] == status]
        if priority is not None:
            items = [t for t in items if t["priority"] == priority]
        return {"tasks": items}

    # Create a new task (silently dropped when B10_SILENT_TASK_DROP is active).
    @app.post("/api/tasks")
    def add_task(payload: TaskCreate) -> dict[str, Any]:
        _ensure_redis()
        title = payload.title.strip()
        if not title:
            raise HTTPException(status_code=422, detail="Title cannot be empty")
        if bugs.is_active("B10_SILENT_TASK_DROP"):
            return {"status": "accepted", "task": None}
        tid = seq["next_id"]
        seq["next_id"] += 1
        task = {
            "id": tid,
            "title": title,
            "status": "todo",
            "priority": payload.priority,
            "assignee": payload.assignee.strip() or "unassigned",
        }
        tasks_store[tid] = task
        return {"status": "created", "task": task}

    # Update task status or priority (crashes with HTTP 500 on 'done' when B11 is active).
    @app.patch("/api/tasks/{task_id}")
    def update_task(task_id: int, patch: TaskPatch) -> dict[str, Any]:
        _ensure_redis()
        task = tasks_store.get(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found")
        if patch.status == "done" and bugs.is_active("B11_STATUS_UPDATE_500"):
            raise HTTPException(status_code=500, detail="Unhandled Redis stream publish error on completion")
        if patch.status is not None:
            task["status"] = patch.status
        if patch.priority is not None:
            task["priority"] = patch.priority
        return {"status": "updated", "task": task}

    # Delete a task by ID.
    @app.delete("/api/tasks/{task_id}")
    def delete_task(task_id: int) -> dict[str, Any]:
        _ensure_redis()
        if task_id not in tasks_store:
            raise HTTPException(status_code=404, detail="Task not found")
        del tasks_store[task_id]
        return {"status": "deleted", "id": task_id}

    # Return summary counts across statuses and high-priority items.
    @app.get("/api/stats")
    def board_stats() -> dict[str, int]:
        _ensure_redis()
        items = list(tasks_store.values())
        return {
            "total": len(items),
            "todo": sum(1 for t in items if t["status"] == "todo"),
            "in_progress": sum(1 for t in items if t["status"] == "in_progress"),
            "done": sum(1 for t in items if t["status"] == "done"),
            "high_priority": sum(1 for t in items if t["priority"] == "high"),
        }

    # Render the login landing page.
    @app.get("/", response_class=HTMLResponse)
    def login_page() -> str:
        return """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Demo Tasks - Login</title></head>
<body style="font-family:system-ui,sans-serif;max-width:420px;margin:3rem auto">
  <h1>Team Tasks Login</h1>
  <form id="login-form" method="post" action="/login">
    <input id="username" name="username" placeholder="Username" required />
    <button id="login-btn" type="submit">Sign In</button>
  </form>
</body>
</html>"""

    # Render the Kanban board UI (injecting B07 console error or B08 missing asset when active).
    @app.get("/board", response_class=HTMLResponse)
    def board_page() -> str:
        asset_tag = (
            '<script src="/static/missing-board-icons.js"></script>'
            if bugs.is_active("B08_MISSING_ASSET_404")
            else ""
        )
        console_err = (
            "console.error('Uncaught ReferenceError: boardTelemetry is not defined');"
            if bugs.is_active("B07_CONSOLE_ERROR_ON_LOAD")
            else ""
        )
        return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"><title>Demo Tasks - Board</title>{asset_tag}
  <style>
    body {{ font-family: system-ui, sans-serif; max-width: 820px; margin: 2rem auto; padding: 0 1rem; }}
    .bar {{ display: flex; gap: 0.75rem; align-items: center; margin-bottom: 1rem; }}
    li {{ padding: 0.4rem 0; border-bottom: 1px solid #eee; }}
  </style>
</head>
<body>
  <h1>Task Board</h1>
  <div id="stats-bar" class="bar"></div>
  <form id="task-form" class="bar">
    <input id="task-title" placeholder="New task title" required />
    <select id="task-priority">
      <option value="medium">Medium</option>
      <option value="high">High</option>
      <option value="low">Low</option>
    </select>
    <input id="task-assignee" placeholder="Assignee" />
    <button id="add-task-btn" type="submit">Add Task</button>
  </form>
  <div class="bar">
    <label>Filter:</label>
    <select id="status-filter">
      <option value="">All</option>
      <option value="todo">To Do</option>
      <option value="in_progress">In Progress</option>
      <option value="done">Done</option>
    </select>
  </div>
  <div id="board-error" style="color:#b00020;font-weight:600"></div>
  <ul id="task-list"></ul>
  <script>
    {console_err}
    async function refreshBoard() {{
      const filter = document.getElementById('status-filter').value;
      const qs = filter ? `?status=${{filter}}` : '';
      const [tRes, sRes] = await Promise.all([fetch(`/api/tasks${{qs}}`), fetch('/api/stats')]);
      const tData = await tRes.json(), sData = await sRes.json();
      document.getElementById('stats-bar').textContent =
        `Total: ${{sData.total}} | Todo: ${{sData.todo}} | Done: ${{sData.done}} | High Priority: ${{sData.high_priority}}`;
      const ul = document.getElementById('task-list');
      ul.innerHTML = '';
      tData.tasks.forEach(t => {{
        const li = document.createElement('li');
        li.className = 'task-item';
        li.innerHTML = `[${{t.priority}}] <b>${{t.title}}</b> (${{t.status}}) - ${{t.assignee}} ` +
          `<button data-id="${{t.id}}" class="done-btn">Mark Done</button>`;
        ul.appendChild(li);
      }});
      document.querySelectorAll('.done-btn').forEach(b => b.onclick = async () => {{
        const r = await fetch(`/api/tasks/${{b.dataset.id}}`, {{
          method: 'PATCH', headers: {{'Content-Type': 'application/json'}},
          body: JSON.stringify({{status: 'done'}})
        }});
        if (!r.ok) document.getElementById('board-error').textContent = `Error: ${{(await r.json()).detail}}`;
        await refreshBoard();
      }});
    }}
    refreshBoard();
    document.getElementById('status-filter').onchange = refreshBoard;
    document.getElementById('task-form').addEventListener('submit', async (e) => {{
      e.preventDefault();
      const title = document.getElementById('task-title').value;
      const priority = document.getElementById('task-priority').value;
      const assignee = document.getElementById('task-assignee').value || 'unassigned';
      await fetch('/api/tasks', {{
        method: 'POST', headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{title, priority, assignee}})
      }});
      document.getElementById('task-title').value = '';
      await refreshBoard();
    }});
  </script>
</body>
</html>"""

    return app


app = create_app()
