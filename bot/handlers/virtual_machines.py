"""Virtual Machines section.

Handlers stay thin: they validate the callback, delegate to services, and render.
State changes go through the root-owned helper via :mod:`services.vm_control`.
"""

from __future__ import annotations

import logging
import time

from aiogram import F, Router
from aiogram.types import CallbackQuery

from bot import errors
from bot.callbacks.common import NavigationCallback, Section
from bot.callbacks.virtual_machines import (
    VmAction,
    VmConfirmCallback,
    VmDetailsCallback,
    VmListCallback,
    VmRequestCallback,
)
from bot.keyboards.main import main_menu_keyboard
from bot.keyboards.virtual_machines import (
    vm_confirm_keyboard,
    vm_details_keyboard,
    vm_list_keyboard,
    vm_list_navigation_keyboard,
    vm_navigation_keyboard,
)
from bot.ui import acknowledge, edit_callback_message
from bot.views import (
    render_main_menu,
    render_vm_action_progress,
    render_vm_action_result,
    render_vm_confirmation,
    render_vm_details,
    render_vm_list,
)
from models.virtual_machine import VmDetails
from services.container import ServiceContainer
from services.pending_actions import PendingActionOutcome
from services.proxmox import ProxmoxError, ProxmoxService
from services.vm_control import VmControlError, VmControlResultCategory, VmControlService
from utils.logging import log_action

logger = logging.getLogger(__name__)

_POLL_ATTEMPTS = {
    VmAction.START: 4,
    VmAction.SHUTDOWN: 6,
    VmAction.REBOOT: 5,
}

_GENERIC_FAILURE = "The operation could not be completed."
_GENERIC_TIMEOUT = "The operation timed out."
_GENERIC_NOT_ALLOWED = "That operation is not permitted."
_GENERIC_VALIDATION = "The request was rejected."
_GENERIC_CONFIG = "The operation could not be completed."
_VM_FEATURE_DISABLED = "Virtual machine controls are disabled in this environment."


def _vm_services(
    services: ServiceContainer,
) -> tuple[ProxmoxService, VmControlService] | None:
    if (
        not services.settings.vm_feature_enabled
        or services.proxmox is None
        or services.vm_control is None
    ):
        return None
    return services.proxmox, services.vm_control


async def _reject_vm_disabled(callback: CallbackQuery, services: ServiceContainer) -> None:
    await edit_callback_message(
        callback,
        f"{render_main_menu()}\n\n{_VM_FEATURE_DISABLED}",
        main_menu_keyboard(services.settings),
    )


async def _reject_vm_read_rate_limited(
    callback: CallbackQuery, *, user_id: int | None, username: str | None
) -> None:
    await acknowledge(callback, errors.RATE_LIMITED, alert=True)
    log_action(
        user_id=user_id,
        username=username,
        action="vm_read",
        result="not_allowed",
        reason="rate_limited",
    )


def _allow_vm_read(callback: CallbackQuery, services: ServiceContainer) -> bool:
    """Per-user limit for helper-backed list/details. Unauthorized never reaches here."""
    user = callback.from_user
    if user is None:
        return False
    return services.vm_read_rate_limiter.allow(user.id)


async def _load_details(proxmox: ProxmoxService, vm) -> VmDetails:
    try:
        enriched = await proxmox.enrich_vm(vm)
        return VmDetails(vm=enriched)
    except Exception:
        logger.warning("Could not enrich VM %s", vm.vmid, exc_info=False)
        return VmDetails(vm=vm)


async def _show_list(callback: CallbackQuery, proxmox: ProxmoxService) -> None:
    try:
        machines = await proxmox.list_vms()
    except ProxmoxError:
        logger.error("VM list unavailable")
        await edit_callback_message(
            callback, errors.PROXMOX_UNAVAILABLE, vm_list_navigation_keyboard()
        )
        return
    await edit_callback_message(callback, render_vm_list(machines), vm_list_keyboard(machines))


