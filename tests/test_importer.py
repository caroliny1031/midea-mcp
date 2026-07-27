import json

from midea_mcp.importers import import_ha_v3_path
from midea_mcp.models import ProviderName
from midea_mcp.registry import DeviceRegistry
from midea_mcp.secrets import SecretStore


def test_imports_flat_ha_v3_ac_json_and_encrypts_credentials(tmp_path):
    token = "01" * 64
    key = "02" * 32
    source = tmp_path / "123.json"
    source.write_text(
        json.dumps(
            {
                "name": "Living room AC",
                "device_id": 123456789,
                "type": 0xAC,
                "protocol": 3,
                "ip_address": "192.168.1.10",
                "port": 6444,
                "token": token,
                "key": key,
                "model": "22001001",
                "subtype": 0,
                "sn": "RAW-SERIAL-NUMBER",
            }
        ),
        encoding="utf-8",
    )
    registry = DeviceRegistry(tmp_path / "devices.json")
    secrets = SecretStore(tmp_path / "credentials.enc.json", tmp_path / "master.key")

    imported = import_ha_v3_path(source, registry, secrets)

    assert len(imported) == 1
    device = registry.get(imported[0])
    binding = DeviceRegistry.binding(device, ProviderName.LAN)
    assert binding.provider_device_id == "123456789"
    assert binding.credential_ref == f"lan/{device.id}"
    assert binding.sn_fingerprint.startswith("hmac-sha256:")
    assert "RAW-SERIAL-NUMBER" not in (tmp_path / "devices.json").read_text(
        encoding="utf-8"
    )
    assert token not in (tmp_path / "credentials.enc.json").read_text(encoding="utf-8")


def test_imports_core_config_entries_shape(tmp_path):
    source = tmp_path / "core.config_entries"
    source.write_text(
        json.dumps(
            {
                "version": 1,
                "data": {
                    "entries": [
                        {
                            "domain": "midea_ac_lan",
                            "data": {
                                "name": "AC",
                                "device_id": 999,
                                "type": 0xAC,
                                "protocol": 3,
                                "ip_address": "192.168.1.11",
                                "port": 6444,
                                "token": "03" * 64,
                                "key": "04" * 32,
                            },
                            "options": {},
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    registry = DeviceRegistry(tmp_path / "devices.json")
    secrets = SecretStore(tmp_path / "credentials.enc.json", tmp_path / "master.key")

    imported = import_ha_v3_path(source, registry, secrets)

    assert len(imported) == 1
    assert registry.get(imported[0]).name == "AC"

