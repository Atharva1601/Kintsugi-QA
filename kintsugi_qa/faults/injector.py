"""Chaos fault catalog loader and local/staging fault injector (PRD BRK-2, Day 19)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

import docker
import httpx
import yaml
from pydantic import BaseModel


class FaultSpec(BaseModel):
    """Typed ground-truth fault definition from `faults.yaml`."""

    id: str
    app: str
    mechanism: str
    target: str
    base_url: str | None = None
    description: str
    expected_cause_keywords: list[str]
    expected_action: str
    expected_target: str | None = None
    fixable: bool


class FaultOps(Protocol):
    """Pluggable execution primitives for injecting and restoring faults."""

    # Kill a running container abruptly.
    def kill_container(self, name: str) -> None: ...

    # Stop a running container gracefully.
    def stop_container(self, name: str) -> None: ...

    # Start a stopped/exited container.
    def start_container(self, name: str) -> None: ...

    # Pause a running container's processes.
    def pause_container(self, name: str) -> None: ...

    # Unpause a paused container.
    def unpause_container(self, name: str) -> None: ...

    # Enable or disable an application-level planted bug over HTTP.
    def toggle_app_bug(self, base_url: str, bug_id: str, enable: bool) -> None: ...


class LiveFaultOps:
    """Real Docker SDK + HTTP `/admin/bugs` fault operations for local `kintsugi break` runs."""

    # Connect lazily to Docker Engine.
    def __init__(self) -> None:
        self._client: Any | None = None

    # Return or initialize the Docker SDK client.
    def _docker(self) -> Any:
        if self._client is None:
            self._client = docker.from_env()
        return self._client

    # Send SIGKILL to a Docker container.
    def kill_container(self, name: str) -> None:
        self._docker().containers.get(name).kill()

    # Stop a Docker container.
    def stop_container(self, name: str) -> None:
        self._docker().containers.get(name).stop(timeout=3)

    # Start a Docker container.
    def start_container(self, name: str) -> None:
        self._docker().containers.get(name).start()

    # Pause a Docker container.
    def pause_container(self, name: str) -> None:
        self._docker().containers.get(name).pause()

    # Unpause a Docker container.
    def unpause_container(self, name: str) -> None:
        self._docker().containers.get(name).unpause()

    # Toggle a planted bug via `POST /admin/bugs` on a demo app.
    def toggle_app_bug(self, base_url: str, bug_id: str, enable: bool) -> None:
        key = "enable" if enable else "disable"
        httpx.post(f"{base_url.rstrip('/')}/admin/bugs", json={key: [bug_id]}, timeout=5.0).raise_for_status()


# Load and validate all 10 FaultSpec entries from `faults.yaml`.
def load_faults_catalog(path: str | Path | None = None) -> list[FaultSpec]:
    target = Path(path) if path is not None else (Path(__file__).parent / "faults.yaml")
    raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    return [FaultSpec.model_validate(item) for item in raw.get("faults", [])]


class FaultInjector:
    """Injects and restores catalog faults for local resilience testing and Suite S2 evals."""

    # Initialize injector with catalog map and FaultOps implementation.
    def __init__(self, catalog: list[FaultSpec] | None = None, ops: FaultOps | None = None) -> None:
        specs = catalog if catalog is not None else load_faults_catalog()
        self.faults: dict[str, FaultSpec] = {f.id: f for f in specs}
        self._ops: FaultOps = ops or LiveFaultOps()

    # Inject a single fault by ID and return its FaultSpec.
    def inject(self, fault_id: str) -> FaultSpec:
        spec = self.faults[fault_id]
        if spec.mechanism in {"docker_kill", "docker_oom_sim"}:
            self._ops.kill_container(spec.target)
        elif spec.mechanism == "docker_stop":
            self._ops.stop_container(spec.target)
        elif spec.mechanism == "docker_pause":
            self._ops.pause_container(spec.target)
        elif spec.mechanism == "app_bug" and spec.base_url:
            self._ops.toggle_app_bug(spec.base_url, spec.target, enable=True)
        return spec

    # Restore steady state after a fault trial so subsequent trials start clean.
    def restore(self, fault_id: str) -> None:
        spec = self.faults[fault_id]
        if spec.mechanism in {"docker_kill", "docker_oom_sim", "docker_stop"}:
            self._ops.start_container(spec.target)
        elif spec.mechanism == "docker_pause":
            self._ops.unpause_container(spec.target)
        elif spec.mechanism == "app_bug" and spec.base_url:
            self._ops.toggle_app_bug(spec.base_url, spec.target, enable=False)