async def _show_details(callback: CallbackQuery, proxmox: ProxmoxService, vmid: int) -> None:
    try:
        vm = await proxmox.get_vm(vmid)
    except ProxmoxError:
        logger.error("Could not load VM %s", vmid)
        await edit_callback_message(
            callback, errors.PROXMOX_UNAVAILABLE, vm_navigation_keyboard(vmid)
        )
        return

    if vm is None:
        await edit_callback_message(
            callback, errors.vm_not_found(vmid), vm_list_navigation_keyboard()
        )
        return

    details = await _load_details(proxmox, vm)
    await edit_callback_message(
        callback, render_vm_details(details), vm_details_keyboard(details.vm)
    )


async def open_section(callback: CallbackQuery, services: ServiceContainer) -> None:
    pair = _vm_services(services)
    if pair is None:
        await acknowledge(callback)
        await _reject_vm_disabled(callback, services)
        return
    if not _allow_vm_read(callback, services):
        user = callback.from_user
        await _reject_vm_read_rate_limited(
            callback,
            user_id=user.id if user else None,
            username=user.username if user else None,
        )
        return
    await acknowledge(callback)
    proxmox, _vm_control = pair
    await _show_list(callback, proxmox)


async def show_list(
    callback: CallbackQuery, callback_data: VmListCallback, services: ServiceContainer
) -> None:
    pair = _vm_services(services)
    if pair is None:
        await acknowledge(callback, "Refreshing…" if callback_data.refresh else None)
        await _reject_vm_disabled(callback, services)
        return
    if not _allow_vm_read(callback, services):
        user = callback.from_user
        await _reject_vm_read_rate_limited(
            callback,
            user_id=user.id if user else None,
            username=user.username if user else None,
        )
        return
    await acknowledge(callback, "Refreshing…" if callback_data.refresh else None)
    proxmox, _vm_control = pair
    await _show_list(callback, proxmox)


async def show_details(
    callback: CallbackQuery, callback_data: VmDetailsCallback, services: ServiceContainer
) -> None:
    pair = _vm_services(services)
    if pair is None:
        await acknowledge(callback, "Refreshing…" if callback_data.refresh else None)
        await _reject_vm_disabled(callback, services)
        return
    if not _allow_vm_read(callback, services):
        user = callback.from_user
        await _reject_vm_read_rate_limited(
            callback,
            user_id=user.id if user else None,
            username=user.username if user else None,
        )
        return
    await acknowledge(callback, "Refreshing…" if callback_data.refresh else None)
    proxmox, _vm_control = pair
    if not services.settings.is_allowed_vmid(callback_data.vmid):
        await edit_callback_message(
            callback,
            errors.vm_not_found(callback_data.vmid),
            vm_list_navigation_keyboard(),
        )
        return
    await _show_details(callback, proxmox, callback_data.vmid)


