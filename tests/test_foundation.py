import base64
import json
import logging
from types import SimpleNamespace

import pytest
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.methods import SendMessage

from gymbot.config import Settings
from gymbot.safety import Code, Outcome, SafeError, configure_logging, emit
from gymbot.telegram.transport import (
    MemoryTransport,
    Outgoing,
    PermanentRefusal,
    TelegramTransport,
    TemporaryRefusal,
    UnknownDelivery,
)


@pytest.fixture
def config_env(monkeypatch, tmp_path):
    for key in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "GYMBOT_TELEGRAM_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(
        "GYMBOT_DATABASE_URL",
        "postgresql+psycopg://u:synthetic_password@localhost/test",
    )
    monkeypatch.setenv("GYMBOT_BOT_ID", "999")
    monkeypatch.setenv(
        "GYMBOT_ERASURE_KEY", base64.urlsafe_b64encode(b"E" * 32).decode()
    )
    monkeypatch.setenv("GYMBOT_ERASURE_LEDGER", str(tmp_path / "ledger.jsonl"))
    return monkeypatch


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql+psycopg://u@localhost/db",
        "postgresql+psycopg://u@/db?host=/tmp",
        "postgresql+psycopg://u@/db?host=remote.example&sslmode=require",
        "postgresql+psycopg://u@remote.example/db?sslmode=verify-full",
        "postgresql+psycopg://u@/db?host=localhost,127.0.0.1",
    ],
)
def test_configuration_accepts_effective_endpoint(config_env, dsn):
    config_env.setenv("GYMBOT_DATABASE_URL", dsn)
    assert Settings.from_env().bot_id == 999


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql+psycopg://u@/db?host=remote.example",
        "postgresql+psycopg://u@localhost/db?host=remote.example&sslmode=disable",
        "postgresql+psycopg://u@/db?host=/tmp&hostaddr=198.51.100.1",
        "postgresql+psycopg://u@/db?host=/tmp,remote.example",
        "postgresql+psycopg://u@/db?service=hidden",
        "postgresql://u@localhost/db",
        "invalid_synthetic_dsn",
    ],
)
def test_configuration_rejects_unsafe_or_invalid_endpoint(config_env, dsn):
    config_env.setenv("GYMBOT_DATABASE_URL", dsn)
    with pytest.raises(SafeError) as caught:
        Settings.from_env()
    assert dsn not in str(caught.value)


def test_configuration_checks_libpq_environment(config_env):
    config_env.setenv("GYMBOT_DATABASE_URL", "postgresql+psycopg://u@/db")
    config_env.setenv("PGHOST", "remote.example")
    with pytest.raises(SafeError):
        Settings.from_env()


def test_live_configuration_requires_matching_token_and_safe_repr(config_env):
    with pytest.raises(SafeError):
        Settings.from_env(live=True)
    synthetic_token = "999:" + "x" * 35
    config_env.setenv("GYMBOT_TELEGRAM_TOKEN", synthetic_token)
    settings = Settings.from_env(live=True)
    assert synthetic_token not in repr(settings)
    assert "synthetic_password" not in repr(settings)
    config_env.setenv("GYMBOT_BOT_ID", "998")
    with pytest.raises(SafeError):
        Settings.from_env(live=True)


def test_technical_events_are_allowlisted(capsys):
    emit(Code.INPUT, Outcome.OK)
    record = json.loads(capsys.readouterr().out)
    assert set(record) == {
        "schema_version",
        "service_version",
        "database_revision",
        "timestamp",
        "severity",
        "code",
        "correlation_id",
        "outcome",
        "phase",
        "duration",
        "duration_unit",
    }
    with pytest.raises(SafeError):
        emit("secret user text", Outcome.OK)
    assert capsys.readouterr().out == ""


def test_library_logging_drops_message_and_traceback(capsys):
    root = logging.getLogger()
    previous_handlers, level = root.handlers[:], root.level
    try:
        configure_logging()
        try:
            raise RuntimeError("synthetic_token synthetic_user_id user_message")
        except RuntimeError:
            logging.getLogger("aiogram").exception("synthetic_token private contents")
        output = capsys.readouterr().out
        assert "synthetic_token" not in output
        assert "private contents" not in output
        assert "synthetic_user_id" not in output
        assert json.loads(output)["code"] == "dependency"
    finally:
        root.handlers[:], root.level = previous_handlers, level


