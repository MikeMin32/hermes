"""Dispatcher middlewares."""

from bot.middlewares.audit import AuditMiddleware, ServiceMiddleware

__all__ = ["AuditMiddleware", "ServiceMiddleware"]
