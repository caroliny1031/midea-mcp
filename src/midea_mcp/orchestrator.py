"""Identity-aware device orchestration and write verification."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import uuid4

from .device_log import DeviceEventLog
from .errors import DeviceNotFoundError, ProviderUnavailableError, ValidationError
from .importers import merge_credential_candidates
from .models import (
    ACState,
    CommandReceipt,
    CommandStatus,
    DesiredACState,
    Device,
    DeviceBinding,
    ProviderName,
    RouteStatus,
)
from .providers.base import ControlProvider
from .providers.cloud import CloudProvider
from .providers.lan import LanProvider
from .registry import DeviceRegistry
from .secrets import SecretStore

_LOGGER = logging.getLogger(__name__)


class DeviceOrchestrator:
    """MVP application service exposed by both CLI and MCP tools."""

    def __init__(
        self,
        registry: DeviceRegistry,
        secret_store: SecretStore,
        lan: LanProvider,
        cloud: CloudProvider,
        device_log: DeviceEventLog | None = None,
    ) -> None:
        self.registry = registry
        self.secret_store = secret_store
        self.lan = lan
        self.cloud = cloud
        self.device_log = device_log

    def list_devices(self) -> list[dict[str, Any]]:
        """List logical ACs without refreshing or exposing credentials."""
        return [device.to_dict() for device in self.registry.list()]

    def get_device(self, device_id: str) -> dict[str, Any]:
        """Return one logical AC and its cached state/capabilities."""
        return self.registry.get(device_id).to_dict()

    def get_device_log(
        self,
        *,
        limit: int = 50,
        device_id: str | None = None,
        event_type: str | None = None,
        field: str | None = None,
    ) -> dict[str, Any]:
        """Return newest audit/state events with optional filters."""
        if self.device_log is None:
            return {"count": 0, "events": []}
        return self.device_log.read(
            limit=limit,
            device_id=device_id,
            event_type=event_type,
            field=field,
        )

    async def discover_lan_devices(self, target: str | None = None) -> dict[str, Any]:
        """Scan LAN identities and reconcile them with cloud identities by fingerprint."""
        discovered = await self.lan.discover(target)
        results: list[dict[str, Any]] = []
        for provider_device in discovered:
            device, created = self.registry.reconcile(provider_device)
            binding = DeviceRegistry.binding(device, ProviderName.LAN)
            reference = f"lan/{device.id}"
            if binding is not None and self.secret_store.has(reference):
                binding.credential_ref = reference
            if binding and binding.protocol_version == 3 and not binding.credential_ref:
                DeviceRegistry.set_route_status(
                    device,
                    ProviderName.LAN,
                    RouteStatus.NEEDS_CREDENTIALS,
                    "V3 device discovered but no encrypted Token/Key is available",
                )
            else:
                DeviceRegistry.set_route_status(
                    device,
                    ProviderName.LAN,
                    RouteStatus.READY,
                )
            self.registry.update(device)
            results.append(
                {
                    "device_id": device.id,
                    "created": created,
                    "name": device.name,
                    "lan_id": provider_device.binding.provider_device_id,
                    "protocol_version": provider_device.binding.protocol_version,
                    "address": provider_device.binding.address,
                    "sn_fingerprint": provider_device.binding.sn_fingerprint,
                    "credential_available": bool(
                        binding and self.secret_store.has(binding.credential_ref)
                    ),
                }
            )
        return {"count": len(results), "devices": results}

    async def refresh_device(self, device_id: str) -> dict[str, Any]:
        """Refresh through the preferred usable provider (LAN, then Cloud)."""
        device = self.registry.get(device_id)
        provider_name, provider, binding = self._select_provider(device)
        try:
            state = await provider.read_state(binding)
        except Exception as exc:
            DeviceRegistry.set_route_status(
                device,
                provider_name,
                RouteStatus.UNAVAILABLE,
                type(exc).__name__,
            )
            self.registry.update(device)
            raise ProviderUnavailableError(
                f"{provider_name.value} refresh failed ({type(exc).__name__})"
            ) from exc
        self._cache_state(device, state, provider_name)
        return {
            "device_id": device.id,
            "provider": provider_name.value,
            "state": state.to_dict(),
            "capabilities": device.capabilities,
        }

    async def set_device_state(
        self,
        device_id: str,
        changes: dict[str, Any],
    ) -> dict[str, Any]:
        """Submit once through LAN or Cloud, then verify without provider switching."""
        request_id = str(uuid4())
        try:
            device = self.registry.get(device_id)
            desired = self._validate_desired_state(device, changes)
        except (DeviceNotFoundError, ValidationError) as exc:
            receipt = CommandReceipt(
                request_id=request_id,
                status=CommandStatus.REJECTED,
                provider=None,
                requested=dict(changes) if isinstance(changes, dict) else {},
                delivery="not_attempted",
                error=str(exc),
            )
            return self._finish_receipt(device_id, receipt)

        try:
            provider_name, provider, binding = self._select_provider(device)
        except ProviderUnavailableError as exc:
            receipt = CommandReceipt(
                request_id=request_id,
                status=CommandStatus.NOT_DELIVERED,
                provider=None,
                requested=desired.to_dict(),
                delivery="not_attempted",
                error=str(exc),
            )
            return self._finish_receipt(device_id, receipt)

        try:
            receipt = await provider.apply_desired_state(binding, desired, request_id)
        except Exception as exc:
            # A provider contract violation must not erase the audit trail or
            # trigger another write. Conservatively treat delivery as unknown.
            receipt = CommandReceipt(
                request_id=request_id,
                status=CommandStatus.DELIVERY_UNKNOWN,
                provider=provider_name,
                requested=desired.to_dict(),
                delivery="unknown",
                error=type(exc).__name__,
            )
        if receipt.status not in {
            CommandStatus.ACCEPTED,
            CommandStatus.DELIVERY_UNKNOWN,
        }:
            return self._finish_receipt(device.id, receipt)

        # This is read-only reconciliation. DELIVERY_UNKNOWN never flows to a
        # second write or a different provider.
        try:
            observed = await self._read_after_write(provider, binding)
        except Exception as exc:
            receipt.verification = "read_failed"
            receipt.error = receipt.error or type(exc).__name__
            return self._finish_receipt(device.id, receipt)

        receipt.observed = observed.to_dict()
        receipt.observed_at = observed.observed_at
        if self._matches(desired, observed) and self._preserves_unspecified_fields(
            desired,
            receipt.before,
            observed,
        ):
            receipt.status = CommandStatus.VERIFIED
            receipt.verification = "matched"
        else:
            receipt.verification = "mismatched"
        self._cache_state(
            device,
            observed,
            provider_name,
            attribution=(
                "midea_mcp_write"
                if receipt.status == CommandStatus.VERIFIED
                else "midea_mcp_request_observation"
            ),
            request_id=request_id,
        )
        return self._finish_receipt(device.id, receipt)

    async def diagnose_device(self, device_id: str) -> dict[str, Any]:
        """Report identity/route health and probe the preferred route read-only."""
        device = self.registry.get(device_id)
        lan_binding = DeviceRegistry.binding(device, ProviderName.LAN)
        cloud_binding = DeviceRegistry.binding(device, ProviderName.CLOUD)
        report: dict[str, Any] = {
            "device_id": device.id,
            "name": device.name,
            "bindings": [item.to_dict() for item in device.bindings],
            "routes": [item.to_dict() for item in device.routes],
            "checks": {
                "has_lan_binding": lan_binding is not None,
                "has_encrypted_credential": bool(
                    lan_binding
                    and self.secret_store.has(lan_binding.credential_ref)
                ),
                "has_cloud_binding": cloud_binding is not None,
                "cloud_credentials_configured": self.cloud.configured,
                "cloud_write_enabled": bool(
                    cloud_binding is not None and self.cloud.configured
                ),
                "cross_provider_write_retry": False,
            },
        }
        try:
            provider_name, provider, binding = self._select_provider(device)
        except ProviderUnavailableError as exc:
            report["probe"] = {"status": "skipped", "reason": str(exc)}
            return report
        try:
            state = await provider.read_state(binding)
            self._cache_state(device, state, provider_name)
            report["probe"] = {
                "status": "ready",
                "provider": provider_name.value,
                "state": state.to_dict(),
            }
        except Exception as exc:
            DeviceRegistry.set_route_status(
                device,
                provider_name,
                RouteStatus.UNAVAILABLE,
                type(exc).__name__,
            )
            self.registry.update(device)
            report["probe"] = {
                "status": "unavailable",
                "provider": provider_name.value,
                "error": type(exc).__name__,
            }
        report["routes"] = [item.to_dict() for item in device.routes]
        return report

    async def sync_cloud_inventory(
        self,
        account: str,
        password: str,
        cloud_name: str,
        *,
        fetch_credentials: bool = True,
    ) -> dict[str, Any]:
        """Administrative cloud inventory/credential bootstrap, never a write route."""
        result = await self.cloud.sync(
            account,
            password,
            cloud_name,
            fetch_credentials=fetch_credentials,
        )
        synchronized: list[dict[str, Any]] = []
        for provider_device in result.devices:
            device, created = self.registry.reconcile(provider_device)
            DeviceRegistry.set_route_status(
                device,
                ProviderName.CLOUD,
                RouteStatus.READY,
                "Cloud state reads and verified AC writes enabled",
            )
            cloud_id = provider_device.binding.provider_device_id
            candidates = result.credential_candidates.get(cloud_id) or []
            lan_binding = DeviceRegistry.binding(device, ProviderName.LAN)
            credential_stored = False
            if candidates:
                reference = f"lan/{device.id}"
                merge_credential_candidates(
                    self.secret_store,
                    reference,
                    cloud_id,
                    candidates,
                )
                credential_stored = True
                if lan_binding is not None:
                    lan_binding.credential_ref = reference
                    DeviceRegistry.set_route_status(
                        device,
                        ProviderName.LAN,
                        RouteStatus.READY,
                    )
            self.registry.update(device)
            synchronized.append(
                {
                    "device_id": device.id,
                    "created": created,
                    "cloud_id": cloud_id,
                    "lan_binding_reconciled": lan_binding is not None,
                    "credential_candidates_encrypted": len(candidates)
                    if credential_stored
                    else 0,
                }
            )
        return {
            "count": len(synchronized),
            "devices": synchronized,
            "warning": (
                "Legacy Token APIs are being retired; an empty credential result is "
                "expected for some accounts/devices. Existing HA credentials are preferred."
            ),
        }

    @staticmethod
    def _validate_desired_state(
        device: Device,
        changes: dict[str, Any],
    ) -> DesiredACState:
        if not isinstance(changes, dict) or not changes:
            raise ValidationError("changes must be a non-empty object")
        if "fresh_air" in changes:
            if len(changes) != 1 or not isinstance(changes["fresh_air"], bool):
                raise ValidationError("Send fresh_air alone as a boolean")
            return DesiredACState(fresh_air=changes["fresh_air"])
        allowed = {"power", "mode", "target_temperature", "aux_heat"}
        unknown = sorted(set(changes) - allowed)
        if unknown:
            raise ValidationError(f"Unsupported AC fields: {', '.join(unknown)}")

        power = changes.get("power")
        if "power" in changes and not isinstance(power, bool):
            raise ValidationError("power must be a boolean")
        aux_heat = changes.get("aux_heat")
        if "aux_heat" in changes and not isinstance(aux_heat, bool):
            raise ValidationError("aux_heat must be a boolean")
        mode = changes.get("mode")
        if mode is not None:
            if not isinstance(mode, str):
                raise ValidationError("mode must be a string")
            mode = mode.lower()
            options = device.capabilities["mode"]["options"]
            if mode not in options:
                raise ValidationError(
                    f"mode must be one of: {', '.join(options)}"
                )
        temperature = changes.get("target_temperature")
        if temperature is not None:
            if isinstance(temperature, bool) or not isinstance(temperature, (int, float)):
                raise ValidationError("target_temperature must be a number")
            temperature = float(temperature)
            capability = device.capabilities["target_temperature"]
            minimum = float(capability["min"])
            maximum = float(capability["max"])
            if not minimum <= temperature <= maximum:
                raise ValidationError(
                    f"target_temperature must be between {minimum:g} and {maximum:g} °C"
                )
            if abs(temperature * 2 - round(temperature * 2)) > 1e-9:
                raise ValidationError("target_temperature must use 0.5 °C steps")

        if mode == "off":
            if power is True:
                raise ValidationError("mode=off conflicts with power=true")
            power = False
            mode = None
        if power is False and (
            mode is not None or temperature is not None or aux_heat is not None
        ):
            raise ValidationError(
                "power=false cannot be combined with mode, target_temperature, "
                "or aux_heat"
            )
        return DesiredACState(
            power=power,
            mode=mode,
            target_temperature=temperature,
            aux_heat=aux_heat,
        )

    @staticmethod
    def _matches(desired: DesiredACState, observed: ACState) -> bool:
        if desired.fresh_air is not None:
            return observed.fresh_air is desired.fresh_air
        if desired.power is not None and observed.power != desired.power:
            return False
        if desired.mode is not None and observed.mode != desired.mode:
            return False
        if desired.target_temperature is not None:
            if observed.target_temperature is None:
                return False
            if abs(observed.target_temperature - desired.target_temperature) > 0.25:
                return False
        if desired.aux_heat is not None and observed.aux_heat != desired.aux_heat:
            return False
        return True

    @staticmethod
    def _preserves_unspecified_fields(
        desired: DesiredACState,
        before: dict[str, Any] | None,
        observed: ACState,
    ) -> bool:
        """Reject verification when a partial patch changed another control field."""
        if before is None:
            return True
        before_state = ACState.from_dict(before)

        if desired.power is None and desired.mode is None:
            if before_state.power != observed.power:
                return False

        power_transition = (
            desired.power is not None and desired.power != before_state.power
        )
        if desired.mode is None and not power_transition:
            if before_state.mode != observed.mode:
                return False

        if desired.target_temperature is None:
            if (
                before_state.target_temperature is not None
                and observed.target_temperature is not None
                and abs(
                    before_state.target_temperature - observed.target_temperature
                )
                > 0.25
            ):
                return False
        if desired.aux_heat is None:
            if before_state.aux_heat != observed.aux_heat:
                return False
        return True

    def _cache_state(
        self,
        device: Device,
        state: ACState,
        provider_name: ProviderName,
        *,
        attribution: str = "external_unknown",
        request_id: str | None = None,
    ) -> None:
        before = device.state
        self._log_state_changes(
            device.id,
            before,
            state,
            provider_name,
            attribution=attribution,
            request_id=request_id,
        )
        if state.fresh_air is not None and provider_name == ProviderName.CLOUD:
            device.capabilities["fresh_air"] = {
                "type": "boolean", "readable": True, "writable": True,
            }
        device.state = state
        DeviceRegistry.set_route_status(
            device,
            provider_name,
            RouteStatus.READY,
        )
        self.registry.update(device)

    def _finish_receipt(
        self,
        device_id: str,
        receipt: CommandReceipt,
    ) -> dict[str, Any]:
        result = receipt.to_dict()
        self._append_event(
            {
                "event_type": "command_result",
                "device_id": device_id,
                "request_id": receipt.request_id,
                "requested": receipt.requested,
                "provider": receipt.provider.value if receipt.provider else None,
                "status": receipt.status.value,
                "delivery": receipt.delivery,
                "verification": receipt.verification,
                "before": receipt.before,
                "observed": receipt.observed,
                "observed_at": receipt.observed_at,
                "error": receipt.error,
            }
        )
        return result

    def _log_state_changes(
        self,
        device_id: str,
        before: ACState,
        after: ACState,
        provider_name: ProviderName,
        *,
        attribution: str,
        request_id: str | None,
    ) -> None:
        tracked = (
            "power",
            "mode",
            "target_temperature",
            "current_temperature",
            "aux_heat",
            "fresh_air",
            "online",
        )
        before_values = {field: getattr(before, field) for field in tracked}
        after_values = {field: getattr(after, field) for field in tracked}
        if before.observed_at is None:
            self._append_event(
                {
                    "event_type": "state_snapshot",
                    "device_id": device_id,
                    "state": after_values,
                    "observed_via": provider_name.value,
                    "attribution": attribution,
                    "request_id": request_id,
                }
            )
            return

        groups = (
            ("state_change", ("power", "mode", "target_temperature", "aux_heat", "fresh_air")),
            ("sensor_change", ("current_temperature",)),
            ("availability_change", ("online",)),
        )
        for event_type, fields in groups:
            changed = [field for field in fields if before_values[field] != after_values[field]]
            if not changed:
                continue
            self._append_event(
                {
                    "event_type": event_type,
                    "device_id": device_id,
                    "changed_fields": changed,
                    "before": {field: before_values[field] for field in fields},
                    "after": {field: after_values[field] for field in fields},
                    "observed_via": provider_name.value,
                    "attribution": attribution,
                    "request_id": request_id,
                }
            )

    def _append_event(self, event: dict[str, Any]) -> None:
        if self.device_log is None:
            return
        try:
            self.device_log.append(event)
        except OSError as exc:
            _LOGGER.warning("Device event log append failed: %s", type(exc).__name__)

    async def _read_after_write(
        self,
        provider: ControlProvider,
        binding: DeviceBinding,
    ) -> ACState:
        """Retry only read-side verification; never repeat the write."""
        last_error: Exception | None = None
        for attempt in range(3):
            if attempt:
                await asyncio.sleep(1.0)
            try:
                return await provider.read_state(binding)
            except Exception as exc:
                last_error = exc
        assert last_error is not None
        raise last_error

    def _select_provider(
        self,
        device: Device,
    ) -> tuple[ProviderName, ControlProvider, DeviceBinding]:
        """Choose LAN when usable; otherwise choose configured Cloud."""
        lan_binding = DeviceRegistry.binding(device, ProviderName.LAN)
        if lan_binding is not None:
            lan_usable = lan_binding.protocol_version != 3 or self.secret_store.has(
                lan_binding.credential_ref
            )
            if lan_usable:
                return ProviderName.LAN, self.lan, lan_binding

        cloud_binding = DeviceRegistry.binding(device, ProviderName.CLOUD)
        if cloud_binding is not None and self.cloud.configured:
            return ProviderName.CLOUD, self.cloud, cloud_binding

        if cloud_binding is not None:
            raise ProviderUnavailableError(
                "Cloud binding exists but MIDEA_ACCOUNT/MIDEA_PASSWORD are not configured"
            )
        if lan_binding is not None and lan_binding.protocol_version == 3:
            raise ProviderUnavailableError(
                "V3 LAN credential is unavailable and the device has no usable Cloud route"
            )
        raise ProviderUnavailableError("Device has no usable LAN or Cloud route")
