"""Read-only Docker MCP server (`docker_ops_read`, Tier T0 — PRD MCP-1, MCP-3, MCP-4)."""

from __future__ import annotations

from typing import Any, Protocol

import docker
from docker.errors import DockerException, NotFound
from mcp.server.mcpserver import MCPServer

from kintsugi_qa.guardrails.redaction import prepare_logs


class DockerReadBackend(Protocol):
    """Protocol abstracting read-only Docker container queries for live SDK and unit tests."""

    # List containers matching optional allowed names.
    def list_containers(self) -> list[dict[str, Any]]: ...

    # Inspect status, exit code, OOM flag, and health of a single container.
    def get_container_status(self, container: str) -> dict[str, Any]: ...

    # Fetch raw recent log output for a container.
    def get_raw_logs(self, container: str, tail: int) -> str: ...

    # Fetch a single CPU and memory snapshot for a container.
    def get_stats(self, container: str) -> dict[str, Any]: ...


class SdkDockerReadBackend:
    """Live Docker Engine read-only backend powered by `docker.from_env()`."""

    # Connect lazily to the local Docker daemon.
    def __init__(self) -> None:
        self._client: Any | None = None

    # Return or initialize the Docker SDK client.
    def _docker(self) -> Any:
        if self._client is None:
            self._client = docker.from_env()
        return self._client

    # Return name, status, and image for all containers visible on the host.
    def list_containers(self) -> list[dict[str, Any]]:
        containers = self._docker().containers.list(all=True)
        return [
            {
                "name": c.name,
                "status": c.status,
                "image": c.image.tags[0] if c.image.tags else c.short_id,
            }
            for c in containers
        ]

    # Return detailed state (running/exited/paused, exit_code, oom_killed, health) for one container.
    def get_container_status(self, container: str) -> dict[str, Any]:
        c = self._docker().containers.get(container)
        state = c.attrs.get("State", {})
        health = state.get("Health", {}).get("Status", "none")
        return {
            "name": c.name,
            "status": state.get("Status", c.status),
            "running": bool(state.get("Running", False)),
            "paused": bool(state.get("Paused", False)),
            "oom_killed": bool(state.get("OOMKilled", False)),
            "exit_code": int(state.get("ExitCode", 0)),
            "health": health,
        }

    # Fetch the last `tail` log lines decoded as UTF-8.
    def get_raw_logs(self, container: str, tail: int) -> str:
        c = self._docker().containers.get(container)
        raw: bytes = c.logs(tail=tail, timestamps=False)
        return raw.decode("utf-8", errors="replace")

    # Compute CPU% and memory usage/limit MB from a non-streaming container stats snapshot.
    def get_stats(self, container: str) -> dict[str, Any]:
        c = self._docker().containers.get(container)
        if c.status != "running":
            return {"name": c.name, "status": c.status, "cpu_percent": 0.0, "mem_mb": 0.0, "mem_limit_mb": 0.0, "mem_percent": 0.0}
        snap = c.stats(stream=False)
        mem_usage = float(snap.get("memory_stats", {}).get("usage", 0))
        mem_limit = float(snap.get("memory_stats", {}).get("limit", 0))
        cpu_delta = float(
            snap.get("cpu_stats", {}).get("cpu_usage", {}).get("total_usage", 0)
            - snap.get("precpu_stats", {}).get("cpu_usage", {}).get("total_usage", 0)
        )
        sys_delta = float(
            snap.get("cpu_stats", {}).get("system_cpu_usage", 0)
            - snap.get("precpu_stats", {}).get("system_cpu_usage", 0)
        )
        cpus = max(1, int(snap.get("cpu_stats", {}).get("online_cpus", 1)))
        cpu_pct = round((cpu_delta / sys_delta) * cpus * 100.0, 2) if sys_delta > 0 else 0.0
        mem_pct = round((mem_usage / mem_limit) * 100.0, 2) if mem_limit > 0 else 0.0
        return {
            "name": c.name,
            "status": c.status,
            "cpu_percent": max(0.0, cpu_pct),
            "mem_mb": round(mem_usage / (1024 * 1024), 2),
            "mem_limit_mb": round(mem_limit / (1024 * 1024), 2),
            "mem_percent": mem_pct,
        }


