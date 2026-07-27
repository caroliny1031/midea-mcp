"""Provider contracts."""

from __future__ import annotations

from typing import Protocol

from ..models import (
    ACState,
    CommandReceipt,
    DesiredACState,
    DeviceBinding,
    ProviderDevice,
)


class ControlProvider(Protocol):
    """Read/write contract shared by LAN and Cloud providers."""

    async def read_state(self, binding: DeviceBinding) -> ACState:
        """Read normalized device state."""

    async def apply_desired_state(
        self,
        binding: DeviceBinding,
        desired: DesiredACState,
        request_id: str,
    ) -> CommandReceipt:
        """Submit one normalized desired state."""


class DeviceProvider(ControlProvider, Protocol):
    """Provider contract for transports that also support discovery."""

    async def discover(self, target: str | None = None) -> list[ProviderDevice]:
        """Discover provider devices."""
