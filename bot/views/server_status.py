"""Message text for the Server Status section."""

from __future__ import annotations

from models.server_status import ServerStatus
from utils.formatters import escape, format_bytes_as_gb, format_uptime, format_usage_percent


def render_server_status(status: ServerStatus) -> str:
    """Render a concise Telegram-friendly status page."""
    lines = ["📊 <b>Server Status</b>", ""]

    lines.append("🧠 <b>RAM</b>")
    if status.has_ram:
        lines.append(f"Used: {escape(format_bytes_as_gb(status.ram_used_bytes))}")
        lines.append(f"Free: {escape(format_bytes_as_gb(status.ram_available_bytes))}")
        lines.append(f"Total: {escape(format_bytes_as_gb(status.ram_total_bytes))}")
    else:
        lines.append("Unavailable")

    lines.append("")
    lines.append("💾 <b>System Storage</b>")
    if status.has_system_storage:
        lines.append(f"Used: {escape(format_bytes_as_gb(status.system_storage_used_bytes))}")
        lines.append(f"Free: {escape(format_bytes_as_gb(status.system_storage_free_bytes))}")
        lines.append(f"Total: {escape(format_bytes_as_gb(status.system_storage_total_bytes))}")
    else:
        lines.append("Unavailable")

    lines.append("")
    lines.append("🗄 <b>VM Storage</b>")
    if status.has_vm_storage:
        lines.append(f"Used: {escape(format_bytes_as_gb(status.vm_storage_used_bytes))}")
        lines.append(f"Free: {escape(format_bytes_as_gb(status.vm_storage_free_bytes))}")
        lines.append(f"Total: {escape(format_bytes_as_gb(status.vm_storage_total_bytes))}")
        lines.append(f"Usage: {escape(format_usage_percent(status.vm_storage_usage_percent))}")
    else:
        lines.append("Unavailable")

    lines.append("")
    # PV size from LVM metadata — not the whole raw NVMe device capacity.
    lines.append("💽 <b>Physical Storage</b>")
    if status.has_physical_storage:
        lines.append(f"Total: {escape(format_bytes_as_gb(status.physical_storage_total_bytes))}")
    else:
        lines.append("Unavailable")

    lines.append("")
    lines.append("⏱ <b>Uptime</b>")
    if status.has_uptime:
        lines.append(escape(format_uptime(status.uptime_seconds)))
    else:
        lines.append("Unavailable")

    return "\n".join(lines)
