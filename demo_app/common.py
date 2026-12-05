"""Shared planted-bug controller and dependency checks for the demo apps."""

from __future__ import annotations

import os
import socket
from collections.abc import Mapping

from fastapi import APIRouter, FastAPI, HTTPException
from pydantic import BaseModel


class BugUpdate(BaseModel):
    """Payload to enable or disable planted bugs at runtime."""

    enable: list[str] = []
    disable: list[str] = []


class BugController:
    """Manages toggleable planted bugs initialized from env vars (`ACTIVE_BUGS` or `BUG_<ID>=1`)."""

    # Initialize active bugs from environment variables for a given set of valid bug IDs.
    def __init__(self, valid_bugs: set[str], env: Mapping[str, str] | None = None) -> None:
        source = os.environ if env is None else env
        self.valid_bugs = frozenset(valid_bugs)
        raw_list = {b.strip() for b in source.get("ACTIVE_BUGS", "").split(",") if b.strip()}
        flag_list = {
            b for b in self.valid_bugs if source.get(f"BUG_{b}", "").lower() in {"1", "true", "yes"}
        }
        self._env_defaults = (raw_list | flag_list) & self.valid_bugs
        self._active: set[str] = set(self._env_defaults)

    # Return True if the given planted bug ID is currently active.
    def is_active(self, bug_id: str) -> bool:
        return bug_id in self._active

    # Return a sorted list of currently active bug IDs.
    def active_list(self) -> list[str]:
        return sorted(self._active)

    # Enable and/or disable specific bug IDs, raising ValueError on unknown IDs.
    def update(self, enable: list[str] | None = None, disable: list[str] | None = None) -> list[str]:
        to_enable = set(enable or [])
        to_disable = set(disable or [])
        unknown = (to_enable | to_disable) - self.valid_bugs
        if unknown:
            raise ValueError(f"Unknown bug ID(s): {sorted(unknown)}")
        self._active |= to_enable
        self._active -= to_disable
        return self.active_list()

    # Reset active bugs back to the initial environment defaults.
    def reset(self) -> list[str]:
        self._active = set(self._env_defaults)
        return self.active_list()


# Check whether a TCP host:port is reachable within timeout_seconds.
def check_tcp_dependency(host: str, port: int, timeout_seconds: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout_seconds):
            return True
    except OSError:
        return False


# Mount `/admin/bugs` routes on a FastAPI app for inspecting and toggling planted bugs.
def register_bug_routes(app: FastAPI, bugs: BugController) -> None:
    router = APIRouter(prefix="/admin/bugs", tags=["bugs"])

    # List active and available planted bugs for this app.
    @router.get("")
    def get_bugs() -> dict[str, list[str]]:
        return {"active": bugs.active_list(), "available": sorted(bugs.valid_bugs)}

    # Enable or disable planted bugs at runtime during eval runs.
    @router.post("")
    def update_bugs(payload: BugUpdate) -> dict[str, list[str]]:
        try:
            active = bugs.update(enable=payload.enable, disable=payload.disable)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"active": active}

    # Reset planted bugs back to environment-variable defaults.
    @router.delete("")
    def reset_bugs() -> dict[str, list[str]]:
        return {"active": bugs.reset()}

    app.include_router(router)
