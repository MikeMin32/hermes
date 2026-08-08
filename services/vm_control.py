"""Invoke the root-owned ``hermes-vm-control`` helper for VM state changes.

The Telegram bot never calls ``qm`` directly.
"""

from __future__ import annotations

import logging
from enum import StrEnum

from config.settings import MAX_VMID, Settings
from models.command import CommandResult
from utils.subprocess import HELPER_SAFE_ENV, run_command

logger = logging.getLogger(__name__)

ALLOWED_OPERATIONS = frozenset({"start", "shutdown", "reboot"})


class VmControlResultCategory(StrEnum):
    SUCCESS = "success"
    INVALID_REQUEST = "invalid_request"
    VALIDATION_FAILED = "validation_failed"
    NOT_ALLOWED = "not_allowed"
    TIMEOUT = "timeout"
    COMMAND_FAILED = "command_failed"
    CONFIGURATION_ERROR = "configuration_error"
    UNEXPECTED_ERROR = "unexpected_error"


class VmControlError(RuntimeError):
    """Raised for local validation failures before the helper is invoked."""

    def __init__(self, category: VmControlResultCategory, message: str = "") -> None:
        super().__init__(message or category.value)
        self.category = category


def validate_vmid(vmid: object) -> int:
    """Require a strict positive integer VMID within bounds."""
    if isinstance(vmid, bool) or not isinstance(vmid, int):
        raise VmControlError(VmControlResultCategory.VALIDATION_FAILED, "invalid_vmid")
    if vmid <= 0 or vmid > MAX_VMID:
        raise VmControlError(VmControlResultCategory.VALIDATION_FAILED, "invalid_vmid")
    return vmid


def validate_operation(operation: object) -> str:
    if not isinstance(operation, str) or operation not in ALLOWED_OPERATIONS:
        raise VmControlError(VmControlResultCategory.VALIDATION_FAILED, "unsupported_operation")
    return operation


def build_vm_control_command(settings: Settings, operation: str, vmid: int) -> list[str]:
    """Build the argv list for the privileged helper."""
    op = validate_operation(operation)
    vid = validate_vmid(vmid)
    if not settings.is_allowed_vmid(vid):
        raise VmControlError(VmControlResultCategory.NOT_ALLOWED, "vmid_not_allowed")
    return [
        *settings.helper_command_prefix,
        settings.vm_control_helper,
        op,
        str(vid),
    ]


def categorize_helper_result(result: CommandResult) -> VmControlResultCategory:
    """Map a helper :class:`CommandResult` onto a stable audit category."""
    if result.timed_out:
        return VmControlResultCategory.TIMEOUT
    if result.executable_missing:
        return VmControlResultCategory.UNEXPECTED_ERROR
    if result.ok:
        return VmControlResultCategory.SUCCESS
    mapping = {
        2: VmControlResultCategory.INVALID_REQUEST,
        3: VmControlResultCategory.NOT_ALLOWED,
        4: VmControlResultCategory.COMMAND_FAILED,
        5: VmControlResultCategory.TIMEOUT,
        6: VmControlResultCategory.CONFIGURATION_ERROR,
        7: VmControlResultCategory.UNEXPECTED_ERROR,
    }
    return mapping.get(result.returncode, VmControlResultCategory.COMMAND_FAILED)


class VmControlService:
    """Run start / graceful shutdown / graceful reboot via the helper."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def run(self, operation: str, vmid: int) -> tuple[CommandResult, VmControlResultCategory]:
        args = build_vm_control_command(self._settings, operation, vmid)
        logger.info("Invoking VM control helper op=%s vmid=%s", operation, vmid)
        result = await run_command(
            args,
            timeout=self._settings.proxmox_action_timeout_seconds,
            log_label="hermes-vm-control",
            inherit_env=False,
            env_overrides=HELPER_SAFE_ENV,
            cwd="/",
        )
        sanitized = CommandResult(
            args=result.args,
            returncode=result.returncode,
            stdout="",
            stderr="",
            duration_seconds=result.duration_seconds,
            timed_out=result.timed_out,
            executable_missing=result.executable_missing,
            error=result.error,
        )
        category = categorize_helper_result(result)
        if category is not VmControlResultCategory.SUCCESS:
            logger.warning(
                "VM control helper failed op=%s vmid=%s category=%s rc=%s",
                operation,
                vmid,
                category.value,
                result.returncode,
            )
        return sanitized, category

    async def start_vm(self, vmid: int) -> tuple[CommandResult, VmControlResultCategory]:
        return await self.run("start", vmid)

    async def shutdown_vm(self, vmid: int) -> tuple[CommandResult, VmControlResultCategory]:
        return await self.run("shutdown", vmid)

    async def reboot_vm(self, vmid: int) -> tuple[CommandResult, VmControlResultCategory]:
        return await self.run("reboot", vmid)
