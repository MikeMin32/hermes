"""Telegram handlers, grouped per section."""

from aiogram import Router

from bot.handlers import errors, expirations, server_status, start, virtual_machines


def build_router() -> Router:
    """Aggregate every section router into a fresh root router.

    Every section exposes a factory rather than a module-level router, so the
    whole tree can be built more than once per process (each call returns
    independent objects). ``start`` is included last because it owns the
    catch-all message handler, and the error handler is registered on the root so
    that errors raised in any child propagate up to it.
    """
    root = Router(name="hermes")
    root.include_router(server_status.build_router())
    root.include_router(virtual_machines.build_router())
    root.include_router(expirations.build_router())
    root.include_router(start.build_router())
    root.errors.register(errors.handle_error)
    return root


__all__ = ["build_router"]