async def request_action(
    callback: CallbackQuery, callback_data: VmRequestCallback, services: ServiceContainer
) -> None:
    """Create a short-lived pending action and ask for confirmation."""
    user = callback.from_user
    if user is None:
        await acknowledge(callback)
        await edit_callback_message(callback, errors.ACTION_DENIED, vm_list_navigation_keyboard())
        return

    pair = _vm_services(services)
    if pair is None:
        await acknowledge(callback)
        await _reject_vm_disabled(callback, services)
        return
    proxmox, _vm_control = pair

    vmid = callback_data.vmid
    action = callback_data.action

    # Rate-limit pending-action creation (not only confirmed execution).
    if not services.rate_limiter.allow(user.id):
        await acknowledge(callback, errors.RATE_LIMITED, alert=True)
        log_action(
            user_id=user.id,
            username=user.username,
            action=f"vm_{action.value}",
            vmid=vmid,
            result="not_allowed",
            reason="rate_limited",
        )
        return

    await acknowledge(callback)

    if not services.settings.is_allowed_vmid(vmid):
        await edit_callback_message(
            callback, errors.vm_not_found(vmid), vm_list_navigation_keyboard()
        )
        log_action(
            user_id=user.id,
            username=user.username,
            action=f"vm_{action.value}",
            vmid=vmid,
            result="not_allowed",
            reason="not_in_allowlist",
        )
        return

    try:
        vm = await proxmox.get_vm(vmid)
    except ProxmoxError:
        await edit_callback_message(
            callback, errors.PROXMOX_UNAVAILABLE, vm_navigation_keyboard(vmid)
        )
        return

    if vm is None:
        await edit_callback_message(
            callback, errors.vm_not_found(vmid), vm_list_navigation_keyboard()
        )
        return

    expected_before = "stopped" if action is VmAction.START else "running"
    if (action is VmAction.START and not vm.is_stopped) or (
        action is not VmAction.START and not vm.is_running
    ):
        await edit_callback_message(
            callback,
            errors.vm_state_changed(vmid, expected_before, vm.status),
            vm_navigation_keyboard(vmid),
        )
        log_action(
            user_id=user.id,
            username=user.username,
            action=f"vm_{action.value}",
            vmid=vmid,
            result="not_allowed",
            reason="state_mismatch",
        )
        return

    pending = services.pending_actions.create(user_id=user.id, vmid=vmid, operation=action.value)
    await edit_callback_message(
        callback,
        render_vm_confirmation(vmid, action.label),
        vm_confirm_keyboard(pending.action_id, vmid),
    )


