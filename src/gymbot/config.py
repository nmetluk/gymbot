"""Конфигурация без раскрытия секретов при ошибке или repr."""

import base64
import os
from dataclasses import dataclass, field
from ipaddress import ip_address

from sqlalchemy.engine import make_url

from gymbot.safety import SafeError


@dataclass(frozen=True)
class Settings:
    database_url: str = field(repr=False)
    bot_id: int
    token: str | None = field(default=None, repr=False)

    erasure_key: bytes | None = field(default=None, repr=False)
    erasure_path: str | None = field(default=None, repr=False)
    backup_key: bytes | None = field(default=None, repr=False)

    @classmethod
    def from_env(cls, *, live: bool = False):
        try:
            database_url = os.environ["GYMBOT_DATABASE_URL"]
            url = make_url(database_url)
            bot_id = int(os.environ["GYMBOT_BOT_ID"])
            if (
                url.drivername != "postgresql+psycopg"
                or not url.database
                or not 0 < bot_id <= 2**63 - 1
            ):
                raise ValueError
            if "service" in url.query or os.environ.get("PGSERVICE"):
                raise ValueError  # service-файл скрывает эффективный endpoint
            hosts = url.query.get("host", url.host or os.environ.get("PGHOST", ""))
            addresses = url.query.get("hostaddr", os.environ.get("PGHOSTADDR", ""))
            remote = False
            for values in (hosts, addresses):
                for value in values if isinstance(values, tuple) else (values,):
                    for host in value.split(","):
                        if (
                            not host
                            or host.startswith("/")
                            or host.lower() == "localhost"
                        ):
                            continue
                        try:
                            local = ip_address(host).is_loopback
                        except ValueError:
                            local = False
                        remote |= not local
            if remote and url.query.get("sslmode") not in (
                "require",
                "verify-ca",
                "verify-full",
            ):
                raise ValueError
            token = os.environ.get("GYMBOT_TELEGRAM_TOKEN")
            if live:
                from aiogram.utils.token import validate_token

                validate_token(token)
                if int(token.split(":", 1)[0]) != bot_id:
                    raise ValueError

            def key(name):
                value = os.environ.get(name)
                if value is None:
                    return None
                if len(value) not in {43, 44}:
                    raise ValueError
                value += "=" * (-len(value) % 4)
                decoded = base64.b64decode(value, altchars=b"-_", validate=True)
                if len(decoded) != 32:
                    raise ValueError
                return decoded

            erasure_key = key("GYMBOT_ERASURE_KEY")
            erasure_path = os.environ.get("GYMBOT_ERASURE_LEDGER")
            if bool(erasure_key) != bool(erasure_path) or (live and not erasure_key):
                raise ValueError
            return cls(
                database_url,
                bot_id,
                token if live else None,
                erasure_key,
                erasure_path,
                key("GYMBOT_BACKUP_KEY"),
            )
        except Exception:
            raise SafeError("Проверьте переменные конфигурации Gymbot.") from None
