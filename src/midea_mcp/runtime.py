"""Lazy runtime assembly."""

from __future__ import annotations

from dataclasses import dataclass

from .config import Settings
from .device_log import DeviceEventLog
from .orchestrator import DeviceOrchestrator
from .providers.cloud import CloudProvider
from .providers.lan import LanProvider
from .registry import DeviceRegistry
from .secrets import SecretStore


@dataclass(slots=True)
class Runtime:
    """Long-lived local process dependencies."""

    settings: Settings
    secrets: SecretStore
    registry: DeviceRegistry
    device_log: DeviceEventLog
    orchestrator: DeviceOrchestrator


def build_runtime(settings: Settings | None = None) -> Runtime:
    """Create all application services."""
    resolved = settings or Settings.from_env()
    resolved.data_dir.mkdir(parents=True, exist_ok=True)
    secrets = SecretStore(resolved.secrets_path, resolved.master_key_path)
    registry = DeviceRegistry(resolved.registry_path)
    device_log = DeviceEventLog(resolved.device_log_path)
    lan = LanProvider(secrets)
    cloud = CloudProvider(
        secrets,
        account=resolved.midea_account,
        password=resolved.midea_password,
        cloud_name=resolved.midea_cloud_name,
    )
    orchestrator = DeviceOrchestrator(registry, secrets, lan, cloud, device_log)
    return Runtime(
        settings=resolved,
        secrets=secrets,
        registry=registry,
        device_log=device_log,
        orchestrator=orchestrator,
    )
