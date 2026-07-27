"""Administrative importers for legacy HA V3 credential files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .errors import ValidationError
from .models import DeviceBinding, ProviderDevice, ProviderName, RouteStatus, utc_now
from .registry import DeviceRegistry
from .secrets import SecretStore


def import_ha_v3_path(
    path: Path,
    registry: DeviceRegistry,
    secret_store: SecretStore,
) -> list[str]:
    """Import one legacy JSON file or every supported JSON file in a directory."""
    files = [path]
    if path.is_dir():
        files = sorted(item for item in path.glob("*.json") if item.is_file())
    if not files:
        raise ValidationError(f"No JSON files found under {path}")

    imported: list[str] = []
    failures: list[str] = []
    for file_path in files:
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8"))
            records = _extract_records(payload)
            for record in records:
                device_id = _import_record(record, registry, secret_store)
                if device_id not in imported:
                    imported.append(device_id)
        except (OSError, json.JSONDecodeError, ValidationError) as exc:
            failures.append(f"{file_path.name}: {exc}")
    if not imported:
        detail = "; ".join(failures) if failures else "no midea_ac_lan V3 entries"
        raise ValidationError(f"No V3 AC credential was imported: {detail}")
    return imported


def _extract_records(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []

    # Per-device file written by midea_ac_lan under .storage/midea_ac_lan/.
    if "device_id" in payload and "token" in payload and "key" in payload:
        return [payload]

    # A single exported Home Assistant config entry.
    if isinstance(payload.get("data"), dict) and "device_id" in payload["data"]:
        merged = dict(payload["data"])
        if isinstance(payload.get("options"), dict):
            merged.update(
                {
                    key: value
                    for key, value in payload["options"].items()
                    if value not in (None, "")
                }
            )
        return [merged]

    # Home Assistant .storage/core.config_entries.
    data = payload.get("data")
    entries = data.get("entries") if isinstance(data, dict) else None
    records: list[dict[str, Any]] = []
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("domain") != "midea_ac_lan":
                continue
            raw = dict(entry.get("data") or {})
            raw.update(
                {
                    key: value
                    for key, value in (entry.get("options") or {}).items()
                    if value not in (None, "")
                }
            )
            records.append(raw)
    return records


def _import_record(
    record: dict[str, Any],
    registry: DeviceRegistry,
    secret_store: SecretStore,
) -> str:
    try:
        device_id = str(record["device_id"])
        token = str(record["token"]).strip().lower()
        key = str(record["key"]).strip().lower()
    except KeyError as exc:
        raise ValidationError(f"Missing HA credential field: {exc.args[0]}") from exc

    device_type = _parse_int(record.get("type", 0xAC))
    protocol = _parse_int(record.get("protocol", 3))
    if device_type != 0xAC:
        raise ValidationError(f"Device {device_id} is not an AC (0xAC)")
    if protocol != 3:
        raise ValidationError(f"Device {device_id} is not a V3 device")
    _validate_hex_secret("token", token)
    _validate_hex_secret("key", key)

    fingerprint = secret_store.fingerprint(record.get("sn"))
    binding = DeviceBinding(
        provider=ProviderName.LAN,
        provider_device_id=device_id,
        protocol_version=3,
        address=record.get("ip_address") or record.get("host"),
        port=int(record.get("port") or 6444),
        sn_fingerprint=fingerprint,
        model=str(record.get("model") or ""),
        subtype=int(record.get("subtype") or 0),
        device_type=0xAC,
        mac_fingerprint=secret_store.fingerprint(record.get("mac")),
        last_seen_at=utc_now(),
    )
    discovered = ProviderDevice(
        name=str(record.get("name") or f"Midea AC {device_id[-6:]}"),
        binding=binding,
        online=None,
    )
    device, _ = registry.reconcile(discovered)
    reference = f"lan/{device.id}"
    candidates = [
        {
            "token": token,
            "key": key,
            "source": "ha_v3_import",
        }
    ]
    if secret_store.has(reference):
        existing = secret_store.get(reference)
        candidates = _merge_candidates(
            candidates,
            list(existing.get("candidates") or []),
        )
    secret_store.put(
        reference,
        {
            "version": 1,
            "device_id_hint": device_id,
            "candidates": candidates,
            "updated_at": utc_now(),
        },
    )
    binding.credential_ref = reference
    DeviceRegistry.set_route_status(device, ProviderName.LAN, RouteStatus.READY)
    registry.update(device)
    return device.id


def merge_credential_candidates(
    secret_store: SecretStore,
    reference: str,
    device_id_hint: str,
    new_candidates: list[dict[str, str]],
) -> None:
    """Merge cloud candidates without replacing a known HA credential."""
    existing_candidates: list[dict[str, str]] = []
    if secret_store.has(reference):
        existing_candidates = list(secret_store.get(reference).get("candidates") or [])
    secret_store.put(
        reference,
        {
            "version": 1,
            "device_id_hint": device_id_hint,
            "candidates": _merge_candidates(existing_candidates, new_candidates),
            "updated_at": utc_now(),
        },
    )


def _merge_candidates(
    preferred: list[dict[str, str]],
    additional: list[dict[str, str]],
) -> list[dict[str, str]]:
    merged: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for candidate in [*preferred, *additional]:
        token = str(candidate.get("token") or "").lower()
        key = str(candidate.get("key") or "").lower()
        identity = (token, key)
        if not token or not key or identity in seen:
            continue
        seen.add(identity)
        merged.append({"token": token, "key": key, "source": candidate.get("source", "")})
    return merged


def _parse_int(value: Any) -> int:
    if isinstance(value, int):
        return value
    text = str(value).strip()
    return int(text, 16) if text.lower().startswith("0x") else int(text)


def _validate_hex_secret(name: str, value: str) -> None:
    if len(value) < 32 or len(value) % 2:
        raise ValidationError(f"V3 {name} has an invalid length")
    try:
        bytes.fromhex(value)
    except ValueError as exc:
        raise ValidationError(f"V3 {name} is not hexadecimal") from exc

