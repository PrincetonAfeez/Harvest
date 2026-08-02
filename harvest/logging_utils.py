"""Logging helpers that bind request correlation into log records."""
from __future__ import annotations

import contextvars
import logging

_request_id: contextvars.ContextVar[str] = contextvars.ContextVar("harvest_request_id", default="")


def set_request_id(value: str) -> None:
    _request_id.set(value or "")


def get_request_id() -> str:
    return _request_id.get()


class RequestIDFilter(logging.Filter):
    """Inject ``request_id`` onto every LogRecord for the JSON formatter."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_request_id() or "-"
        return True
