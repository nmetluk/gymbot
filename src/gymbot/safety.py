"""Техническая диагностика принимает только разрешённые коды, без данных запроса."""

import functools
import json
import logging
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import UTC, datetime
from enum import StrEnum
from time import perf_counter
from uuid import UUID, uuid4

from gymbot.version import DATABASE_REVISION, SERVICE_VERSION


class Code(StrEnum):
    STARTUP = "startup"
    INPUT = "input"
    DELIVERY = "delivery"
    POLL = "poll"
    MIGRATION = "migration"
    DEPENDENCY = "dependency"
    ERASURE = "erasure"
    RESTORE = "restore"
    BACKUP = "backup"


class Outcome(StrEnum):
    OK = "ok"
    REJECTED = "rejected"
    RETRY = "retry"
    UNCERTAIN = "uncertain"
    ERROR = "error"
    DUPLICATE = "duplicate"
    STALE = "stale"
    VALIDATION = "validation"
    DELETED = "deleted"


class SafeError(Exception):
    """Публичная граница ошибки: ни SQL, ни URL, ни содержимого Update."""


_correlation = ContextVar("correlation_id", default=None)


def correlation_id():
    return _correlation.get() or uuid4()


@contextmanager
def correlated(identifier=None):
    token = _correlation.set(UUID(str(identifier)) if identifier else uuid4())
    try:
        yield _correlation.get()
    finally:
        _correlation.reset(token)


def emit(code: Code, outcome: Outcome, *, phase="notice", duration_ms=0.0) -> None:
    if (
        not isinstance(code, Code)
        or not isinstance(outcome, Outcome)
        or phase not in {"notice", "receive", "commit", "attempt", "finish", "error"}
        or not isinstance(duration_ms, (int, float))
        or not 0 <= duration_ms < 1e12
    ):
        raise SafeError("Недопустимый код диагностики.")
    print(
        json.dumps(
            {
                "schema_version": 1,
                "service_version": SERVICE_VERSION,
                "database_revision": DATABASE_REVISION,
                "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
                "severity": "ERROR" if outcome == Outcome.ERROR else "INFO",
                "code": code.value,
                "correlation_id": str(correlation_id()),
                "phase": phase,
                "duration": round(duration_ms, 3),
                "duration_unit": "ms",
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
            with (
                correlated(kwargs.get("correlation"))
                if code == Code.INPUT or _correlation.get() is None
                else nullcontext()
            ):
                started = kwargs.get("ingress_monotonic") or perf_counter()
                traced = code in {Code.INPUT, Code.BACKUP, Code.RESTORE}
                if traced:
                    emit(
                        code,
                        Outcome.OK,
                        phase="receive",
                        duration_ms=(perf_counter() - started) * 1000,
                    )
                try:
                    result = await function(*args, **kwargs)
                    if code == Code.INPUT:
                        outcome = {
                            "duplicate": Outcome.DUPLICATE,
                            "validation": Outcome.VALIDATION,
                            "stale": Outcome.STALE,
                            "account.deleted": Outcome.DELETED,
                        }.get(result, Outcome.OK)
                        if result in {
                            "unsupported_type",
                            "identity_mismatch",
                            "private_only",
                        }:
                            outcome = Outcome.REJECTED
                        emit(
                            code,
                            outcome,
                            phase="commit",
                            duration_ms=(perf_counter() - started) * 1000,
                        )
                    elif traced:
                        emit(
                            code,
                            Outcome.OK,
                            phase="finish",
                            duration_ms=(perf_counter() - started) * 1000,
                        )
                    return result
                except SafeError:
                    emit(
                        code,
                        Outcome.ERROR,
                        phase="error",
                        duration_ms=(perf_counter() - started) * 1000,
                    )
                    raise
                except Exception:
                    emit(
                        code,
                        Outcome.ERROR,
                        phase="error",
                        duration_ms=(perf_counter() - started) * 1000,
                    )
                    raise SafeError(
                        "Операция не выполнена. Проверьте конфигурацию и БД."
                    ) from None

        return wrapped

    return decorate
