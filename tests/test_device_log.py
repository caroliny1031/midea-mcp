from dataclasses import dataclass

import pytest

from midea_mcp.device_log import DeviceEventLog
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
    observed: ACState

    async def read_state(self, _binding):
        return self.observed

    async def apply_desired_state(self, _binding, desired, request_id):
        return CommandReceipt(
            request_id=request_id,
            status=CommandStatus.ACCEPTED,
            provider=ProviderName.LAN,
            requested=desired.to_dict(),
            delivery="acknowledged",
            before=ACState(
                online=True,
                power=False,
                mode="off",
                target_temperature=25.0,
                current_temperature=28.0,
                source=ProviderName.LAN,
                observed_at=utc_now(),
            ).to_dict(),
        )


class FakeCloud:
    configured = False


class FailingLan(FakeLan):
    async def apply_desired_state(self, _binding, _desired, _request_id):
        raise RuntimeError("provider bug after an uncertain delivery")


def _setup(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    secrets = SecretStore(tmp_path / "credentials.enc.json", tmp_path / "master.key")
    device, _ = registry.reconcile(
        ProviderDevice(
            name="Logged AC",
            binding=DeviceBinding(
                provider=ProviderName.LAN,
                provider_device_id="lan-device",
                protocol_version=2,
            ),
        )
    )
    lan = FakeLan(
        ACState(
            online=True,
            power=False,
            mode="off",
            target_temperature=25.0,
            current_temperature=28.0,
            source=ProviderName.LAN,
            observed_at=utc_now(),
        )
    )
    event_log = DeviceEventLog(tmp_path / "device-log.jsonl")
    orchestrator = DeviceOrchestrator(registry, secrets, lan, FakeCloud(), event_log)
    return orchestrator, lan, device, event_log


@pytest.mark.asyncio
async def test_refresh_logs_control_sensor_and_availability_changes(tmp_path):
    orchestrator, lan, device, _event_log = _setup(tmp_path)
    await orchestrator.refresh_device(device.id)

    lan.observed = ACState(
        online=False,
        power=True,
        mode="dry",
        target_temperature=23.5,
        current_temperature=27.5,
        source=ProviderName.LAN,
        observed_at=utc_now(),
    )
    await orchestrator.refresh_device(device.id)

    result = orchestrator.get_device_log(device_id=device.id, limit=10)
    assert [event["event_type"] for event in result["events"]] == [
        "availability_change",
        "sensor_change",
        "state_change",
        "state_snapshot",
    ]
    state_change = result["events"][2]
    assert state_change["changed_fields"] == [
        "power",
        "mode",
        "target_temperature",
    ]
    assert state_change["before"]["mode"] == "off"
    assert state_change["after"]["mode"] == "dry"
    assert state_change["attribution"] == "external_unknown"
    assert state_change["observed_via"] == "lan"
    assert state_change["timestamp_utc"].endswith("Z")
    assert state_change["timestamp_beijing"].endswith("+08:00")


@pytest.mark.asyncio
async def test_write_and_observed_change_share_request_id(tmp_path):
    orchestrator, lan, device, _event_log = _setup(tmp_path)
    await orchestrator.refresh_device(device.id)
    lan.observed = ACState(
        online=True,
        power=True,
        mode="cool",
        target_temperature=24.0,
        current_temperature=28.0,
        source=ProviderName.LAN,
        observed_at=utc_now(),
    )

    result = await orchestrator.set_device_state(
        device.id,
        {"power": True, "mode": "cool", "target_temperature": 24},
    )

    assert result["status"] == "verified"
    events = orchestrator.get_device_log(device_id=device.id, limit=2)["events"]
    command, change = events
    assert command["event_type"] == "command_result"
    assert command["requested"]["mode"] == "cool"
    assert command["request_id"] == change["request_id"] == result["request_id"]
    assert change["attribution"] == "midea_mcp_write"


def test_log_filters_and_validation(tmp_path):
    event_log = DeviceEventLog(tmp_path / "device-log.jsonl")
    event_log.append(
        {
            "event_type": "state_change",
            "device_id": "one",
            "changed_fields": ["mode"],
        }
    )
    event_log.append(
        {
            "event_type": "command_result",
            "device_id": "two",
            "requested": {"target_temperature": 24},
        }
    )

    assert event_log.read(field="mode")["count"] == 1
    assert event_log.read(device_id="two")["events"][0]["device_id"] == "two"
    assert event_log.read(event_type="command_result")["count"] == 1
    with pytest.raises(ValueError, match="between 1 and 500"):
        event_log.read(limit=0)
    with pytest.raises(ValueError, match="unsupported"):
        event_log.read(field="token")


@pytest.mark.asyncio
async def test_rejected_write_is_also_audited(tmp_path):
    orchestrator, _lan, device, _event_log = _setup(tmp_path)

    result = await orchestrator.set_device_state(device.id, {"mode": "invalid"})

    assert result["status"] == "rejected"
    event = orchestrator.get_device_log(limit=1)["events"][0]
    assert event["event_type"] == "command_result"
    assert event["status"] == "rejected"
    assert event["requested"] == {"mode": "invalid"}


@pytest.mark.asyncio
async def test_unexpected_provider_failure_is_audited_without_retry(tmp_path):
    orchestrator, lan, device, _event_log = _setup(tmp_path)
    orchestrator.lan = FailingLan(lan.observed)

    result = await orchestrator.set_device_state(device.id, {"power": True})

    assert result["status"] == "delivery_unknown"
    assert result["delivery"] == "unknown"
    event = orchestrator.get_device_log(limit=1)["events"][0]
    assert event["status"] == "delivery_unknown"
    assert event["error"] == "RuntimeError"


def test_log_reader_skips_damaged_lines(tmp_path):
    path = tmp_path / "device-log.jsonl"
    event_log = DeviceEventLog(path)
    event_log.append({"event_type": "state_change", "device_id": "one"})
    with path.open("ab") as stream:
        stream.write(b"{partial")

    result = event_log.read()
    assert result["count"] == 1
    assert result["events"][0]["device_id"] == "one"
