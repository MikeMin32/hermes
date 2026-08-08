"""Message text rendering.

All dynamic values are escaped before they enter the HTML output. VM pages show
only VMID, status and uptime — never names, IPs, RDP, GOST or proxy details.
"""

from __future__ import annotations

from collections.abc import Sequence

from models.virtual_machine import VirtualMachine, VmDetails
from utils.formatters import (
    EMPTY_VALUE,
    SYMBOL_DONE,
    SYMBOL_FAILED,
    SYMBOL_RUNNING,
    SYMBOL_UNAVAILABLE,
    escape,
    format_uptime,
    vm_status_label,
    vm_status_symbol,
)

MAIN_MENU_TEXT = "🪽 <b>Hermes Relay</b>\n\nSelect a section."


def render_main_menu() -> str:
    return MAIN_MENU_TEXT


def render_vm_list(machines: Sequence[VirtualMachine]) -> str:
    lines = ["🖥 <b>Virtual Machines</b>", ""]
    if not machines:
        lines.append("No virtual machines are available.")
        return "\n".join(lines)
    for vm in machines:
        lines.append(
            f"{vm_status_symbol(vm.status)} VM{vm.vmid} — {escape(vm_status_label(vm.status))}"
        )
    return "\n".join(lines)


def render_vm_details(details: VmDetails) -> str:
    vm = details.vm
    lines = [
        f"🖥 <b>VM{vm.vmid}</b>",
        "",
        f"Status: {vm_status_symbol(vm.status)} {escape(vm_status_label(vm.status))}",
    ]
    if vm.is_running:
        lines.append(
            f"Uptime: {escape(format_uptime(vm.uptime_seconds))}"
            if vm.uptime_seconds is not None
            else f"Uptime: {EMPTY_VALUE}"
        )
    return "\n".join(lines)


def render_vm_action_progress(vmid: int, action_label: str) -> str:
    return f"{SYMBOL_RUNNING} {escape(action_label)} VM{vmid}…"


def render_vm_confirmation(vmid: int, action_label: str) -> str:
    return (
        f"{SYMBOL_UNAVAILABLE} <b>{escape(action_label)} VM{vmid}?</b>\n\n"
        "Confirm to continue. This confirmation expires shortly."
    )


def render_vm_action_result(
    *,
    vmid: int,
    action_label: str,
    success: bool,
    details: VmDetails | None,
    reason: str | None = None,
    transitional_note: str | None = None,
) -> str:
    header = (
        f"{SYMBOL_DONE} {escape(action_label)} completed for VM{vmid}"
        if success
        else f"{SYMBOL_FAILED} {escape(action_label)} failed for VM{vmid}"
    )
    lines = [header]
    if transitional_note:
        lines.extend(["", escape(transitional_note)])
    if not success and reason:
        lines.extend(["", escape(reason)])
    if details is not None:
        lines.extend(["", render_vm_details(details)])
    return "\n".join(lines)
