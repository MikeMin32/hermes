"""Authorization tests: parsing the allowlist and enforcing it."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from aiogram.types import CallbackQuery, Chat, Message, User

from bot.filters.authorization import (
    ACCESS_DENIED_TEXT,
    AuthorizationFilter,
    AuthorizationMiddleware,
    is_authorized,
)
from config.settings import ConfigurationError, parse_allowed_user_ids
from tests.conftest import make_settings


def make_user(user_id: int, username: str | None = None) -> User:
    return User(id=user_id, is_bot=False, first_name="Test", username=username)


def make_message(user: User | None) -> Message:
    """Build a real aiogram Message without a bound Bot session."""
    return Message(
        message_id=1,
        date=datetime.now(tz=timezone.utc),
        chat=Chat(id=1, type="private"),
        from_user=user,
    )


def make_callback(user: User) -> CallbackQuery:
    return CallbackQuery(
        id="cb-1",
        from_user=user,
        chat_instance="chat-instance",
        data="nav:main",
        message=make_message(user),
    )


@pytest.fixture
def replies(monkeypatch) -> dict[str, list]:
    """Capture what the deny path sends, without touching the Telegram API."""
    captured: dict[str, list] = {"messages": [], "callbacks": []}

    async def fake_message_answer(self: Message, text: str, *args: Any, **kwargs: Any) -> None:
        captured["messages"].append(text)

    async def fake_callback_answer(
        self: CallbackQuery, text: str | None = None, show_alert: bool = False, **kwargs: Any
    ) -> None:
        captured["callbacks"].append((text, show_alert))

    monkeypatch.setattr(Message, "answer", fake_message_answer)
    monkeypatch.setattr(CallbackQuery, "answer", fake_callback_answer)
    return captured


# ------------------------------------------------------- ALLOWED_USER_IDS parsing


def test_parses_comma_separated_ids() -> None:
    assert parse_allowed_user_ids("123456789,987654321") == frozenset({123456789, 987654321})


def test_parsing_returns_a_set_of_integers() -> None:
    parsed = parse_allowed_user_ids("111,222")
    assert all(isinstance(value, int) for value in parsed)
    assert parsed == {111, 222}


def test_parsing_tolerates_whitespace_and_trailing_separators() -> None:
    assert parse_allowed_user_ids(" 111 , 222 ,\n333 ,") == frozenset({111, 222, 333})


def test_parsing_deduplicates() -> None:
    assert parse_allowed_user_ids("111,111,222") == frozenset({111, 222})


def test_parsing_handles_a_single_id() -> None:
    assert parse_allowed_user_ids("42") == frozenset({42})


@pytest.mark.parametrize("raw", ["", None, "   ", ",,"])
def test_parsing_empty_values_yields_empty_set(raw) -> None:
    assert parse_allowed_user_ids(raw) == frozenset()


@pytest.mark.parametrize("raw", ["abc", "123,abc", "12.5", "1e5"])
def test_parsing_rejects_non_numeric_entries(raw) -> None:
    with pytest.raises(ConfigurationError):
        parse_allowed_user_ids(raw)


@pytest.mark.parametrize("raw", ["0", "-1", "111,-222"])
def test_parsing_rejects_non_positive_entries(raw) -> None:
    with pytest.raises(ConfigurationError):
        parse_allowed_user_ids(raw)


# -------------------------------------------------------------------- allowlist


def test_multiple_allowed_users_have_equal_access() -> None:
    settings = make_settings(allowed_user_ids=frozenset({111, 222}))
    assert settings.is_authorized(111)
    assert settings.is_authorized(222)
    # There are no roles, so the same check governs every operation.
    assert settings.is_authorized(111) == settings.is_authorized(222)


def test_unknown_user_is_rejected() -> None:
    settings = make_settings(allowed_user_ids=frozenset({111}))
    assert not settings.is_authorized(999)
    assert not settings.is_authorized(None)


def test_is_authorized_helper_handles_missing_user() -> None:
    settings = make_settings()
    assert is_authorized(settings, make_user(111))
    assert not is_authorized(settings, None)


# ----------------------------------------------------------------------- filter


async def test_filter_allows_listed_user() -> None:
    filter_ = AuthorizationFilter(make_settings(allowed_user_ids=frozenset({111})))
    assert await filter_(make_message(make_user(111)))


async def test_filter_blocks_unlisted_user() -> None:
    filter_ = AuthorizationFilter(make_settings(allowed_user_ids=frozenset({111})))
    assert not await filter_(make_message(make_user(999)))


async def test_filter_blocks_missing_user() -> None:
    """A service message with no sender must not be treated as authorized."""
    filter_ = AuthorizationFilter(make_settings())
    assert not await filter_(make_message(None))


async def test_filter_applies_to_callbacks_too() -> None:
    filter_ = AuthorizationFilter(make_settings(allowed_user_ids=frozenset({111})))
    assert await filter_(make_callback(make_user(111)))
    assert not await filter_(make_callback(make_user(999)))


# ------------------------------------------------------------------- middleware


async def test_middleware_calls_handler_for_allowed_user(replies) -> None:
    middleware = AuthorizationMiddleware(make_settings(allowed_user_ids=frozenset({111})))
    called: list[bool] = []

    async def handler(event: Any, data: dict[str, Any]) -> str:
        called.append(True)
        return "handled"

    message = make_message(make_user(111))
    data: dict[str, Any] = {}
    result = await middleware(handler, message, data)

    assert result == "handled"
    assert called == [True]
    assert data["user"] is message.from_user
    assert replies["messages"] == []


async def test_middleware_blocks_and_notifies_unauthorized_message(replies) -> None:
    middleware = AuthorizationMiddleware(make_settings(allowed_user_ids=frozenset({111})))
    called: list[bool] = []

    async def handler(event: Any, data: dict[str, Any]) -> str:
        called.append(True)
        return "handled"

    result = await middleware(handler, make_message(make_user(999, "intruder")), {})

    assert result is None
    assert called == []
    assert replies["messages"] == [ACCESS_DENIED_TEXT]


async def test_middleware_denial_reveals_no_infrastructure_details(replies) -> None:
    middleware = AuthorizationMiddleware(make_settings(allowed_user_ids=frozenset({111})))

    async def handler(event: Any, data: dict[str, Any]) -> None:
        raise AssertionError("handler must not run for an unauthorized user")

    await middleware(handler, make_message(make_user(999)), {})

    assert replies["messages"] == [ACCESS_DENIED_TEXT]
    reply = replies["messages"][0].lower()
    for leak in ("vm", "proxmox", "proxy", "gost", "mobile"):
        assert leak not in reply


async def test_middleware_blocks_unauthorized_callback_with_alert(replies) -> None:
    middleware = AuthorizationMiddleware(make_settings(allowed_user_ids=frozenset({111})))

    async def handler(event: Any, data: dict[str, Any]) -> None:
        raise AssertionError("handler must not run for an unauthorized user")

    await middleware(handler, make_callback(make_user(999)), {})

    assert replies["callbacks"] == [(ACCESS_DENIED_TEXT, True)]


async def test_middleware_blocks_an_event_without_a_sender(replies) -> None:
    middleware = AuthorizationMiddleware(make_settings(allowed_user_ids=frozenset({111})))

    async def handler(event: Any, data: dict[str, Any]) -> None:
        raise AssertionError("handler must not run without an identified user")

    await middleware(handler, make_message(None), {})
    assert replies["messages"] == [ACCESS_DENIED_TEXT]


async def test_unauthorized_attempt_is_logged_with_id_and_username(replies, caplog) -> None:
    middleware = AuthorizationMiddleware(make_settings(allowed_user_ids=frozenset({111})))

    async def handler(event: Any, data: dict[str, Any]) -> None:
        return None

    with caplog.at_level("INFO"):
        await middleware(handler, make_message(make_user(999, "intruder")), {})

    combined = " ".join(record.getMessage() for record in caplog.records)
    assert "999" in combined
    assert "intruder" in combined
    assert "unauthorized" in combined.lower()


async def test_unauthorized_attempt_is_recorded_in_the_audit_trail(replies, audit_log) -> None:
    middleware = AuthorizationMiddleware(make_settings(allowed_user_ids=frozenset({111})))

    async def handler(event: Any, data: dict[str, Any]) -> None:
        return None

    await middleware(handler, make_message(make_user(999, "intruder")), {})

    line = audit_log.lines[-1]
    assert "user_id=999" in line
    assert "username=intruder" in line
    assert "action=unauthorized_access" in line
    assert "result=denied" in line