async def confirm_action(
    callback: CallbackQuery, callback_data: VmConfirmCallback, services: ServiceContainer
) -> None:
    """Execute a pending action at most once, without burning the token on busy."""
    await acknowledge(callback)
    user = callback.from_user
    if user is None:
        await edit_callback_message(callback, errors.ACTION_DENIED, vm_list_navigation_keyboard())
        return

    pair = _vm_services(services)
    if pair is None:
        await _reject_vm_disabled(callback, services)
        return
    proxmox, vm_control = pair

    # Inspect first (no consume) so a busy VM lock does not destroy the token.
    # Authorization already ran in middleware; still bind to this user.
    outcome, pending = services.pending_actions.inspect(
        action_id=callback_data.action_id, user_id=user.id
    )

    if outcome is PendingActionOutcome.WRONG_USER or outcome is PendingActionOutcome.NOT_FOUND:
        await edit_callback_message(callback, errors.ACTION_DENIED, vm_list_navigation_keyboard())
        log_action(
            user_id=user.id,
            username=user.username,
            action="vm_confirm",
            result="not_allowed",
            request_id=callback_data.action_id[:12],
        )
        return

    if outcome is PendingActionOutcome.EXPIRED:
        await edit_callback_message(callback, errors.ACTION_EXPIRED, vm_list_navigation_keyboard())
        log_action(
            user_id=user.id,
            username=user.username,
            action="vm_confirm",
            result="expired",
            request_id=callback_data.action_id[:12],
        )
        return

    if outcome is PendingActionOutcome.ALREADY_USED:
        await acknowledge(callback, errors.ACTION_ALREADY_USED, alert=True)
        log_action(
            user_id=user.id,
            username=user.username,
            action="vm_confirm",
            result="already_used",
            request_id=callback_data.action_id[:12],
        )
        return

    if pending is None or outcome is not PendingActionOutcome.OK:
        await edit_callback_message(callback, errors.ACTION_DENIED, vm_list_navigation_keyboard())
        log_action(
            user_id=user.id,
            username=user.username,
            action="vm_confirm",
            result="validation_failed",
            request_id=callback_data.action_id[:12],
        )
        return

    try:
        action = VmAction(pending.operation)
    except ValueError:
        # Drop a corrupt pending entry so it cannot be retried.
        services.pending_actions.invalidate(pending.action_id)
        await edit_callback_message(callback, errors.ACTION_DENIED, vm_list_navigation_keyboard())
        log_action(
            user_id=user.id,
            username=user.username,
            action="vm_confirm",
            vmid=pending.vmid,
            result="validation_failed",
            request_id=pending.action_id[:12],
        )
        return

    vmid = pending.vmid
    request_id = pending.action_id

    async with services.vm_locks.acquire(vmid, f"vm_{action.value}") as acquired:
        if not acquired:
            # Token remains valid until TTL so the user can confirm again shortly.
            await acknowledge(callback, errors.vm_busy(vmid), alert=True)
            log_action(
                user_id=user.id,
                username=user.username,
                action=f"vm_{action.value}",
                vmid=vmid,
                result="busy",
                request_id=request_id[:12],
            )
            return

        # Consume only while holding the per-VM lock — still exactly once.
        outcome, pending = services.pending_actions.consume(action_id=request_id, user_id=user.id)
        if outcome is PendingActionOutcome.EXPIRED:
            await edit_callback_message(
                callback, errors.ACTION_EXPIRED, vm_list_navigation_keyboard()
            )
            log_action(
                user_id=user.id,
                username=user.username,
                action="vm_confirm",
                result="expired",
                request_id=request_id[:12],
            )
            return
        if pending is None or outcome is not PendingActionOutcome.OK:
            await acknowledge(callback, errors.ACTION_ALREADY_USED, alert=True)
            log_action(
                user_id=user.id,
                username=user.username,
                action="vm_confirm",
                result="already_used",
                request_id=request_id[:12],
            )
            return

        try:
            vm = await proxmox.get_vm(vmid)
        except ProxmoxError:
            await edit_callback_message(
                callback, errors.PROXMOX_UNAVAILABLE, vm_navigation_keyboard(vmid)
            )
            log_action(
                user_id=user.id,
                username=user.username,
                action=f"vm_{action.value}",
                vmid=vmid,
                result="command_failed",
                request_id=request_id[:12],
            )
            return

        if vm is None:
            await edit_callback_message(
                callback, errors.vm_not_found(vmid), vm_list_navigation_keyboard()
            )
            log_action(
                user_id=user.id,
                username=user.username,
                action=f"vm_{action.value}",
                vmid=vmid,
                result="not_allowed",
                request_id=request_id[:12],
            )
            return

        expected_before = "stopped" if action is VmAction.START else "running"
        if (action is VmAction.START and not vm.is_stopped) or (
            action is not VmAction.START and not vm.is_running
        ):
            await edit_callback_message(
                callback,
                errors.vm_state_changed(vmid, expected_before, vm.status),
                vm_navigation_keyboard(vmid),
            )
            log_action(
                user_id=user.id,
                username=user.username,
                action=f"vm_{action.value}",
                vmid=vmid,
                result="not_allowed",
                request_id=request_id[:12],
            )
            return

        await edit_callback_message(
            callback,
            render_vm_action_progress(vmid, _progress_label(action)),
            vm_navigation_keyboard(vmid),
        )

        started = time.perf_counter()
        try:
            _result, category = await vm_control.run(action.value, vmid)
        except VmControlError as exc:
            duration = time.perf_counter() - started
            log_action(
                user_id=user.id,
                username=user.username,
                action=f"vm_{action.value}",
                vmid=vmid,
                result=exc.category.value,
                request_id=request_id[:12],
                duration_seconds=duration,
            )
            await edit_callback_message(
                callback,
                render_vm_action_result(
                    vmid=vmid,
                    action_label=action.label,
                    success=False,
                    details=None,
                    reason=_user_reason(exc.category),
                ),
                vm_navigation_keyboard(vmid),
            )
            return
        except Exception:
            duration = time.perf_counter() - started
            logger.exception("Unexpected VM control failure for VM %s", vmid)
            log_action(
                user_id=user.id,
                username=user.username,
                action=f"vm_{action.value}",
                vmid=vmid,
                result="unexpected_error",
                request_id=request_id[:12],
                duration_seconds=duration,
            )
            await edit_callback_message(
                callback,
                render_vm_action_result(
                    vmid=vmid,
                    action_label=action.label,
                    success=False,
                    details=None,
                    reason=_GENERIC_FAILURE,
                ),
                vm_navigation_keyboard(vmid),
            )
            return

        duration = time.perf_counter() - started
        await _report(
            callback,
            proxmox,
            services,
            action=action,
            vmid=vmid,
            category=category,
            duration=duration,
            request_id=request_id,
        )


