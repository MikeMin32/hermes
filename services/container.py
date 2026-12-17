"""Service container wiring the infrastructure services together.

Created once at startup and injected into handlers through the aiogram workflow
data, so handlers never construct services themselves.
"""

from __future__ import annotations

from dataclasses import dataclass

from config.settings import Settings
from database.connection import Database
from models.expiration import ItemType
from repositories.expiration_repository import ExpirationRepository
from repositories.reminder_repository import ReminderRepository
from services.expiration_pending import ExpirationPendingStore, NavigationSessionStore
from services.expiration_service import ExpirationService
from services.locks import VmLockRegistry
from services.pending_actions import PendingActionStore
from services.proxmox import ProxmoxService
from services.rate_limit import RateLimiter
from services.reminder_scheduler import ReminderScheduler
from services.reminder_service import ReminderService
from services.server_status import ServerStatusService
from services.vm_control import VmControlService
from services.vm_control_proxy_client import VmControlProxyClient
from services.vm_control_proxy_sync import VmControlProxySync
from services.vm_control_subscription_sync import VmControlSubscriptionSync


@dataclass(slots=True)
class ServiceContainer:
    settings: Settings
    proxmox: ProxmoxService | None
    vm_control: VmControlService | None
    server_status: ServerStatusService
    pending_actions: PendingActionStore
    rate_limiter: RateLimiter
    vm_read_rate_limiter: RateLimiter
    status_read_rate_limiter: RateLimiter
    vm_locks: VmLockRegistry
    database: Database
    expiration_repo: ExpirationRepository
    reminder_repo: ReminderRepository
    expiration: ExpirationService
    reminders: ReminderService
    expiration_pending: ExpirationPendingStore
    nav_sessions: NavigationSessionStore
    proxy_sync: VmControlProxySync
    subscription_sync: VmControlSubscriptionSync
    scheduler: ReminderScheduler | None = None


def build_services(settings: Settings) -> ServiceContainer:
    """Instantiate every service with its dependencies resolved."""
    database = Database(settings.database_path)
    expiration_repo = ExpirationRepository(database)
    reminder_repo = ReminderRepository(database)
    secret = settings.vm_control_token
    token = secret.get_secret_value() if secret is not None else ""
    client = (
        VmControlProxyClient(settings.vm_control_url, token)
        if settings.vm_control_url and token
        else None
    )
    proxy_sync = VmControlProxySync(expiration_repo, client)
    subscription_sync = VmControlSubscriptionSync(expiration_repo, client)

    async def _subscription_link(external_id: str) -> bool:
        return await expiration_repo.link_kind(external_id) == "subscription"

    async def publish_linked_renewal(external_id: str, new_expiration):
        item = await expiration_repo.get_by_external("vm-control", external_id)
        if await _subscription_link(external_id) or (
            item is not None and item.item_type is not ItemType.PROXY
        ):
            await subscription_sync.publish_date(external_id, new_expiration)
            return
        await proxy_sync.publish_renewal(external_id, new_expiration)

    async def publish_linked_name(external_id: str, name: str) -> None:
        item = await expiration_repo.get_by_external("vm-control", external_id)
        if await _subscription_link(external_id) or (
            item is not None and item.item_type is not ItemType.PROXY
        ):
            await subscription_sync.publish_name(external_id, name)
            return
        await proxy_sync.publish_name(external_id, name)

    expiration = ExpirationService(
        settings,
        expiration_repo,
        reminder_repo,
        renewal_publisher=publish_linked_renewal,
        name_publisher=publish_linked_name,
        status_publisher=subscription_sync.publish_status,
        reminder_publisher=subscription_sync.publish_reminder,
    )
    expiration.bind_imported_linker(subscription_sync.ensure_imported_link)
    reminders = ReminderService(settings, expiration, expiration_repo, reminder_repo)

    if settings.vm_feature_enabled:
        proxmox: ProxmoxService | None = ProxmoxService(settings)
        vm_control: VmControlService | None = VmControlService(settings)
    else:
        proxmox = None
        vm_control = None

    return ServiceContainer(
        settings=settings,
        proxmox=proxmox,
        vm_control=vm_control,
        server_status=ServerStatusService(settings),
        pending_actions=PendingActionStore(ttl_seconds=settings.pending_action_ttl_seconds),
        rate_limiter=RateLimiter(
            max_calls=settings.rate_limit_max_calls,
            window_seconds=settings.rate_limit_window_seconds,
        ),
        vm_read_rate_limiter=RateLimiter(
            max_calls=settings.vm_read_rate_limit_max_calls,
            window_seconds=settings.vm_read_rate_limit_window_seconds,
        ),
        status_read_rate_limiter=RateLimiter(
            max_calls=settings.status_read_rate_limit_max_calls,
            window_seconds=settings.status_read_rate_limit_window_seconds,
        ),
        vm_locks=VmLockRegistry("vm"),
        database=database,
        expiration_repo=expiration_repo,
        reminder_repo=reminder_repo,
        expiration=expiration,
        reminders=reminders,
        expiration_pending=ExpirationPendingStore(ttl_seconds=settings.pending_action_ttl_seconds),
        nav_sessions=NavigationSessionStore(),
        proxy_sync=proxy_sync,
        subscription_sync=subscription_sync,
        scheduler=None,
    )
