import pytest
from test_cloud_provider import FakeMeijuCloud, _binding, _provider
from midea_mcp.models import CommandStatus, DesiredACState


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_intake_only(tmp_path, monkeypatch, enabled):
    fake = FakeMeijuCloud()
    provider = _provider(tmp_path, monkeypatch, fake)
    desired = DesiredACState(fresh_air=enabled)
    result = await provider.apply_desired_state(_binding(), desired, "missing")
    assert result.status == CommandStatus.NOT_DELIVERED
    assert not any(path.endswith("/control") for path, _ in fake.calls)
    fake.state.update(fresh_air="off" if enabled else "on", fresh_air_fan_speed=80)
    result = await provider.apply_desired_state(_binding(), desired, "available")
    assert result.status == CommandStatus.ACCEPTED
    assert fake.calls[-1][1]["command"]["control"] == {
        "fresh_air": "on" if enabled else "off", "fresh_air_fan_speed": 80,
    }
