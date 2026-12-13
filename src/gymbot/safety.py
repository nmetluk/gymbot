"""Техническая диагностика принимает только разрешённые коды, без данных запроса."""

import functools
import json
import logging
from datetime import UTC, datetime
from enum import StrEnum
from uuid import uuid4


class Code(StrEnum):
    STARTUP = "startup"
    INPUT = "input"
    DELIVERY = "delivery"
    POLL = "poll"
    MIGRATION = "migration"
    DEPENDENCY = "dependency"


class Outcome(StrEnum):
    OK = "ok"
    REJECTED = "rejected"
    RETRY = "retry"
    UNCERTAIN = "uncertain"
    ERROR = "error"


class SafeError(Exception):
    """Публичная граница ошибки: ни SQL, ни URL, ни содержимого Update."""


def emit(code: Code, outcome: Outcome) -> None:
    if not isinstance(code, Code) or not isinstance(outcome, Outcome):
        raise SafeError("Недопустимый код диагностики.")
    print(
        json.dumps(
            {
                "schema_version": 1,
                "service_version": "0.6.0",
                "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
                "severity": "ERROR" if outcome == Outcome.ERROR else "INFO",
                "code": code.value,
                "correlation_id": str(uuid4()),
                "outcome": outcome.value,
            }
        ),
        flush=True,
    )


class _LibraryHandler(logging.Handler):
    def emit(self, record):
        # В том числе SQLAlchemy/HTTP exc_info: не форматируем исходный record.
        emit(Code.DEPENDENCY, Outcome.ERROR)


def configure_logging() -> None:
    logging.getLogger().handlers[:] = [_LibraryHandler()]
    logging.getLogger().setLevel(logging.WARNING)
    for name in ("sqlalchemy", "aiogram", "aiohttp", "psycopg", "alembic"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True


def protected(code: Code):
    def decorate(function):
        @functools.wraps(function)
        async def wrapped(*args, **kwargs):
            try:
                return await function(*args, **kwargs)
            except SafeError:
                raise
            except Exception:
                emit(code, Outcome.ERROR)
                raise SafeError(
                    "Операция не выполнена. Проверьте конфигурацию и БД."
                ) from None

        return wrapped

    return decorate
