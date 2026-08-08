"""Typed data models shared between services and the Telegram layer."""

from models.command import CommandResult
from models.virtual_machine import VirtualMachine, VmDetails

__all__ = [
    "CommandResult",
    "VirtualMachine",
    "VmDetails",
]
