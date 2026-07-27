from midea_mcp.secrets import SecretStore


def test_credentials_are_encrypted_at_rest(tmp_path):
    store = SecretStore(tmp_path / "credentials.enc.json", tmp_path / "master.key")
    token = "ab" * 64
    key = "cd" * 32
    store.put(
        "lan/device",
        {"candidates": [{"token": token, "key": key, "source": "test"}]},
    )

    raw = (tmp_path / "credentials.enc.json").read_text(encoding="utf-8")
    assert token not in raw
    assert key not in raw
    assert store.get("lan/device")["candidates"][0]["token"] == token


def test_passphrase_backup_round_trip_uses_a_different_master_key(tmp_path):
    first = SecretStore(tmp_path / "a.enc.json", tmp_path / "a.key")
    first.put("lan/device", {"candidates": [{"token": "aa" * 64, "key": "bb" * 32}]})
    backup = tmp_path / "backup.json"

    assert first.export_backup(backup, "correct horse battery staple") == 1
    assert "aa" * 64 not in backup.read_text(encoding="utf-8")

    second = SecretStore(tmp_path / "b.enc.json", tmp_path / "b.key")
    assert second.import_backup(backup, "correct horse battery staple") == 1
    assert second.get("lan/device") == first.get("lan/device")


def test_fingerprint_is_stable_but_does_not_contain_sn(tmp_path):
    store = SecretStore(tmp_path / "credentials.enc.json", tmp_path / "master.key")
    fingerprint = store.fingerprint(" 1234-SECRET-SN ")

    assert fingerprint == store.fingerprint("1234-SECRET-SN")
    assert "SECRET" not in fingerprint

