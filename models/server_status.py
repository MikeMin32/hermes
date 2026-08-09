"""Host resource snapshot for the Server Status section."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class ServerStatus:
    """Read-only host metrics surfaced on the Server Status page.

    Byte fields are ``None`` when that metric could not be collected. Values are
    never exposed raw to Telegram — the view layer formats them.
    """

    ram_total_bytes: int | None = None
    ram_used_bytes: int | None = None
    ram_available_bytes: int | None = None
    disk_total_bytes: int | None = None
    disk_used_bytes: int | None = None
    disk_free_bytes: int | None = None
    uptime_seconds: int | None = None

    @property
    def has_ram(self) -> bool:
        return (
            self.ram_total_bytes is not None
            and self.ram_used_bytes is not None
            and self.ram_available_bytes is not None
        )

    @property
    def has_disk(self) -> bool:
        return (
            self.disk_total_bytes is not None
            and self.disk_used_bytes is not None
            and self.disk_free_bytes is not None
        )

    @property
    def has_uptime(self) -> bool:
        return self.uptime_seconds is not None

    @property
    def has_any_metric(self) -> bool:
        return self.has_ram or self.has_disk or self.has_uptime
