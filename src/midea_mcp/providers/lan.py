"""LAN provider backed by the maintained midea-local protocol library."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from midealocal.const import DeviceType, ProtocolVersion
from midealocal.devices import device_selector
from midealocal.discover import discover as midea_discover

from ..errors import ProviderUnavailableError, SecretStoreError
from ..models import (
    ACState,
    CommandReceipt,
    CommandStatus,
    DesiredACState,
    DeviceBinding,
    ProviderDevice,
    ProviderName,
    utc_now,
)
from ..secrets import SecretStore

_LOGGER = logging.getLogger(__name__)

_MODE_TO_RAW = {
    "auto": 1,
    "cool": 2,
    "dry": 3,
    "heat": 4,
    "fan_only": 5,
}
_RAW_TO_MODE = {value: key for key, value in _MODE_TO_RAW.items()}


class LanProvider:
    """Air-conditioner-only LAN discovery and control."""

    def __init__(self, secret_store: SecretStore) -> None:
        self._secret_store = secret_store

    async def discover(self, target: str | None = None) -> list[ProviderDevice]:
        """Broadcast for AC devices or query one explicit IP/broadcast address."""
        devices = await asyncio.to_thread(
            midea_discover,
            [int(DeviceType.AC)],
            target,
        )
        results: list[ProviderDevice] = []
        for raw in devices.values():
            fingerprint = self._secret_store.fingerprint(raw.get("sn"))
            mac_fingerprint = self._secret_store.fingerprint(raw.get("mac"))
            binding = DeviceBinding(
                provider=ProviderName.LAN,
                provider_device_id=str(raw["device_id"]),
                protocol_version=int(raw.get("protocol", ProtocolVersion.V2)),
                address=raw.get("ip_address"),
                port=int(raw.get("port") or 6444),
                sn_fingerprint=fingerprint,
                model=str(raw.get("model") or ""),
                subtype=0,
                device_type=int(raw.get("type") or DeviceType.AC),
                mac_fingerprint=mac_fingerprint,
                last_seen_at=utc_now(),
            )
            results.append(
                ProviderDevice(
                    name=f"Midea AC {str(raw['device_id'])[-6:]}",
                    binding=binding,
                    online=True,
                )
            )
        return results

    async def read_state(self, binding: DeviceBinding) -> ACState:
        """Connect, authenticate, refresh, normalize, and disconnect."""
        return await asyncio.to_thread(self._read_state_sync, binding)

    def _read_state_sync(self, binding: DeviceBinding) -> ACState:
        device = self._connect_with_credentials(binding)
        try:
            device.refresh_status(True)
            return self._normalize_state(device.attributes)
        finally:
            device.close_socket()

    async def apply_desired_state(
        self,
        binding: DeviceBinding,
        desired: DesiredACState,
        request_id: str,
    ) -> CommandReceipt:
        """Apply exactly one desired-state message where the protocol permits."""
        return await asyncio.to_thread(
            self._apply_desired_state_sync,
            binding,
            desired,
            request_id,
        )

    def _apply_desired_state_sync(
        self,
        binding: DeviceBinding,
        desired: DesiredACState,
        request_id: str,
    ) -> CommandReceipt:
        requested = desired.to_dict()
        try:
            device = self._connect_with_credentials(binding)
        except (ProviderUnavailableError, SecretStoreError, OSError) as exc:
            return CommandReceipt(
                request_id=request_id,
                status=CommandStatus.NOT_DELIVERED,
                provider=ProviderName.LAN,
                requested=requested,
                delivery="not_attempted",
                error=self._safe_error(exc),
            )

        # A newly constructed midea-local device has no attribute cache. Load
        # the complete current state before building a partial desired-state
        # message, otherwise an omitted field can fall back to a protocol
        # default and unintentionally change power/mode/temperature.
        try:
            device.refresh_status(True)
            if desired.fresh_air is not None:
                raise ProviderUnavailableError("Fresh air requires cloud")
            before = self._normalize_state(device.attributes).to_dict()
        except Exception as exc:
            device.close_socket()
            return CommandReceipt(
                request_id=request_id,
                status=CommandStatus.NOT_DELIVERED,
                provider=ProviderName.LAN,
                requested=requested,
                delivery="not_attempted",
                error=self._safe_error(exc),
            )

        # Any failure after this point is conservative: the packet may have left
        # the process, so cross-provider retry would risk a duplicate operation.
        try:
            self._send_one_desired_state(device, desired)
        except Exception as exc:  # protocol/socket libraries expose several types
            _LOGGER.warning(
                "LAN delivery outcome unknown for device %s: %s",
                binding.provider_device_id,
                type(exc).__name__,
            )
            return CommandReceipt(
                request_id=request_id,
                status=CommandStatus.DELIVERY_UNKNOWN,
                provider=ProviderName.LAN,
                requested=requested,
                delivery="unknown",
                before=before,
                error=self._safe_error(exc),
            )
        finally:
            device.close_socket()

        return CommandReceipt(
            request_id=request_id,
            status=CommandStatus.ACCEPTED,
            provider=ProviderName.LAN,
            requested=requested,
            delivery="acknowledged",
            before=before,
        )

    @staticmethod
    def _send_one_desired_state(device: Any, desired: DesiredACState) -> None:
        if desired.aux_heat is not None:
            device.set_attribute("aux_heating", desired.aux_heat)
            if (
                desired.power is None
                and desired.mode is None
                and desired.target_temperature is None
            ):
                return

        if desired.power is False:
            device.set_attribute("power", False)
            return

        mode_raw = _MODE_TO_RAW.get(desired.mode) if desired.mode else None
        if desired.target_temperature is not None:
            device.set_target_temperature(
                target_temperature=desired.target_temperature,
                mode=mode_raw,
                zone=None,
            )
            return
        if mode_raw is not None:
            device.set_attribute("mode", mode_raw)
            return
        if desired.power is True:
            device.set_attribute("power", True)
            return
        raise ValueError("No writable desired state was supplied")

    def _connect_with_credentials(self, binding: DeviceBinding) -> Any:
        if binding.device_type != int(DeviceType.AC):
            raise ProviderUnavailableError("LAN MVP supports only device type 0xAC")
        if not binding.address:
            raise ProviderUnavailableError("LAN binding has no IP address")
        if binding.protocol_version == int(ProtocolVersion.V3) and not binding.credential_ref:
            raise ProviderUnavailableError("V3 LAN binding needs an encrypted credential")

        candidates = [{"token": "", "key": "", "source": "v2"}]
        if binding.protocol_version == int(ProtocolVersion.V3):
            secret = self._secret_store.get(binding.credential_ref or "")
            candidates = list(secret.get("candidates") or [])
            if not candidates:
                raise ProviderUnavailableError("Encrypted LAN credential has no candidates")

        last_error: Exception | None = None
        for candidate in candidates:
            device = device_selector(
                name=binding.provider_device_id,
                device_id=int(binding.provider_device_id),
                device_type=int(DeviceType.AC),
                ip_address=binding.address,
                port=int(binding.port or 6444),
                token=str(candidate.get("token") or ""),
                key=str(candidate.get("key") or ""),
                device_protocol=ProtocolVersion(binding.protocol_version or 2),
                model=binding.model or "",
                subtype=int(binding.subtype or 0),
                customize="",
            )
            if device is None:
                raise ProviderUnavailableError("midea-local cannot create an AC device")
            try:
                if device.connect():
                    return device
            except Exception as exc:
                last_error = exc
            device.close_socket()
        if last_error:
            raise ProviderUnavailableError(
                f"No LAN credential candidate authenticated ({type(last_error).__name__})"
            ) from last_error
        raise ProviderUnavailableError("Unable to connect with any LAN credential candidate")

    @staticmethod
    def _normalize_state(attributes: dict[Any, Any]) -> ACState:
        values = {str(key): value for key, value in attributes.items()}
        power = bool(values.get("power")) if values.get("power") is not None else None
        raw_mode = values.get("mode")
        mode = "off" if power is False else _RAW_TO_MODE.get(raw_mode)
        aux_heat_raw = values.get("aux_heating")
        aux_heat = bool(aux_heat_raw) if aux_heat_raw is not None else None
        return ACState(
            online=True,
            power=power,
            mode=mode,
            target_temperature=_to_float(values.get("target_temperature")),
            current_temperature=_to_float(values.get("indoor_temperature")),
            aux_heat=aux_heat,
            source=ProviderName.LAN,
            observed_at=utc_now(),
        )

    @staticmethod
    def _safe_error(exc: Exception) -> str:
        """Return an error class without credential-bearing library messages."""
        return type(exc).__name__


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
