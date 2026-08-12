"""stdio MCP server exposing the AC control and audit tools."""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .errors import MideaMcpError
from .runtime import Runtime, build_runtime

_LOGGER = logging.getLogger(__name__)

mcp = FastMCP(
    "midea-mcp",
    instructions=(
        "Control registered Midea air conditioners. Always call list_devices or "
        "get_device before writing. set_device_state accepts only power, mode, and "
        "target_temperature. A delivery_unknown result is not safe to retry."
    ),
)


@lru_cache(maxsize=1)
def _runtime() -> Runtime:
    return build_runtime()


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )
)
def list_devices() -> dict[str, Any]:
    """List registered logical air conditioners, bindings, routes, and cached state."""
    devices = _runtime().orchestrator.list_devices()
    return {"count": len(devices), "devices": devices}


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )
)
def get_device(device_id: str) -> dict[str, Any]:
    """Get one AC by its midea-mcp internal UUID, including capabilities."""
    try:
        return _runtime().orchestrator.get_device(device_id)
    except MideaMcpError as exc:
        return {"error": str(exc), "device_id": device_id}


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )
)
def get_device_log(
    limit: int = 50,
    device_id: str | None = None,
    event_type: str | None = None,
    field: str | None = None,
) -> dict[str, Any]:
    """Read recent command and state events, newest first; limit is 1 to 500."""
    try:
        return _runtime().orchestrator.get_device_log(
            limit=limit,
            device_id=device_id,
            event_type=event_type,
            field=field,
        )
    except ValueError as exc:
        return {"error": str(exc), "count": 0, "events": []}


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )
)
async def refresh_device(device_id: str) -> dict[str, Any]:
    """Read the actual AC state through LAN and update the local cache."""
    try:
        return await _runtime().orchestrator.refresh_device(device_id)
    except MideaMcpError as exc:
        return {"error": str(exc), "device_id": device_id}


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )
)
async def set_device_state(
    device_id: str,
    changes: dict[str, Any],
) -> dict[str, Any]:
    """Set AC desired state once; never retry an uncertain LAN write via Cloud."""
    return await _runtime().orchestrator.set_device_state(device_id, changes)


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )
)
async def discover_lan_devices(target: str | None = None) -> dict[str, Any]:
    """Scan LAN ACs and reconcile identities; target may be an IP/broadcast address."""
    try:
        return await _runtime().orchestrator.discover_lan_devices(target)
    except Exception as exc:
        _LOGGER.warning("LAN discovery failed: %s", type(exc).__name__)
        return {"error": type(exc).__name__, "count": 0, "devices": []}


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )
)
async def diagnose_device(device_id: str) -> dict[str, Any]:
    """Check bindings, encrypted credential presence, route policy, and LAN read."""
    try:
        return await _runtime().orchestrator.diagnose_device(device_id)
    except MideaMcpError as exc:
        return {"error": str(exc), "device_id": device_id}


def main() -> None:
    """Run the local single-user stdio server."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
