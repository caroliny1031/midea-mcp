import pytest

import midea_mcp.providers.cloud as cloud_module
from midea_mcp.models import (
    CommandStatus,
    DesiredACState,
    DeviceBinding,
    ProviderName,
)
from midea_mcp.providers.cloud import CloudProvider
from midea_mcp.secrets import SecretStore


class FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return None


class FakeMeijuCloud:
    def __init__(self, *, login=True, state=None, control_response=None):
        self.login_result = login
        self.state = state or {
            "power": "on",
            "mode": "cool",
            "temperature": 25,
            "small_temperature": 0.5,
            "indoor_temperature": 27,
            "ptc": "on",
        }
        self.control_response = (
            {"message": "ok"} if control_response is None else control_response
        )
        self.calls = []

    async def login(self):
        return self.login_result

    async def _api_request(self, endpoint, data):
        self.calls.append((endpoint, data))
        if endpoint.endswith("/status/lua/get"):
            return dict(self.state)
        if endpoint.endswith("/lua/control"):
            return self.control_response
        raise AssertionError(endpoint)


def _provider(tmp_path, monkeypatch, fake_cloud):
    secrets = SecretStore(
        tmp_path / "credentials.enc.json",
        tmp_path / "master.key",
    )
    monkeypatch.setattr(cloud_module.aiohttp, "ClientSession", FakeSession)
    monkeypatch.setattr(
        cloud_module,
        "get_midea_cloud",
        lambda **_kwargs: fake_cloud,
    )
    return CloudProvider(
        secrets,
        account="account",
        password="password",
        cloud_name="美的美居",
    )


def _binding():
    return DeviceBinding(
        provider=ProviderName.CLOUD,
        provider_device_id="cloud-123",
        device_type=0xAC,
    )


@pytest.mark.asyncio
async def test_cloud_read_normalizes_ac_state(tmp_path, monkeypatch):
    fake = FakeMeijuCloud()
    provider = _provider(tmp_path, monkeypatch, fake)

    state = await provider.read_state(_binding())

    assert state.source == ProviderName.CLOUD
    assert state.power is True
    assert state.mode == "cool"
    assert state.target_temperature == 25.5
    assert state.current_temperature == 27.0
    assert state.aux_heat is True


@pytest.mark.asyncio
async def test_cloud_temperature_write_carries_current_context(tmp_path, monkeypatch):
    fake = FakeMeijuCloud()
    provider = _provider(tmp_path, monkeypatch, fake)

    receipt = await provider.apply_desired_state(
        _binding(),
        DesiredACState(target_temperature=26.5),
        "request-id",
    )

    assert receipt.status == CommandStatus.ACCEPTED
    assert receipt.provider == ProviderName.CLOUD
    assert receipt.before["power"] is True
    assert len(fake.calls) == 2
    endpoint, payload = fake.calls[1]
    assert endpoint.endswith("/lua/control")
    assert payload["command"]["control"] == {
        "power": "on",
        "mode": "cool",
        "temperature": 26,
        "small_temperature": 0.5,
    }
    assert payload["command"]["status"]["temperature"] == 25


@pytest.mark.asyncio
async def test_cloud_aux_heat_write_uses_ptc_field(tmp_path, monkeypatch):
    fake = FakeMeijuCloud()
    provider = _provider(tmp_path, monkeypatch, fake)

    receipt = await provider.apply_desired_state(
        _binding(),
        DesiredACState(power=True, mode="heat", aux_heat=True),
        "request-id",
    )

    assert receipt.status == CommandStatus.ACCEPTED
    endpoint, payload = fake.calls[1]
    assert endpoint.endswith("/lua/control")
    assert payload["command"]["control"] == {
        "power": "on",
        "mode": "heat",
        "ptc": "on",
    }


@pytest.mark.asyncio
async def test_cloud_inconclusive_response_is_delivery_unknown(tmp_path, monkeypatch):
    fake = FakeMeijuCloud(control_response=False)
    fake.control_response = None
    provider = _provider(tmp_path, monkeypatch, fake)

    receipt = await provider.apply_desired_state(
        _binding(),
        DesiredACState(power=False),
        "request-id",
    )

    assert receipt.status == CommandStatus.DELIVERY_UNKNOWN
    assert receipt.delivery == "unknown"
    assert len([call for call in fake.calls if call[0].endswith("/lua/control")]) == 1


@pytest.mark.asyncio
async def test_cloud_login_failure_is_not_delivered(tmp_path, monkeypatch):
    fake = FakeMeijuCloud(login=False)
    provider = _provider(tmp_path, monkeypatch, fake)

    receipt = await provider.apply_desired_state(
        _binding(),
        DesiredACState(power=True),
        "request-id",
    )

    assert receipt.status == CommandStatus.NOT_DELIVERED
    assert receipt.delivery == "not_attempted"
    assert fake.calls == []
