"""AES-GCM encrypted credential storage and backup."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .errors import SecretStoreError
from .models import utc_now

_AAD_PREFIX = b"midea-mcp:credential:"
_BACKUP_AAD = b"midea-mcp:backup:v1"


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value.encode("ascii"))


class SecretStore:
    """Small encrypted JSON secret store for a local single-user process."""

    def __init__(self, database_path: Path, key_path: Path) -> None:
        self._database_path = database_path
        self._key_path = key_path
        self._database_path.parent.mkdir(parents=True, exist_ok=True)
        self._key = self._load_or_create_key()

    def _load_or_create_key(self) -> bytes:
        configured = os.environ.get("MIDEA_MCP_MASTER_KEY", "").strip()
        if configured:
            try:
                key = _b64decode(configured)
            except (ValueError, TypeError) as exc:
                raise SecretStoreError("MIDEA_MCP_MASTER_KEY is not valid base64") from exc
            if len(key) != 32:
                raise SecretStoreError("MIDEA_MCP_MASTER_KEY must decode to 32 bytes")
            return key

        if self._key_path.exists():
            try:
                key = _b64decode(self._key_path.read_text(encoding="ascii").strip())
            except (OSError, ValueError, TypeError) as exc:
                raise SecretStoreError("Unable to read the local master key") from exc
            if len(key) != 32:
                raise SecretStoreError("The local master key has an invalid length")
            return key

        key = AESGCM.generate_key(bit_length=256)
        self._key_path.write_text(_b64encode(key), encoding="ascii")
        try:
            self._key_path.chmod(0o600)
        except OSError:
            pass
        return key

    def _load_database(self) -> dict[str, Any]:
        if not self._database_path.exists():
            return {"version": 1, "records": {}}
        try:
            data = json.loads(self._database_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SecretStoreError("Unable to read encrypted credential database") from exc
        if data.get("version") != 1 or not isinstance(data.get("records"), dict):
            raise SecretStoreError("Unsupported encrypted credential database format")
        return data

    def _save_database(self, data: dict[str, Any]) -> None:
        temporary = self._database_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        try:
            temporary.chmod(0o600)
        except OSError:
            pass
        temporary.replace(self._database_path)

    def put(self, reference: str, value: dict[str, Any]) -> None:
        """Encrypt and store one credential record."""
        if not reference or reference.startswith("/") or ".." in reference:
            raise SecretStoreError("Invalid credential reference")
        plaintext = json.dumps(value, separators=(",", ":"), sort_keys=True).encode()
        nonce = secrets.token_bytes(12)
        aad = _AAD_PREFIX + reference.encode()
        ciphertext = AESGCM(self._key).encrypt(nonce, plaintext, aad)
        database = self._load_database()
        database["records"][reference] = {
            "nonce": _b64encode(nonce),
            "ciphertext": _b64encode(ciphertext),
            "updated_at": utc_now(),
        }
        self._save_database(database)

    def get(self, reference: str) -> dict[str, Any]:
        """Decrypt one credential record."""
        record = self._load_database()["records"].get(reference)
        if record is None:
            raise SecretStoreError(f"Credential reference not found: {reference}")
        try:
            plaintext = AESGCM(self._key).decrypt(
                _b64decode(record["nonce"]),
                _b64decode(record["ciphertext"]),
                _AAD_PREFIX + reference.encode(),
            )
            value = json.loads(plaintext)
        except (KeyError, ValueError, json.JSONDecodeError) as exc:
            raise SecretStoreError(f"Credential record cannot be decrypted: {reference}") from exc
        if not isinstance(value, dict):
            raise SecretStoreError(f"Credential record has an invalid type: {reference}")
        return value

    def has(self, reference: str | None) -> bool:
        """Return whether a reference exists without decrypting it."""
        return bool(reference) and reference in self._load_database()["records"]

    def fingerprint(self, value: str | None) -> str | None:
        """Create a keyed fingerprint suitable for registry matching and logs."""
        if not value:
            return None
        normalized = "".join(value.split()).upper().encode()
        digest = hmac.new(self._key, normalized, hashlib.sha256).hexdigest()
        return f"hmac-sha256:{digest}"

    def export_backup(self, output_path: Path, passphrase: str) -> int:
        """Export all decrypted records inside a passphrase-encrypted AES-GCM backup."""
        if len(passphrase) < 12:
            raise SecretStoreError("Backup passphrase must contain at least 12 characters")
        database = self._load_database()
        records = {
            reference: self.get(reference) for reference in database["records"]
        }
        payload = json.dumps(
            {"version": 1, "created_at": utc_now(), "records": records},
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
        salt = secrets.token_bytes(16)
        key = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(passphrase.encode())
        nonce = secrets.token_bytes(12)
        ciphertext = AESGCM(key).encrypt(nonce, payload, _BACKUP_AAD)
        envelope = {
            "format": "midea-mcp-encrypted-backup",
            "version": 1,
            "kdf": "scrypt-n32768-r8-p1",
            "salt": _b64encode(salt),
            "nonce": _b64encode(nonce),
            "ciphertext": _b64encode(ciphertext),
        }
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
        try:
            output_path.chmod(0o600)
        except OSError:
            pass
        return len(records)

    def import_backup(self, input_path: Path, passphrase: str) -> int:
        """Decrypt and merge a backup into this secret store."""
        try:
            envelope = json.loads(input_path.read_text(encoding="utf-8"))
            if (
                envelope.get("format") != "midea-mcp-encrypted-backup"
                or envelope.get("version") != 1
            ):
                raise SecretStoreError("Unsupported credential backup format")
            salt = _b64decode(envelope["salt"])
            key = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(
                passphrase.encode()
            )
            plaintext = AESGCM(key).decrypt(
                _b64decode(envelope["nonce"]),
                _b64decode(envelope["ciphertext"]),
                _BACKUP_AAD,
            )
            payload = json.loads(plaintext)
        except SecretStoreError:
            raise
        except (OSError, KeyError, ValueError, json.JSONDecodeError) as exc:
            raise SecretStoreError("Unable to decrypt credential backup") from exc
        records = payload.get("records")
        if not isinstance(records, dict):
            raise SecretStoreError("Credential backup has no records")
        for reference, value in records.items():
            if not isinstance(value, dict):
                raise SecretStoreError("Credential backup contains an invalid record")
            self.put(reference, value)
        return len(records)

