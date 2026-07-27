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
class FakeLan:
    result_status: CommandStatus
    observed: ACState
    before: ACState | None = None
    apply_count: int = 0
    read_count: int = 0
    read_failures: int = 0

    async def apply_desired_state(self, binding, desired, request_id):
        self.apply_count += 1
        return CommandReceipt(
            request_id=request_id,
            status=self.result_status,
            provider=ProviderName.LAN,
            requested=desired.to_dict(),
            delivery=(
                "unknown"
                if self.result_status == CommandStatus.DELIVERY_UNKNOWN
                else "acknowledged"
            ),
            before=self.before.to_dict() if self.before else None,
        )

    async def read_state(self, binding):
        self.read_count += 1
        if self.read_count <= self.read_failures:
            raise OSError("simulated read failure")
        return self.observed


class FakeCloud:
    pass


def _orchestrator(tmp_path, status, observed):
    registry = DeviceRegistry(tmp_path / "devices.json")
    secrets = SecretStore(tmp_path / "credentials.enc.json", tmp_path / "master.key")
    device, _ = registry.reconcile(
        ProviderDevice(
            name="Test AC",
            binding=DeviceBinding(
                provider=ProviderName.LAN,
                provider_device_id="123",
                protocol_version=3,
                address="192.168.1.10",
                port=6444,
                sn_fingerprint="hmac-sha256:test",
            ),
        )
    )
    reference = f"lan/{device.id}"
    secrets.put(
        reference,
        {"candidates": [{"token": "aa" * 64, "key": "bb" * 32}]},
    )
    device.bindings[0].credential_ref = reference
    registry.update(device)
    lan = FakeLan(status, observed)
    orchestrator = DeviceOrchestrator(registry, secrets, lan, FakeCloud())
    return orchestrator, lan, device


@pytest.mark.asyncio
async def test_accepted_write_is_read_back_and_promoted_to_verified(tmp_path):
    orchestrator, lan, device = _orchestrator(
        tmp_path,
        CommandStatus.ACCEPTED,
        ACState(
            online=True,
            power=True,
            mode="cool",
            target_temperature=26.0,
            source=ProviderName.LAN,
            observed_at=utc_now(),
        ),
    )

    result = await orchestrator.set_device_state(
        device.id,
        {"power": True, "mode": "cool", "target_temperature": 26},
    )

    assert result["status"] == "verified"
    assert result["verification"] == "matched"
    assert lan.apply_count == 1
    assert lan.read_count == 1


@pytest.mark.asyncio
async def test_delivery_unknown_performs_one_read_and_never_resends(tmp_path):
    orchestrator, lan, device = _orchestrator(
        tmp_path,
        CommandStatus.DELIVERY_UNKNOWN,
        ACState(
            online=True,
            power=False,
            mode="off",
            target_temperature=24.0,
            source=ProviderName.LAN,
            observed_at=utc_now(),
        ),
    )

    result = await orchestrator.set_device_state(
        device.id,
        {"power": True},
    )

    assert result["status"] == "delivery_unknown"
    assert result["verification"] == "mismatched"
    assert lan.apply_count == 1
    assert lan.read_count == 1


@pytest.mark.asyncio
async def test_delivery_unknown_can_be_verified_by_read_without_resend(tmp_path):
    orchestrator, lan, device = _orchestrator(
        tmp_path,
        CommandStatus.DELIVERY_UNKNOWN,
        ACState(
            online=True,
            power=True,
            mode="cool",
            source=ProviderName.LAN,
            observed_at=utc_now(),
        ),
    )

    result = await orchestrator.set_device_state(device.id, {"mode": "cool"})

    assert result["status"] == "verified"
    assert lan.apply_count == 1
    assert lan.read_count == 1


@pytest.mark.asyncio
async def test_verification_retries_reads_but_never_repeats_write(tmp_path, monkeypatch):
    orchestrator, lan, device = _orchestrator(
        tmp_path,
        CommandStatus.DELIVERY_UNKNOWN,
        ACState(
            online=True,
            power=True,
            source=ProviderName.LAN,
            observed_at=utc_now(),
        ),
    )
    lan.read_failures = 2

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr("midea_mcp.orchestrator.asyncio.sleep", no_wait)
    result = await orchestrator.set_device_state(device.id, {"power": True})

    assert result["status"] == "verified"
    assert lan.apply_count == 1
    assert lan.read_count == 3


@pytest.mark.asyncio
async def test_partial_write_side_effect_is_not_marked_verified(tmp_path):
    orchestrator, lan, device = _orchestrator(
        tmp_path,
        CommandStatus.ACCEPTED,
        ACState(
            online=True,
            power=False,
            mode="off",
            target_temperature=26.0,
            source=ProviderName.LAN,
            observed_at=utc_now(),
        ),
    )
    lan.before = ACState(
        online=True,
        power=True,
        mode="cool",
        target_temperature=24.0,
        source=ProviderName.LAN,
        observed_at=utc_now(),
    )

    result = await orchestrator.set_device_state(
        device.id,
        {"target_temperature": 26},
    )

    assert result["status"] == "accepted"
    assert result["verification"] == "mismatched"
    assert lan.apply_count == 1
    assert lan.read_count == 1


@pytest.mark.asyncio
async def test_not_delivered_is_not_read_or_retried(tmp_path):
    orchestrator, lan, device = _orchestrator(
        tmp_path,
        CommandStatus.NOT_DELIVERED,
        ACState(),
    )

    result = await orchestrator.set_device_state(device.id, {"power": True})

    assert result["status"] == "not_delivered"
    assert lan.apply_count == 1
    assert lan.read_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"power": "yes"},
        {"mode": "invalid"},
        {"target_temperature": 16},
        {"target_temperature": 26.2},
        {"power": False, "mode": "cool"},
        {"mode": "off", "power": True},
        {"fan_speed": "auto"},
    ],
)
async def test_invalid_writes_are_rejected_before_provider_call(tmp_path, changes):
    orchestrator, lan, device = _orchestrator(
        tmp_path,
        CommandStatus.ACCEPTED,
        ACState(),
    )

    result = await orchestrator.set_device_state(device.id, changes)

    assert result["status"] == "rejected"
    assert lan.apply_count == 0
    assert lan.read_count == 0
