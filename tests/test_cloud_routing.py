from dataclasses import dataclass

import pytest

from midea_mcp.models import (
    ACState,
    CommandReceipt,
    CommandStatus,
    DeviceBinding,
    ProviderDevice,
    ProviderName,
    utc_now,
)
from midea_mcp.orchestrator import DeviceOrchestrator
from midea_mcp.registry import DeviceRegistry
from midea_mcp.secrets import SecretStore


@dataclass
class FakeProvider:
    name: ProviderName
    result_status: CommandStatus
    observed: ACState
    configured: bool = True
    apply_count: int = 0
    read_count: int = 0

    async def apply_desired_state(self, binding, desired, request_id):
        self.apply_count += 1
        return CommandReceipt(
            request_id=request_id,
            status=self.result_status,
            provider=self.name,
            requested=desired.to_dict(),
            delivery=(
                "unknown"
                if self.result_status == CommandStatus.DELIVERY_UNKNOWN
                else "acknowledged"
            ),
            before=ACState(
                online=True,
                power=False,
                mode="off",
                target_temperature=25.0,
                source=self.name,
                observed_at=utc_now(),
            ).to_dict(),
        )

    async def read_state(self, binding):
        self.read_count += 1
        return self.observed


def _cloud_only(tmp_path, status=CommandStatus.ACCEPTED):
    registry = DeviceRegistry(tmp_path / "devices.json")
    secrets = SecretStore(tmp_path / "credentials.enc.json", tmp_path / "master.key")
    device, _ = registry.reconcile(
        ProviderDevice(
            name="Cloud AC",
            binding=DeviceBinding(
                provider=ProviderName.CLOUD,
                provider_device_id="cloud-456",
                sn_fingerprint="hmac-sha256:cloud",
            ),
        )
    )
    lan = FakeProvider(ProviderName.LAN, CommandStatus.ACCEPTED, ACState())
    cloud = FakeProvider(
        ProviderName.CLOUD,
        status,
        ACState(
            online=True,
            power=True,
            mode="cool",
            target_temperature=25.0,
            source=ProviderName.CLOUD,
            observed_at=utc_now(),
        ),
    )
    return DeviceOrchestrator(registry, secrets, lan, cloud), lan, cloud, device


@pytest.mark.asyncio
async def test_cloud_only_write_is_verified(tmp_path):
    orchestrator, lan, cloud, device = _cloud_only(tmp_path)

    result = await orchestrator.set_device_state(device.id, {"power": True})

    assert result["provider"] == "cloud"
    assert result["status"] == "verified"
    assert cloud.apply_count == 1
    assert cloud.read_count == 1
    assert lan.apply_count == 0


@pytest.mark.asyncio
async def test_cloud_delivery_unknown_is_read_but_never_resent(tmp_path):
    orchestrator, lan, cloud, device = _cloud_only(
        tmp_path,
        status=CommandStatus.DELIVERY_UNKNOWN,
    )
    cloud.observed = ACState(
        online=True,
        power=False,
        mode="off",
        target_temperature=25.0,
        source=ProviderName.CLOUD,
        observed_at=utc_now(),
    )

    result = await orchestrator.set_device_state(device.id, {"power": True})

    assert result["status"] == "delivery_unknown"
    assert result["verification"] == "mismatched"
    assert cloud.apply_count == 1
    assert cloud.read_count == 1
    assert lan.apply_count == 0


@pytest.mark.asyncio
async def test_refresh_uses_cloud_when_no_usable_lan_route(tmp_path):
    orchestrator, _lan, cloud, device = _cloud_only(tmp_path)

    result = await orchestrator.refresh_device(device.id)

    assert result["provider"] == "cloud"
    assert result["state"]["source"] == "cloud"
    assert cloud.read_count == 1


@pytest.mark.asyncio
async def test_lan_remains_preferred_when_both_routes_are_usable(tmp_path):
    orchestrator, lan, cloud, device = _cloud_only(tmp_path)
    device.bindings.append(
        DeviceBinding(
            provider=ProviderName.LAN,
            provider_device_id="lan-789",
            protocol_version=2,
            address="192.168.1.20",
        )
    )
    lan.observed = ACState(
        online=True,
        power=True,
        mode="cool",
        target_temperature=25.0,
        source=ProviderName.LAN,
        observed_at=utc_now(),
    )
    orchestrator.registry.update(device)

    result = await orchestrator.set_device_state(device.id, {"power": True})

    assert result["provider"] == "lan"
    assert lan.apply_count == 1
    assert cloud.apply_count == 0
