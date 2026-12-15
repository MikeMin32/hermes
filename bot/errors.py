"""User-facing error text.

Every message here is safe to show in Telegram: no stack traces, no command
output, no credentials, no infrastructure details.
"""

from __future__ import annotations

from utils.formatters import SYMBOL_FAILED, SYMBOL_UNAVAILABLE, format_vm_label

UNEXPECTED = (
    f"{SYMBOL_FAILED} Something went wrong while handling that request.\n\n"
    "Try again, or use /start to return to the menu."
)

INVALID_CALLBACK = f"{SYMBOL_UNAVAILABLE} That action is not valid any more."

PROXMOX_UNAVAILABLE = (
    f"{SYMBOL_UNAVAILABLE} The VM list is unavailable right now.\n\nTry again in a moment."
)

SERVER_STATUS_UNAVAILABLE = f"{SYMBOL_UNAVAILABLE} Unable to read server status."

RATE_LIMITED = (
    f"{SYMBOL_UNAVAILABLE} Too many privileged actions. Please wait a moment and try again."
)

ACTION_EXPIRED = f"{SYMBOL_UNAVAILABLE} That confirmation has expired. Request the action again."

ACTION_ALREADY_USED = (
    f"{SYMBOL_UNAVAILABLE} That confirmation was already used. Request the action again."
)

ACTION_DENIED = f"{SYMBOL_UNAVAILABLE} That action is not available."

UNABLE_LOAD_RECORDS = f"{SYMBOL_UNAVAILABLE} Unable to load records."

UNABLE_SAVE_RECORD = f"{SYMBOL_UNAVAILABLE} Unable to save the record."

UNABLE_UPDATE_REMINDERS = f"{SYMBOL_UNAVAILABLE} Unable to update reminder settings."

INVALID_DATE = f"{SYMBOL_UNAVAILABLE} Invalid date."

INVALID_VALUE = f"{SYMBOL_UNAVAILABLE} Invalid value."

RECORD_UNAVAILABLE = f"{SYMBOL_UNAVAILABLE} That record is not available."

SYNC_FAILED = (
    f"{SYMBOL_UNAVAILABLE} Could not update VM Control. The renewal was not saved."
)


def vm_not_found(vmid: int) -> str:
    return (
        f"{SYMBOL_UNAVAILABLE} {format_vm_label(vmid)} is not available.\n\n"
        "Refresh the list and try again."
    )


def vm_state_changed(vmid: int, expected: str, actual: str) -> str:
    return (
        f"{SYMBOL_UNAVAILABLE} {format_vm_label(vmid)} is no longer {expected} "
        f"(current state: {actual}).\n\n"
        "The operation was not started. Refresh to see the current state."
    )


def vm_busy(vmid: int) -> str:
    return (
        f"{SYMBOL_UNAVAILABLE} Another operation is already running for "
        f"{format_vm_label(vmid)}"
    )