def _progress_label(action: VmAction) -> str:
    return {
        VmAction.START: "Starting",
        VmAction.SHUTDOWN: "Shutting down",
        VmAction.REBOOT: "Rebooting",
    }[action]


def _user_reason(category: VmControlResultCategory) -> str:
    return {
        VmControlResultCategory.SUCCESS: "",
        VmControlResultCategory.INVALID_REQUEST: _GENERIC_VALIDATION,
        VmControlResultCategory.VALIDATION_FAILED: _GENERIC_VALIDATION,
        VmControlResultCategory.NOT_ALLOWED: _GENERIC_NOT_ALLOWED,
        VmControlResultCategory.TIMEOUT: _GENERIC_TIMEOUT,
        VmControlResultCategory.COMMAND_FAILED: _GENERIC_FAILURE,
        VmControlResultCategory.CONFIGURATION_ERROR: _GENERIC_CONFIG,
        VmControlResultCategory.UNEXPECTED_ERROR: _GENERIC_FAILURE,
    }[category]


async def _report(
    callback: CallbackQuery,
    proxmox: ProxmoxService,
    services: ServiceContainer,
    *,
    action: VmAction,
    vmid: int,
    category: VmControlResultCategory,
    duration: float,
    request_id: str,
) -> None:
    user = callback.from_user
    success = category is VmControlResultCategory.SUCCESS
    expected_after = "stopped" if action is VmAction.SHUTDOWN else "running"

    transitional_note: str | None = None
    reason: str | None = None
    details: VmDetails | None = None

    if success:
        vm = await proxmox.wait_for_status(
            vmid, expected_after, attempts=_POLL_ATTEMPTS[action], delay_seconds=2.0
        )
        if vm is not None and vm.status.strip().lower() != expected_after:
            transitional_note = _transition_note(action)
        if vm is not None:
            details = await _load_details(proxmox, vm)
    else:
        reason = _user_reason(category)
        try:
            vm = await proxmox.get_vm(vmid)
        except ProxmoxError:
            vm = None
        if vm is not None:
            details = await _load_details(proxmox, vm)

    log_action(
        user_id=user.id if user else None,
        username=user.username if user else None,
        action=f"vm_{action.value}",
        vmid=vmid,
        result=category.value,
        request_id=request_id[:12],
        duration_seconds=duration,
    )

    text = render_vm_action_result(
        vmid=vmid,
        action_label=action.label,
        success=success,
        details=details,
        reason=reason,
        transitional_note=transitional_note,
    )
    keyboard = (
        vm_details_keyboard(details.vm) if details is not None else vm_navigation_keyboard(vmid)
    )
    await edit_callback_message(callback, text, keyboard)


def _transition_note(action: VmAction) -> str:
    return {
        VmAction.START: "The VM is still starting up.",
        VmAction.SHUTDOWN: (
            "The shutdown request was accepted and the guest is still shutting down."
        ),
        VmAction.REBOOT: "The reboot request was accepted and the VM is still restarting.",
    }[action]


def build_router() -> Router:
    """Build a fresh router for the Virtual Machines section."""
    router = Router(name="virtual_machines")
    router.callback_query.register(
        open_section, NavigationCallback.filter(F.section == Section.VIRTUAL_MACHINES)
    )
    router.callback_query.register(show_list, VmListCallback.filter())
    router.callback_query.register(show_details, VmDetailsCallback.filter())
    router.callback_query.register(request_action, VmRequestCallback.filter())
    router.callback_query.register(confirm_action, VmConfirmCallback.filter())
    return router
