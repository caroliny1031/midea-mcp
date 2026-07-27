"""Persistent logical-device registry and identity reconciliation."""

from __future__ import annotations

import json
from pathlib import Path

from .errors import DeviceNotFoundError
from .models import (
    Device,
    DeviceBinding,
    ProviderDevice,
    ProviderName,
    RouteStatus,
    utc_now,
)


class DeviceRegistry:
    """JSON-backed registry keyed by midea-mcp internal UUIDs."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._devices: dict[str, Device] = {}
        self.load()

    def load(self) -> None:
        """Load the registry from disk."""
        if not self._path.exists():
            self._devices = {}
            return
        data = json.loads(self._path.read_text(encoding="utf-8"))
        if data.get("version") != 1:
            raise ValueError("Unsupported device registry format")
        devices = [Device.from_dict(item) for item in data.get("devices", [])]
        self._devices = {device.id: device for device in devices}

    def save(self) -> None:
        """Atomically persist the registry."""
        payload = {
            "version": 1,
            "updated_at": utc_now(),
            "devices": [
                device.to_dict()
                for device in sorted(self._devices.values(), key=lambda item: item.id)
            ],
        }
        temporary = self._path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        temporary.replace(self._path)

    def list(self) -> list[Device]:
        """Return all logical devices."""
        return sorted(self._devices.values(), key=lambda item: (item.name, item.id))

    def get(self, device_id: str) -> Device:
        """Find an internal UUID."""
        try:
            return self._devices[device_id]
        except KeyError as exc:
            raise DeviceNotFoundError(f"Unknown midea-mcp device ID: {device_id}") from exc

    def reconcile(self, discovered: ProviderDevice) -> tuple[Device, bool]:
        """Merge a provider identity by exact binding, then unique SN fingerprint."""
        binding = discovered.binding
        device = self._find_exact_binding(binding)
        if device is None and binding.sn_fingerprint:
            matches = [
                candidate
                for candidate in self._devices.values()
                if any(
                    item.sn_fingerprint == binding.sn_fingerprint
                    for item in candidate.bindings
                )
            ]
            if len(matches) == 1:
                device = matches[0]

        created = device is None
        if device is None:
            device = Device.create(discovered.name or binding.provider_device_id)
            self._devices[device.id] = device

        existing = next(
            (
                item
                for item in device.bindings
                if item.provider == binding.provider
                and item.provider_device_id == binding.provider_device_id
            ),
            None,
        )
        if existing is None:
            device.bindings.append(binding)
        else:
            self._merge_binding(existing, binding)

        if discovered.name:
            device.name = discovered.name
        device.updated_at = utc_now()
        self.save()
        return device, created

    def update(self, device: Device) -> None:
        """Persist a modified device."""
        device.updated_at = utc_now()
        self._devices[device.id] = device
        self.save()

    def _find_exact_binding(self, binding: DeviceBinding) -> Device | None:
        for device in self._devices.values():
            if any(
                existing.provider == binding.provider
                and existing.provider_device_id == binding.provider_device_id
                for existing in device.bindings
            ):
                return device
        return None

    @staticmethod
    def _merge_binding(target: DeviceBinding, source: DeviceBinding) -> None:
        for field_name in (
            "home_id",
            "protocol_version",
            "address",
            "port",
            "credential_ref",
            "sn_fingerprint",
            "model",
            "subtype",
            "device_type",
            "mac_fingerprint",
            "last_seen_at",
        ):
            value = getattr(source, field_name)
            if value is not None and value != "":
                setattr(target, field_name, value)

    @staticmethod
    def binding(device: Device, provider: ProviderName) -> DeviceBinding | None:
        """Return a provider binding for one device."""
        return next(
            (binding for binding in device.bindings if binding.provider == provider),
            None,
        )

    @staticmethod
    def set_route_status(
        device: Device,
        provider: ProviderName,
        status: RouteStatus,
        detail: str | None = None,
    ) -> None:
        """Update or add route health without changing provider identity."""
        route = next(
            (item for item in device.routes if item.provider == provider),
            None,
        )
        binding = DeviceRegistry.binding(device, provider)
        if route is None:
            from .models import ProviderRoute

            route = ProviderRoute(provider=provider, status=status)
            device.routes.append(route)
        route.status = status
        route.detail = detail
        route.credential_ref = binding.credential_ref if binding else None
        if status == RouteStatus.READY:
            route.last_success_at = utc_now()

