"""Post-approval write-only Docker MCP server (`docker_ops_write`, Tier T1 — PRD MCP-2)."""

from __future__ import annotations

from typing import Any, Protocol

import docker
from docker.errors import DockerException, NotFound
from mcp.server.mcpserver import MCPServer


class DockerWriteBackend(Protocol):
    """Protocol abstracting reversible T1 container actions for live Docker and unit tests."""

    # Restart a container.
    def restart_container(self, container: str) -> str: ...

    # Start a stopped container.
    def start_container(self, container: str) -> str: ...

    # Unpause a paused container.
    def unpause_container(self, container: str) -> str: ...

    # Flush application/Redis cache inside a container.
    def clear_cache(self, container: str) -> str: ...


class SdkDockerWriteBackend:
    """Live Docker SDK backend executing reversible T1 container actions."""

    # Connect lazily to Docker Engine.
    def __init__(self) -> None:
        self._client: Any | None = None

    # Return or initialize the Docker SDK client.
    def _docker(self) -> Any:
        if self._client is None:
            self._client = docker.from_env()
        return self._client

    # Restart a container with a short stop timeout.
    def restart_container(self, container: str) -> str:
        self._docker().containers.get(container).restart(timeout=5)
        return "restarted"

    # Start an exited or created container.
    def start_container(self, container: str) -> str:
        self._docker().containers.get(container).start()
        return "started"

    # Unpause a paused container.
    def unpause_container(self, container: str) -> str:
        self._docker().containers.get(container).unpause()
        return "unpaused"

    # Run `redis-cli FLUSHDB` on a Redis container to clear transient cache state.
    def clear_cache(self, container: str) -> str:
        res = self._docker().containers.get(container).exec_run(["redis-cli", "FLUSHDB"])
        if res.exit_code != 0:
            raise RuntimeError(f"clear_cache exited with {res.exit_code}")
        return "cache_cleared"


class FakeDockerWriteBackend:
    """Deterministic in-memory write backend recording executed T1 actions for tests and evals."""

    # Initialize empty executed-actions log and optional shared container state dict.
    def __init__(self, containers: dict[str, dict[str, Any]] | None = None) -> None:
        self.containers = containers if containers is not None else {}
        self.executed: list[tuple[str, str]] = []

    # Record restart and set fake container status to running.
    def restart_container(self, container: str) -> str:
        if self.containers and container not in self.containers:
            raise KeyError(container)
        self.executed.append(("restart_container", container))
        if container in self.containers:
            self.containers[container]["status"] = "running"
            self.containers[container]["oom_killed"] = False
        return "restarted"

    # Record start and set fake container status to running.
    def start_container(self, container: str) -> str:
        if self.containers and container not in self.containers:
            raise KeyError(container)
        self.executed.append(("start_container", container))
        if container in self.containers:
            self.containers[container]["status"] = "running"
        return "started"

    # Record unpause and set fake container status to running.
    def unpause_container(self, container: str) -> str:
        if self.containers and container not in self.containers:
            raise KeyError(container)
        self.executed.append(("unpause_container", container))
        if container in self.containers:
            self.containers[container]["status"] = "running"
        return "unpaused"

    # Record cache clear on target container.
    def clear_cache(self, container: str) -> str:
        if self.containers and container not in self.containers:
            raise KeyError(container)
        self.executed.append(("clear_cache", container))
        return "cache_cleared"


# Build the isolated `docker_ops_write` MCPServer callable ONLY by the post-approval executor.
def create_docker_write_server(
    backend: DockerWriteBackend | None = None,
    allowed_containers: list[str] | None = None,
) -> MCPServer:
    active = backend or SdkDockerWriteBackend()
    allowed = set(allowed_containers) if allowed_containers is not None else None
    mcp = MCPServer("docker_ops_write", instructions="Post-approval reversible Docker write tools (Tier T1).")

    # Run a write operation only if the container is in the configured allowlist.
    def _run(action_fn: Any, container: str) -> dict[str, Any]:
        if allowed is not None and container not in allowed:
            return {"ok": False, "error": f"Container '{container}' is not in app allowlist."}
        try:
            status = action_fn(container)
            return {"ok": True, "container": container, "result": status}
        except (NotFound, KeyError):
            return {"ok": False, "error": f"Container '{container}' not found."}
        except (DockerException, RuntimeError, OSError) as exc:
            return {"ok": False, "error": f"Docker write error: {exc}"}

    # Restart an allowlisted container.
    @mcp.tool(description="Restart an allowlisted container after human approval.")
    def restart_container(container: str) -> dict[str, Any]:
        return _run(active.restart_container, container)

    # Start a stopped allowlisted container.
    @mcp.tool(description="Start a stopped allowlisted container after human approval.")
    def start_container(container: str) -> dict[str, Any]:
        return _run(active.start_container, container)

    # Unpause a paused allowlisted container.
    @mcp.tool(description="Unpause a paused allowlisted container after human approval.")
    def unpause_container(container: str) -> dict[str, Any]:
        return _run(active.unpause_container, container)

    # Clear transient cache on an allowlisted Redis container.
    @mcp.tool(description="Flush transient cache on an allowlisted container after human approval.")
    def clear_cache(container: str) -> dict[str, Any]:
        return _run(active.clear_cache, container)

    return mcp


if __name__ == "__main__":
    create_docker_write_server().run("stdio")
