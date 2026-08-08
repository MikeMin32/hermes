"""FSM states for Expiration Registry add/edit/search flows."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class ExpirationStates(StatesGroup):
    add_name = State()
    add_date = State()
    add_renewal_custom = State()
    add_notes = State()
    search_query = State()
    edit_name = State()
    edit_date = State()
    edit_notes = State()
    renew_custom_date = State()
    edit_notification_time = State()
    edit_soon_window = State()
    edit_global_offsets = State()
