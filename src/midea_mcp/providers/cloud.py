"""Meiju cloud inventory, AC state, verified writes, and LAN credential bootstrap."""

from __future__ import annotations

import logging
import math
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator

import aiohttp
from midealocal.cloud import get_midea_cloud

from ..errors import ProviderUnavailableError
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

_MODE_TO_CLOUD = {
    "auto": "auto",
    "cool": "cool",
    "dry": "dry",
    "heat": "heat",
    "fan_only": "fan",
}
_CLOUD_TO_MODE = {
    "auto": "auto",
    "cool": "cool",
    "dry": "dry",
    "heat": "heat",
    "fan": "fan_only",
    "fan_only": "fan_only",
    "1": "auto",
    "2": "cool",
    "3": "dry",
    "4": "heat",
    "5": "fan_only",
}


@dataclass(slots=True)
class CloudSyncResult:
    """Cloud inventory plus LAN bootstrap credential candidates."""

    devices: list[ProviderDevice]
    credential_candidates: dict[str, list[dict[str, str]]]


@dataclass(slots=True)
class _CloudSnapshot:
    state: ACState
    raw: dict[str, Any]


class CloudProvider:
    """Meiju AC provider using the cloud Lua state/control APIs."""

    def __init__(
        self,
        secret_store: SecretStore,
        account: str = "",
        password: str = "",
        cloud_name: str = "美的美居",
    ) -> None:
        self._secret_store = secret_store
        self._account = account
        self._password = password
        self._cloud_name = cloud_name

    @property
    def configured(self) -> bool:
        """Return whether runtime cloud credentials are available."""
        return bool(self._account and self._password)

    @asynccontextmanager
    async def _authenticated(
        self,
        *,
        account: str | None = None,
        password: str | None = None,
        cloud_name: str | None = None,
    ) -> AsyncIterator[Any]:
        resolved_account = self._account if account is None else account
        resolved_password = self._password if password is None else password
        resolved_cloud = self._cloud_name if cloud_name is None else cloud_name
        if not resolved_account or not resolved_password:
            raise ProviderUnavailableError("Cloud account and password are required")
        async with aiohttp.ClientSession() as session:
            cloud = get_midea_cloud(
                session=session,
                cloud_name=resolved_cloud,
                account=resolved_account,
                password=resolved_password,
            )
            if cloud is None or not await cloud.login():
                raise ProviderUnavailableError("Midea cloud login failed")
            yield cloud

    async def sync(
        self,
        account: str,
        password: str,
        cloud_name: str = "美的美居",
        *,
        fetch_credentials: bool = True,
    ) -> CloudSyncResult:
        """Login, list AC devices, and optionally request legacy LAN credentials."""
        async with self._authenticated(
            account=account,
            password=password,
            cloud_name=cloud_name,
        ) as cloud:
            homes = await cloud.list_home() or {1: "My home"}
            devices: list[ProviderDevice] = []
            credential_candidates: dict[str, list[dict[str, str]]] = {}
            for home_id in homes:
                appliances = await cloud.list_appliances(str(home_id)) or {}
                for appliance_id, info in appliances.items():
                    if int(info.get("type") or 0) != 0xAC:
                        continue
                    fingerprint = self._secret_store.fingerprint(info.get("sn"))
                    binding = DeviceBinding(
                        provider=ProviderName.CLOUD,
                        provider_device_id=str(appliance_id),
                        home_id=str(home_id),
                        sn_fingerprint=fingerprint,
                        model=str(info.get("model") or ""),
                        subtype=int(info.get("model_number") or 0),
                        device_type=0xAC,
                        last_seen_at=utc_now(),
                    )
                    devices.append(
                        ProviderDevice(
                            name=str(
                                info.get("name")
                                or f"Midea AC {str(appliance_id)[-6:]}"
                            ),
                            binding=binding,
                            online=bool(info.get("online")),
                        )
                    )
                    if fetch_credentials:
                        try:
                            keys = await cloud.get_cloud_keys(int(appliance_id))
                        except Exception as exc:
                            _LOGGER.warning(
                                "Legacy Token API failed for cloud device %s: %s",
                                str(appliance_id)[-6:],
                                type(exc).__name__,
                            )
                            keys = {}
                        credential_candidates[str(appliance_id)] = [
                            {
                                "token": str(value["token"]).lower(),
                                "key": str(value["key"]).lower(),
                                "source": f"cloud_method_{method}",
                            }
                            for method, value in keys.items()
                            if value.get("token") and value.get("key")
                        ]
            return CloudSyncResult(
                devices=devices,
                credential_candidates=credential_candidates,
            )

    async def read_state(self, binding: DeviceBinding) -> ACState:
        """Read and normalize one AC through the Meiju Lua status API."""
        self._validate_binding(binding)
        async with self._authenticated() as cloud:
            return (await self._read_snapshot(cloud, binding)).state

    async def apply_desired_state(
        self,
        binding: DeviceBinding,
        desired: DesiredACState,
        request_id: str,
    ) -> CommandReceipt:
        """Send one cloud control request after a successful state read."""
        requested = desired.to_dict()
        try:
            self._validate_binding(binding)
            async with self._authenticated() as cloud:
                before = await self._read_snapshot(
                    cloud, binding, include_fresh=desired.fresh_air is not None,
                )
                control = self._build_control(desired, before.state)
                if desired.fresh_air is not None:
                    before.raw["fresh_air"] = "on" if before.state.fresh_air else "off"
                    speed = before.raw.get("fresh_air_fan_speed")
                    if isinstance(speed, int) and 0 < speed <= 100:
                        control["fresh_air_fan_speed"] = speed
                payload = {
                    "applianceCode": str(binding.provider_device_id),
                    "command": {
                        "control": control,
                        "status": before.raw,
                    },
                }
                try:
                    response = await self._api_request(
                        cloud,
                        "/mjl/v1/device/lua/control",
                        payload,
                    )
                except Exception as exc:
                    return self._unknown_receipt(
                        request_id,
                        requested,
                        before.state,
                        exc,
                    )
                if response is None:
                    return self._unknown_receipt(
                        request_id,
                        requested,
                        before.state,
                        RuntimeError("Cloud response was not conclusive"),
                    )
                return CommandReceipt(
                    request_id=request_id,
                    status=CommandStatus.ACCEPTED,
                    provider=ProviderName.CLOUD,
                    requested=requested,
                    delivery="acknowledged",
                    before=before.state.to_dict(),
                )
        except ProviderUnavailableError as exc:
            return CommandReceipt(
                request_id=request_id,
                status=CommandStatus.NOT_DELIVERED,
                provider=ProviderName.CLOUD,
                requested=requested,
                delivery="not_attempted",
                error=type(exc).__name__,
            )
        except Exception as exc:
            # Authentication and the baseline read occur before the control
            # request, so these failures are known not to have delivered a write.
            return CommandReceipt(
                request_id=request_id,
                status=CommandStatus.NOT_DELIVERED,
                provider=ProviderName.CLOUD,
                requested=requested,
                delivery="not_attempted",
                error=type(exc).__name__,
            )

    async def _read_snapshot(
        self,
        cloud: Any,
        binding: DeviceBinding,
        *, include_fresh: bool = True,
    ) -> _CloudSnapshot:
        payload = {
            "applianceCode": str(binding.provider_device_id),
            "command": {"query": {}},
        }
        response = await self._api_request(
            cloud,
            "/mjl/v1/device/status/lua/get",
            payload,
        )
        if not isinstance(response, dict) or not response:
            raise ProviderUnavailableError("Cloud state read returned no data")
        if not include_fresh:
            return _CloudSnapshot(state=self._normalize_state(response), raw=dict(response))
        # Some models report intake only on a dedicated query.
        fresh = None
        try:
            extra = await self._api_request(
                cloud, "/mjl/v1/device/status/lua/get",
                {**payload, "command": {"query": {"query_type": "fresh_air"}}},
            )
            if isinstance(extra, dict) and extra.get("fresh_air") in ("on", "off"):
                fresh = extra["fresh_air"]
        except Exception:
            # Keep ordinary AC reads usable if this optional query fails.
            pass
        state = self._normalize_state(response)
        state.fresh_air = _to_bool(fresh)
        if fresh is not None and "fresh_air_fan_speed" in extra:
            response = {**response, "fresh_air_fan_speed": extra["fresh_air_fan_speed"]}
        return _CloudSnapshot(
            state=state,
            raw=dict(response),
        )

    @staticmethod
    async def _api_request(
        cloud: Any,
        endpoint: str,
        data: dict[str, Any],
    ) -> dict[str, Any] | None:
        request = getattr(cloud, "_api_request", None)
        if request is None:
            raise ProviderUnavailableError("Cloud implementation has no request API")
        return await request(endpoint=endpoint, data=data)

    @staticmethod
    def _validate_binding(binding: DeviceBinding) -> None:
        if binding.provider != ProviderName.CLOUD:
            raise ProviderUnavailableError("Cloud provider requires a cloud binding")
        if binding.device_type != 0xAC:
            raise ProviderUnavailableError("Cloud MVP supports only device type 0xAC")
        if not binding.provider_device_id:
            raise ProviderUnavailableError("Cloud binding has no device ID")

    @staticmethod
    def _build_control(
        desired: DesiredACState,
        before: ACState,
    ) -> dict[str, Any]:
        if desired.fresh_air is not None:
            if before.fresh_air is None:
                raise ProviderUnavailableError("Fresh air state unavailable")
            return {"fresh_air": "on" if desired.fresh_air else "off"}
        control: dict[str, Any] = {}
        if desired.power is not None:
            control["power"] = "on" if desired.power else "off"
        if desired.mode is not None:
            control["power"] = "on"
            control["mode"] = _MODE_TO_CLOUD[desired.mode]
        if desired.target_temperature is not None:
            # The vendor Lua codec needs current power/mode context for a
            # partial temperature update on several wall AC models.
            if "power" not in control and before.power is not None:
                control["power"] = "on" if before.power else "off"
            if "mode" not in control and before.mode not in (None, "off"):
                control["mode"] = _MODE_TO_CLOUD[before.mode]
            whole = math.floor(desired.target_temperature)
            fraction = desired.target_temperature - whole
            control["temperature"] = whole
            control["small_temperature"] = 0.5 if fraction >= 0.25 else 0.0
        if desired.aux_heat is not None:
            control["ptc"] = "on" if desired.aux_heat else "off"
        if not control:
            raise ProviderUnavailableError("No cloud-writable desired state")
        return control

    @staticmethod
    def _normalize_state(raw: dict[str, Any]) -> ACState:
        power = _to_bool(raw.get("power"))
        mode_raw = raw.get("mode")
        mode = "off" if power is False else _normalize_mode(mode_raw)
        target = _to_float(raw.get("target_temperature"))
        if target is None:
            whole = _to_float(raw.get("temperature"))
            fraction = _to_float(raw.get("small_temperature")) or 0.0
            target = whole + fraction if whole is not None else None
        current = _to_float(
            raw.get("indoor_temperature", raw.get("current_temperature"))
        )
        return ACState(
            online=True,
            power=power,
            mode=mode,
            target_temperature=target,
            current_temperature=current,
            aux_heat=_to_bool(raw.get("ptc")),
            source=ProviderName.CLOUD,
            observed_at=utc_now(),
        )

    @staticmethod
    def _unknown_receipt(
        request_id: str,
        requested: dict[str, Any],
        before: ACState,
        exc: Exception,
    ) -> CommandReceipt:
        _LOGGER.warning("Cloud delivery outcome unknown: %s", type(exc).__name__)
        return CommandReceipt(
            request_id=request_id,
            status=CommandStatus.DELIVERY_UNKNOWN,
            provider=ProviderName.CLOUD,
            requested=requested,
            delivery="unknown",
            before=before.to_dict(),
            error=type(exc).__name__,
        )


def _to_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"on", "true", "1"}:
            return True
        if normalized in {"off", "false", "0"}:
            return False
    return None


def _normalize_mode(value: Any) -> str | None:
    if value is None:
        return None
    return _CLOUD_TO_MODE.get(str(value).strip().lower())


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