class FakeDockerBackend:
    """Deterministic in-memory Docker backend for unit tests, CI, and simulated evals."""

    # Seed fake containers with initial status, logs, and resource metrics.
    def __init__(self, containers: dict[str, dict[str, Any]] | None = None) -> None:
        self.containers: dict[str, dict[str, Any]] = containers or {}

    # List seeded fake containers.
    def list_containers(self) -> list[dict[str, Any]]:
        return [
            {"name": name, "status": info.get("status", "running"), "image": info.get("image", "demo:latest")}
            for name, info in self.containers.items()
        ]

    # Return status metadata for a seeded container or raise KeyError.
    def get_container_status(self, container: str) -> dict[str, Any]:
        if container not in self.containers:
            raise KeyError(f"Container '{container}' not found")
        info = self.containers[container]
        status = info.get("status", "running")
        return {
            "name": container,
            "status": status,
            "running": status == "running",
            "paused": status == "paused",
            "oom_killed": bool(info.get("oom_killed", False)),
            "exit_code": int(info.get("exit_code", 0)),
            "health": info.get("health", "healthy"),
        }

    # Return raw log text for a seeded container.
    def get_raw_logs(self, container: str, tail: int) -> str:
        if container not in self.containers:
            raise KeyError(f"Container '{container}' not found")
        lines = str(self.containers[container].get("logs", "")).splitlines()
        return "\n".join(lines[-tail:]) if tail > 0 else ""

    # Return CPU and memory snapshot for a seeded container.
    def get_stats(self, container: str) -> dict[str, Any]:
        if container not in self.containers:
            raise KeyError(f"Container '{container}' not found")
        info = self.containers[container]
        return {
            "name": container,
            "status": info.get("status", "running"),
            "cpu_percent": float(info.get("cpu_percent", 2.5)),
            "mem_mb": float(info.get("mem_mb", 48.0)),
            "mem_limit_mb": float(info.get("mem_limit_mb", 512.0)),
            "mem_percent": float(info.get("mem_percent", 9.38)),
        }


# Build the read-only `docker_ops_read` MCPServer with optional container allowlist enforcement.
def create_docker_read_server(
    backend: DockerReadBackend | None = None,
    allowed_containers: list[str] | None = None,
) -> MCPServer:
    active = backend or SdkDockerReadBackend()
    allowed = set(allowed_containers) if allowed_containers is not None else None
    mcp = MCPServer("docker_ops_read", instructions="Read-only Docker inspection tools (Tier T0).")

    # Check container allowlist and return a structured error dict if disallowed.
    def _check_allowed(container: str) -> dict[str, Any] | None:
        if allowed is not None and container not in allowed:
            return {"ok": False, "error": f"Container '{container}' is not in app allowlist."}
        return None

    # List allowed containers and their current lifecycle status.
    @mcp.tool(description="List configured containers and their status (read-only).")
    def list_containers() -> dict[str, Any]:
        try:
            items = active.list_containers()
            if allowed is not None:
                items = [c for c in items if c["name"] in allowed]
            return {"ok": True, "containers": items}
        except (DockerException, OSError) as exc:
            return {"ok": False, "error": f"Docker read error: {exc}"}

    # Inspect detailed status, exit code, OOM flag, and health for one container.
    @mcp.tool(description="Get status, exit_code, oom_killed, and health for one container.")
    def get_container_status(container: str) -> dict[str, Any]:
        if denied := _check_allowed(container):
            return denied
        try:
            return {"ok": True, **active.get_container_status(container)}
        except (NotFound, KeyError):
            return {"ok": False, "error": f"Container '{container}' not found."}
        except (DockerException, OSError) as exc:
            return {"ok": False, "error": f"Docker status error: {exc}"}

    # Fetch recent container logs after tailing, deduplicating, and redacting secrets/PII.
    @mcp.tool(description="Get recent truncated, deduplicated, and redacted logs for a container.")
    def get_logs(container: str, tail: int = 50) -> dict[str, Any]:
        if denied := _check_allowed(container):
            return denied
        bounded_tail = max(1, min(tail, 100))
        try:
            raw = active.get_raw_logs(container, bounded_tail)
            return {"ok": True, "container": container, "logs": prepare_logs(raw, max_lines=bounded_tail)}
        except (NotFound, KeyError):
            return {"ok": False, "error": f"Container '{container}' not found."}
        except (DockerException, OSError) as exc:
            return {"ok": False, "error": f"Docker logs error: {exc}"}

    # Fetch a single CPU% and memory usage snapshot for one container.
    @mcp.tool(description="Get CPU and memory snapshot for a container.")
    def get_stats(container: str) -> dict[str, Any]:
        if denied := _check_allowed(container):
            return denied
        try:
            return {"ok": True, **active.get_stats(container)}
        except (NotFound, KeyError):
            return {"ok": False, "error": f"Container '{container}' not found."}
        except (DockerException, OSError) as exc:
            return {"ok": False, "error": f"Docker stats error: {exc}"}

    return mcp


if __name__ == "__main__":
    create_docker_read_server().run("stdio")
