from midea_mcp.models import DesiredACState, DeviceBinding, ProviderName
from midea_mcp.providers.lan import LanProvider


def test_normalizes_ac_state_without_exposing_protocol_fields():
    state = LanProvider._normalize_state(
        {
            "power": True,
            "mode": 2,
            "target_temperature": 26,
            "indoor_temperature": 27.5,
            "token": "must-not-leak",
        }
    )

    assert state.to_dict() == {
        "online": True,
        "power": True,
        "mode": "cool",
        "target_temperature": 26.0,
        "current_temperature": 27.5,
        "aux_heat": None,
        "source": "lan",
        "observed_at": state.observed_at,
    }


def test_power_off_normalizes_mode_to_off():
    state = LanProvider._normalize_state({"power": False, "mode": 2})
    assert state.mode == "off"


def test_power_mode_and_temperature_use_one_combined_write():
    class FakeDevice:
        def __init__(self):
            self.calls = []

        def set_target_temperature(self, **kwargs):
            self.calls.append(("set_target_temperature", kwargs))

        def set_attribute(self, *args):
            self.calls.append(("set_attribute", args))

    device = FakeDevice()
    desired = DesiredACState(power=True, mode="cool", target_temperature=26.0)

    LanProvider._send_one_desired_state(device, desired)

    assert device.calls == [
        (
            "set_target_temperature",
            {"target_temperature": 26.0, "mode": 2, "zone": None},
        )
    ]


def test_partial_write_refreshes_attributes_before_building_message(tmp_path, monkeypatch):
    events = []

    class FakeDevice:
        attributes = {}

        def refresh_status(self, check_protocol):
            events.append(("refresh_status", check_protocol))
            self.attributes = {
                "power": True,
                "mode": 2,
                "target_temperature": 24.0,
                "indoor_temperature": 23.5,
            }

        def set_target_temperature(self, **kwargs):
            events.append(("set_target_temperature", kwargs, dict(self.attributes)))

        def close_socket(self):
            events.append(("close_socket",))

    provider = LanProvider(secret_store=None)
    monkeypatch.setattr(
        provider,
        "_connect_with_credentials",
        lambda _binding: FakeDevice(),
    )

    receipt = provider._apply_desired_state_sync(
        DeviceBinding(
            provider=ProviderName.LAN,
            provider_device_id="123",
            protocol_version=3,
            address="192.168.1.10",
        ),
        DesiredACState(target_temperature=26.0),
        "request-id",
    )

    assert receipt.before["power"] is True
    assert events[0] == ("refresh_status", True)
    assert events[1][0] == "set_target_temperature"
    assert events[1][2]["power"] is True