@pytest.mark.asyncio
async def test_memory_transport_does_not_create_bot(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Network transport must not be constructed")

    monkeypatch.setattr("gymbot.telegram.transport.Bot", forbidden)
    transport = MemoryTransport()
    assert await transport.send(Outgoing(101, "Меню")) == 1
    assert transport.sent[0].text == "Меню"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure,expected",
    [
        (
            TelegramRetryAfter(
                method=SendMessage(chat_id=101, text="test"),
                message="synthetic_secret",
                retry_after=7,
            ),
            TemporaryRefusal,
        ),
        (
            TelegramBadRequest(
                method=SendMessage(chat_id=101, text="test"), message="synthetic_secret"
            ),
            PermanentRefusal,
        ),
        (
            TelegramNetworkError(
                method=SendMessage(chat_id=101, text="test"), message="synthetic_secret"
            ),
            UnknownDelivery,
        ),
    ],
)
async def test_real_transport_maps_errors_without_leak(failure, expected):
    async def send_message(**kwargs):
        raise failure

    transport = TelegramTransport(SimpleNamespace(send_message=send_message))
    with pytest.raises(expected) as caught:
        await transport.send(Outgoing(101, "synthetic_message"))
    assert "synthetic_secret" not in str(caught.value)
    assert "synthetic_message" not in repr(caught.value)
    assert caught.value.__suppress_context__


@pytest.mark.asyncio
async def test_real_transport_sends_menu_and_limits_polling():
    calls = []

    async def send_message(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(message_id=42)

    async def get_updates(**kwargs):
        calls.append(kwargs)
        return []

    transport = TelegramTransport(
        SimpleNamespace(send_message=send_message, get_updates=get_updates)
    )
    assert await transport.send(Outgoing(101, "Главное меню", True)) == 42
    assert calls[0]["reply_markup"].keyboard[0][0].text == "🏋️ Начать тренировку"
    assert calls[0]["request_timeout"] == 10
    await transport.get_updates(123)
    assert calls[1] == {
        "offset": 123,
        "timeout": 25,
        "limit": 100,
        "allowed_updates": ["message", "callback_query"],
    }


@pytest.mark.asyncio
async def test_poll_transport_exception_is_sanitized():
    async def get_updates(**kwargs):
        raise RuntimeError("https://api.telegram.org/botsynthetic_secret/user_id=1234")

    transport = TelegramTransport(SimpleNamespace(get_updates=get_updates))
    with pytest.raises(SafeError) as caught:
        await transport.get_updates(123)
    assert "synthetic_secret" not in str(caught.value)
    assert "1234" not in repr(caught.value)
    assert caught.value.__suppress_context__


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_type",
    [
        "TelegramUnauthorizedError",
        "TelegramNotFound",
        "TelegramEntityTooLarge",
        "TelegramMigrateToChat",
        "TelegramConflictError",
        "TelegramAPIError",
    ],
)
async def test_confirmed_telegram_refusals_are_not_unknown(error_type):
    from aiogram import exceptions

    kwargs = {
        "method": SendMessage(chat_id=101, text="test"),
        "message": "synthetic_private_error",
    }
    if error_type == "TelegramMigrateToChat":
        kwargs["migrate_to_chat_id"] = -404
    failure = getattr(exceptions, error_type)(**kwargs)

    async def send_message(**kwargs):
        raise failure

    transport = TelegramTransport(SimpleNamespace(send_message=send_message))
    with pytest.raises(PermanentRefusal) as caught:
        await transport.send(Outgoing(101, "Меню"))
    assert "synthetic_private_error" not in str(caught.value)
    assert "-404" not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", ["TelegramNetworkError", "TelegramServerError"])
async def test_ambiguous_network_and_server_errors_stay_unknown(error_type):
    from aiogram import exceptions

    async def send_message(**kwargs):
        raise getattr(exceptions, error_type)(
            method=SendMessage(chat_id=101, text="test"),
            message="synthetic_private_error",
        )

    transport = TelegramTransport(SimpleNamespace(send_message=send_message))
    with pytest.raises(UnknownDelivery):
        await transport.send(Outgoing(101, "Меню"))


@pytest.mark.asyncio
@pytest.mark.parametrize("keyboard_only", [False, True])
async def test_known_not_modified_edit_is_success(keyboard_only):
    from types import SimpleNamespace

    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import EditMessageText

    from gymbot.telegram.transport import Outgoing, TelegramTransport

    async def unchanged(**kwargs):
        raise TelegramBadRequest(
            method=EditMessageText(chat_id=101, message_id=5, text="Текст"),
            message="Bad Request: message is not modified",
        )

    bot = SimpleNamespace(
        edit_message_text=unchanged, edit_message_reply_markup=unchanged
    )
    result = await TelegramTransport(bot).send(
        Outgoing(101, "Текст", message_id=5, keyboard_only=keyboard_only)
    )
    assert result == 5


def test_configuration_accepts_documented_unpadded_keys(config_env):
    import secrets

    generated = secrets.token_urlsafe(32)
    config_env.setenv("GYMBOT_ERASURE_KEY", generated)
    config_env.setenv("GYMBOT_BACKUP_KEY", generated)
    settings = Settings.from_env()
    assert len(settings.erasure_key) == len(settings.backup_key) == 32
    assert generated not in repr(settings)
