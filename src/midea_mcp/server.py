"""stdio MCP server exposing the AC control and audit tools."""

from __future__ import annotations

import logging
from enum import StrEnum
from functools import lru_cache
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from .errors import MideaMcpError
from .runtime import Runtime, build_runtime

_LOGGER = logging.getLogger(__name__)


class ACMode(StrEnum):
    """Writable air-conditioner mode values."""

    OFF = "off"
    AUTO = "auto"
    COOL = "cool"
    DRY = "dry"
    HEAT = "heat"
    FAN_ONLY = "fan_only"


_MODE_ALIASES = {
    "关": ACMode.OFF,
    "关机": ACMode.OFF,
    "自动": ACMode.AUTO,
    "制冷": ACMode.COOL,
    "除湿": ACMode.DRY,
    "制热": ACMode.HEAT,
    "加热": ACMode.HEAT,
    "送风": ACMode.FAN_ONLY,
}


class ACChanges(BaseModel):
    """Desired AC state changes accepted by set_device_state."""

    model_config = ConfigDict(extra="allow")

    power: bool | None = Field(
        default=None,
        description=(
            "Power on/off. power=false cannot be combined with mode or "
            "target_temperature."
        ),
    )
    mode: ACMode | None = Field(
        default=None,
        description=(
            "AC mode: off, auto, cool, dry, heat (制热), fan_only. Chinese names "
            "such as 制热 are also accepted."
        ),
    )
    target_temperature: float | None = Field(
        default=None,
        description="Target temperature in °C, 17-30, 0.5 °C steps.",
    )
    fresh_air: bool | None = Field(
        default=None, strict=True, description="新风开关 (cloud). Send alone."
    )
    aux_heat: bool | None = Field(
        default=None,
        validation_alias=AliasChoices("aux_heat", "ptc", "electric_heat"),
        description=(
            "Electric auxiliary heat / PTC (电辅热), usually used with heat mode. "
            "The aliases ptc and electric_heat are also accepted."
        ),
    )

    @field_validator("mode", mode="before")
    @classmethod
    def _normalize_mode(cls, value: Any) -> Any:
        if isinstance(value, str):
            text = value.strip().lower()
            return _MODE_ALIASES.get(text, text)
        return value


mcp = FastMCP(
    "midea-mcp",
    instructions=(
        "Control registered Midea air conditioners. Always call list_devices or "
        "get_device before writing. set_device_state accepts power, mode, "
        "target_temperature, aux_heat (PTC/电辅热), or fresh_air (新风, alone). Supported modes are off, "
        "auto, cool, dry, heat (制热), and fan_only. A delivery_unknown result is "
        "not safe to retry."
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
async def get_device(device_id: str) -> dict[str, Any]:
    """Get one AC by its internal UUID; refresh live state, fall back to cache."""
    orchestrator = _runtime().orchestrator
    try:
        refreshed = await orchestrator.refresh_device(device_id)
    except MideaMcpError:
        try:
            device = orchestrator.get_device(device_id)
        except MideaMcpError as exc:
            return {"error": str(exc), "device_id": device_id}
        device["state_source"] = "cache"
        return device
    try:
        device = orchestrator.get_device(device_id)
    except MideaMcpError as exc:
        return {"error": str(exc), "device_id": device_id}
    device["state_source"] = refreshed["provider"]
    return device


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
    changes: ACChanges,
) -> dict[str, Any]:
    """Set AC desired state once; mode=heat selects 制热, aux_heat toggles 电辅热.

    Use fresh_air alone to toggle 新风. Never retry an uncertain LAN write via Cloud.
    """
    if isinstance(changes, dict):
        changes = ACChanges.model_validate(changes)
    return await _runtime().orchestrator.set_device_state(
        device_id,
        changes.model_dump(mode="json", exclude_none=True),
    )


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
