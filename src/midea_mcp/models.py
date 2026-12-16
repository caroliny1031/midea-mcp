"""Provider-independent device and command models."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4


def utc_now() -> str:
    """Return a stable UTC timestamp."""
    return datetime.now(tz=UTC).isoformat()


class ProviderName(StrEnum):
    """Supported provider identities."""

    LAN = "lan"
    CLOUD = "cloud"


class RouteStatus(StrEnum):
    """Availability of a provider binding."""

    READY = "ready"
    UNAVAILABLE = "unavailable"
    UNSUPPORTED = "unsupported"
    NEEDS_CREDENTIALS = "needs_credentials"


class CommandStatus(StrEnum):
    """Externally visible write outcome."""

    REJECTED = "rejected"
    NOT_DELIVERED = "not_delivered"
    DELIVERY_UNKNOWN = "delivery_unknown"
    ACCEPTED = "accepted"
    VERIFIED = "verified"


@dataclass(slots=True)
class DeviceBinding:
    """One provider-specific identity for a logical appliance."""

    provider: ProviderName
    provider_device_id: str
    home_id: str | None = None
    protocol_version: int | None = None
    address: str | None = None
    port: int | None = None
    credential_ref: str | None = None
    sn_fingerprint: str | None = None
    model: str | None = None
    subtype: int = 0
    device_type: int = 0xAC
    mac_fingerprint: str | None = None
    last_seen_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize without leaking raw identifiers beyond declared fields."""
        result = asdict(self)
        result["provider"] = self.provider.value
        return result

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DeviceBinding:
        """Deserialize a binding."""
        values = dict(data)
        values["provider"] = ProviderName(values["provider"])
        return cls(**values)


@dataclass(slots=True)
class ProviderRoute:
    """Current provider route metadata."""

    provider: ProviderName
    status: RouteStatus
    supported_capabilities: list[str] = field(default_factory=list)
    credential_ref: str | None = None
    last_success_at: str | None = None
    detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize route metadata."""
        result = asdict(self)
        result["provider"] = self.provider.value
        result["status"] = self.status.value
        return result


@dataclass(slots=True)
class ACState:
    """Normalized air-conditioner state."""

    online: bool | None = None
    power: bool | None = None
    mode: str | None = None
    target_temperature: float | None = None
    current_temperature: float | None = None
    aux_heat: bool | None = None
    fresh_air: bool | None = None
    source: ProviderName | None = None
    observed_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize normalized state."""
        result = asdict(self)
        if self.fresh_air is None:
            result.pop("fresh_air")
        if self.source is not None:
            result["source"] = self.source.value
        return result

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ACState:
        """Deserialize normalized state."""
        values = dict(data)
        if values.get("source"):
            values["source"] = ProviderName(values["source"])
        return cls(**values)


@dataclass(slots=True)
class Device:
    """A logical appliance with one or more provider identities."""

    id: str
    name: str
    device_type: str = "air_conditioner"
    bindings: list[DeviceBinding] = field(default_factory=list)
    routes: list[ProviderRoute] = field(default_factory=list)
    capabilities: dict[str, Any] = field(default_factory=dict)
    state: ACState = field(default_factory=ACState)
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    @classmethod
    def create(cls, name: str) -> Device:
        """Create an appliance with an internal UUID unrelated to provider IDs."""
        return cls(
            id=str(uuid4()),
            name=name,
            capabilities=default_ac_capabilities(),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize a logical device."""
        return {
            "id": self.id,
            "name": self.name,
            "device_type": self.device_type,
            "bindings": [binding.to_dict() for binding in self.bindings],
            "routes": [route.to_dict() for route in self.routes],
            "capabilities": self.capabilities,
            "state": self.state.to_dict(),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Device:
        """Deserialize a logical device."""
        return cls(
            id=data["id"],
            name=data["name"],
            device_type=data.get("device_type", "air_conditioner"),
            bindings=[
                DeviceBinding.from_dict(binding) for binding in data.get("bindings", [])
            ],
            routes=[
                ProviderRoute(
                    provider=ProviderName(route["provider"]),
                    status=RouteStatus(route["status"]),
                    supported_capabilities=list(route.get("supported_capabilities", [])),
                    credential_ref=route.get("credential_ref"),
                    last_success_at=route.get("last_success_at"),
                    detail=route.get("detail"),
                )
                for route in data.get("routes", [])
            ],
            capabilities={
                **default_ac_capabilities(),
                **(data.get("capabilities") or {}),
            },
            state=ACState.from_dict(data.get("state") or {}),
            created_at=data.get("created_at", utc_now()),
            updated_at=data.get("updated_at", utc_now()),
        )


@dataclass(slots=True)
class DesiredACState:
    """Validated desired state for one AC write."""

    power: bool | None = None
    mode: str | None = None
    target_temperature: float | None = None
    aux_heat: bool | None = None
    fresh_air: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return only explicitly requested fields."""
        return {
            key: value
            for key, value in asdict(self).items()
            if value is not None
        }


@dataclass(slots=True)
class CommandReceipt:
    """Provider write receipt before orchestration verification."""

    request_id: str
    status: CommandStatus
    provider: ProviderName | None
    requested: dict[str, Any]
    delivery: str
    before: dict[str, Any] | None = None
    observed: dict[str, Any] | None = None
    verification: str = "not_attempted"
    error: str | None = None
    observed_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize a command result."""
        return {
            "request_id": self.request_id,
            "status": self.status.value,
            "provider": self.provider.value if self.provider else None,
            "delivery": self.delivery,
            "verification": self.verification,
            "requested": self.requested,
            "before": self.before,
            "observed": self.observed,
            "observed_at": self.observed_at,
            "error": self.error,
        }


@dataclass(slots=True)
class ProviderDevice:
    """Discovery result before registry reconciliation."""

    name: str
    binding: DeviceBinding
    online: bool | None = None


def default_ac_capabilities() -> dict[str, Any]:
    """Return conservative normalized AC capabilities."""
    return {
        "power": {"type": "boolean", "readable": True, "writable": True},
        "mode": {
            "type": "enum",
            "readable": True,
            "writable": True,
            "options": ["off", "auto", "cool", "dry", "heat", "fan_only"],
        },
        "target_temperature": {
            "type": "number",
            "unit": "°C",
            "readable": True,
            "writable": True,
            "min": 17.0,
            "max": 30.0,
            "step": 0.5,
        },
        "current_temperature": {
            "type": "number",
            "unit": "°C",
            "readable": True,
            "writable": False,
        },
        "aux_heat": {
            "type": "boolean",
            "readable": True,
            "writable": True,
            "description": "Electric auxiliary heat (PTC/电辅热).",
        },
    }
