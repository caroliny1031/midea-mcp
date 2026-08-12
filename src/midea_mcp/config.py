"""Runtime configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Settings:
    """Local single-user server settings."""

    data_dir: Path
    midea_account: str = ""
    midea_password: str = ""
    midea_cloud_name: str = "美的美居"

    @classmethod
    def from_env(cls) -> Settings:
        """Load settings from environment variables."""
        configured = os.environ.get("MIDEA_MCP_DATA_DIR", "").strip()
        data_dir = Path(configured).expanduser() if configured else Path.cwd() / "data"
        return cls(
            data_dir=data_dir.resolve(),
            midea_account=os.environ.get("MIDEA_ACCOUNT", "").strip(),
            midea_password=os.environ.get("MIDEA_PASSWORD", ""),
            midea_cloud_name=os.environ.get("MIDEA_CLOUD_NAME", "美的美居").strip()
            or "美的美居",
        )

    @property
    def registry_path(self) -> Path:
        """Registry JSON path."""
        return self.data_dir / "devices.json"

    @property
    def secrets_path(self) -> Path:
        """Encrypted secret database path."""
        return self.data_dir / "credentials.enc.json"

    @property
    def master_key_path(self) -> Path:
        """Local AES master key path."""
        return self.data_dir / "master.key"

    @property
    def device_log_path(self) -> Path:
        """Append-only device event log path."""
        return self.data_dir / "device-log.jsonl"
