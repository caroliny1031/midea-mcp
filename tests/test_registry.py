from midea_mcp.models import DeviceBinding, ProviderDevice, ProviderName
from midea_mcp.registry import DeviceRegistry


def test_reconciles_different_provider_ids_by_sn_fingerprint(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    cloud, _ = registry.reconcile(
        ProviderDevice(
            name="Living room",
            binding=DeviceBinding(
                provider=ProviderName.CLOUD,
                provider_device_id="cloud-123",
                sn_fingerprint="hmac-sha256:same",
            ),
        )
    )
    lan, created = registry.reconcile(
        ProviderDevice(
            name="Living room",
            binding=DeviceBinding(
                provider=ProviderName.LAN,
                provider_device_id="987654321",
                sn_fingerprint="hmac-sha256:same",
            ),
        )
    )

    assert created is False
    assert lan.id == cloud.id
    assert {binding.provider for binding in lan.bindings} == {
        ProviderName.CLOUD,
        ProviderName.LAN,
    }
    assert {
        binding.provider_device_id for binding in lan.bindings
    } == {"cloud-123", "987654321"}


def test_does_not_assume_equal_or_different_ids_are_same_without_fingerprint(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    cloud, _ = registry.reconcile(
        ProviderDevice(
            name="Cloud AC",
            binding=DeviceBinding(
                provider=ProviderName.CLOUD,
                provider_device_id="123",
            ),
        )
    )
    lan, created = registry.reconcile(
        ProviderDevice(
            name="LAN AC",
            binding=DeviceBinding(
                provider=ProviderName.LAN,
                provider_device_id="123",
            ),
        )
    )

    assert created is True
    assert cloud.id != lan.id
    assert len(registry.list()) == 2


def test_registry_round_trip_preserves_bindings(tmp_path):
    path = tmp_path / "devices.json"
    registry = DeviceRegistry(path)
    device, _ = registry.reconcile(
        ProviderDevice(
            name="Bedroom AC",
            binding=DeviceBinding(
                provider=ProviderName.LAN,
                provider_device_id="456",
                protocol_version=3,
                address="192.168.1.5",
                sn_fingerprint="hmac-sha256:fingerprint",
            ),
        )
    )

    loaded = DeviceRegistry(path).get(device.id)
    assert loaded.id == device.id
    assert loaded.bindings[0].provider == ProviderName.LAN
    assert loaded.bindings[0].provider_device_id == "456"

