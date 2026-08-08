"""Callback data for the Expiration Registry.

Confirmations carry only opaque action IDs. Search text and notes never appear
in callback payloads.
"""

from __future__ import annotations

from enum import StrEnum

from aiogram.filters.callback_data import CallbackData

from models.expiration import ItemType


class ExpMenu(StrEnum):
    SOON = "soon"
    BY_TYPE = "types"
    ADD = "add"
    SEARCH = "search"
    SETTINGS = "settings"


class ExpItemAction(StrEnum):
    DETAILS = "d"
    EDIT_NAME = "en"
    EDIT_DATE = "ed"
    EDIT_RENEWAL = "er"
    EDIT_REMINDERS = "em"
    EDIT_NOTES = "eo"
    RENEW = "rn"
    REMINDERS = "rm"
    PAUSE = "pa"
    RESUME = "rs"
    ARCHIVE = "ar"
    SNOOZE = "sz"


class ExpRenewMode(StrEnum):
    SAVED = "saved"
    PLUS_7 = "p7"
    PLUS_30 = "p30"
    PLUS_1M = "p1m"
    PLUS_3M = "p3m"
    PLUS_1Y = "p1y"
    CUSTOM = "custom"


class ExpReminderChoice(StrEnum):
    GLOBAL = "global"
    CUSTOM = "custom"
    NONE = "none"


class ExpMenuCallback(CallbackData, prefix="exm"):
    menu: ExpMenu


class ExpTypeCallback(CallbackData, prefix="ext"):
    item_type: ItemType
    page: int = 0


class ExpSoonCallback(CallbackData, prefix="exs"):
    """Expiring-soon list. ``type_code`` is ``all`` or an ItemType value."""

    type_code: str = "all"
    page: int = 0


class ExpItemCallback(CallbackData, prefix="exi"):
    item_id: int
    action: ExpItemAction = ExpItemAction.DETAILS


class ExpRenewCallback(CallbackData, prefix="exr"):
    item_id: int
    mode: ExpRenewMode


class ExpConfirmCallback(CallbackData, prefix="exc"):
    """Opaque confirmation — payload lives server-side."""

    action_id: str


class ExpCancelCallback(CallbackData, prefix="exx"):
    target: str  # menu|item|types|soon|settings
    item_id: int = 0


class ExpPageCallback(CallbackData, prefix="exp"):
    """Pagination for opaque sessions (search / overrides)."""

    session_id: str
    page: int = 0


class ExpSettingsCallback(CallbackData, prefix="exg"):
    section: str  # global|overrides|time|window
    page: int = 0


class ExpAddTypeCallback(CallbackData, prefix="exa"):
    item_type: ItemType


class ExpRenewalPickCallback(CallbackData, prefix="exn"):
    """Renewal period pick during add/edit FSM (value encoded compactly)."""

    code: str


class ExpReminderPickCallback(CallbackData, prefix="exo"):
    choice: ExpReminderChoice


class ExpSkipCallback(CallbackData, prefix="esk"):
    what: str  # notes
