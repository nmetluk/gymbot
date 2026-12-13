"""Групповые роли сервиса без паролей; LOGIN и секреты задаёт оператор отдельно."""

import re

import sqlalchemy as sa

from gymbot.storage.locks import mutation_guard
from gymbot.storage.schema import metadata


def identifier(value):
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", value):
        raise ValueError("role_identifier")
    return '"' + value + '"'


async def provision(engine, migrator, runtime, backup):
    names = [identifier(value) for value in (migrator, runtime, backup)]
    if len(set(names)) != 3:
        raise ValueError("distinct_roles_required")
    async with engine.begin() as c:
        await mutation_guard(c, exclusive=True)
        schema = identifier(await c.scalar(sa.text("SELECT current_schema()")))
        for name, quoted in zip((migrator, runtime, backup), names, strict=True):
            existing = (
                await c.execute(
                    sa.text(
                        "SELECT rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,"
                        "rolreplication,rolbypassrls "
                        "FROM pg_roles WHERE rolname=:name"
                    ),
                    {"name": name},
                )
            ).first()
            if existing and any(existing):
                raise ValueError("existing_role_not_minimal")
            if existing:
                # INHERIT false тоже допускает SET ROLE: отвергаем любое членство.
                unsafe = await c.scalar(
                    sa.text(
                        "SELECT EXISTS(SELECT 1 FROM pg_auth_members m "
                        "JOIN pg_roles r ON r.oid=m.member WHERE r.rolname=:name) "
                        "OR has_database_privilege(:name,current_database(),'CREATE') "
                        "OR EXISTS(SELECT 1 FROM pg_namespace n "
                        "WHERE n.nspname !~ '^pg_' AND n.nspname!='information_schema' "
                        "AND NOT (:migrator AND n.nspname=current_schema()) "
                        "AND has_schema_privilege(:name,n.oid,'CREATE'))"
                    ),
                    {"name": name, "migrator": name == migrator},
                )
                if unsafe:
                    raise ValueError("existing_role_effective_privileges")
            exists = existing is not None
            if not exists:
                await c.execute(
                    sa.text(
                        f"CREATE ROLE {quoted} NOLOGIN NOSUPERUSER "
                        "NOCREATEDB NOCREATEROLE NOREPLICATION"
                    )
                )
        owner, app, reader = names
        await c.execute(sa.text(f"REVOKE ALL ON SCHEMA {schema} FROM PUBLIC"))
        await c.execute(sa.text(f"ALTER SCHEMA {schema} OWNER TO {owner}"))
        for role in (app, reader):
            await c.execute(sa.text(f"GRANT USAGE ON SCHEMA {schema} TO {role}"))
        for table in metadata.tables.values():
            relation = f"{schema}.{identifier(table.name)}"
            await c.execute(sa.text(f"ALTER TABLE {relation} OWNER TO {owner}"))
            await c.execute(
                sa.text(f"REVOKE ALL ON {relation} FROM {app}, {reader}, PUBLIC")
            )
            app_rights = (
                "SELECT"
                if table.name == "alembic_version"
                else "INSERT"
                if table.name == "erasure_receipt"
                else "SELECT, INSERT, UPDATE, DELETE"
            )
            await c.execute(sa.text(f"GRANT {app_rights} ON {relation} TO {app}"))
            await c.execute(sa.text(f"GRANT SELECT ON {relation} TO {reader}"))
        await c.execute(
            sa.text(f"ALTER TABLE {schema}.alembic_version OWNER TO {owner}")
        )
        await c.execute(
            sa.text(
                f"REVOKE ALL ON {schema}.alembic_version FROM {app}, {reader}, PUBLIC"
            )
        )
        await c.execute(
            sa.text(f"GRANT SELECT ON {schema}.alembic_version TO {app}, {reader}")
        )
        if await c.scalar(
            sa.text("SELECT to_regclass('gymbot_control.restore_state')")
        ):
            await c.execute(
                sa.text(f"GRANT USAGE ON SCHEMA gymbot_control TO {app}, {reader}")
            )
            await c.execute(
                sa.text(
                    f"GRANT SELECT ON gymbot_control.restore_state TO {app}, {reader}"
                )
            )
        await c.execute(
            sa.text(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO {app}")
        )
        await c.execute(
            sa.text(f"GRANT SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO {reader}")
        )
        await c.execute(
            sa.text(
                f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA {schema} "
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {app}"
            )
        )
        await c.execute(
            sa.text(
                f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA {schema} "
                f"GRANT SELECT ON TABLES TO {reader}"
            )
        )
        await c.execute(
            sa.text(
                f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA {schema} "
                f"GRANT USAGE, SELECT ON SEQUENCES TO {app}"
            )
        )
