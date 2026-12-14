"""Публикация, просмотр и независимый импорт; токен не входит в события."""

import re
import secrets
from uuid import uuid4

import sqlalchemy as sa

from gymbot.catalog.plan_snapshot import snapshot
from gymbot.catalog.repository import CatalogError, uid
from gymbot.storage.schema import (
    exercise,
    plan_set,
    plan_slot,
    program,
    program_import,
    program_share,
)
from gymbot.telegram.catalog_ui import Button, Screen, nav
from gymbot.telegram.share_link import forward_plan_button

TOKEN = re.compile(r"p_[A-Za-z0-9_-]{32}\Z")


def username(value):
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_]{5,32}", value)
        else None
    )


async def lookup(c, token):
    if not TOKEN.fullmatch(token):
        raise CatalogError("Ссылка недоступна или отозвана.")
    identifier = await c.scalar(
        sa.select(program_share.c.id).where(
            program_share.c.token == token, program_share.c.revoked_at.is_(None)
        )
    )
    if identifier is None:
        raise CatalogError("Ссылка недоступна или отозвана.")
    return str(identifier)


async def read(c, identifier, *, owner_id=None):
    condition = [program_share.c.id == uid(identifier)]
    if owner_id is not None:
        condition.append(program_share.c.owner_id == owner_id)
    row = (
        (await c.execute(sa.select(program_share).where(*condition).with_for_update()))
        .mappings()
        .first()
    )
    if row is None or row["revoked_at"] is not None:
        raise CatalogError(
            "Ссылка недоступна или отозвана. Уже добавленная копия "
            "остаётся у получателя."
        )
    return row


async def publish(repo, program_id, now):
    data = await snapshot(repo, program_id)
    # Новая явная публикация — новая неизменяемая версия ссылки. Старые можно отозвать.
    identifier = uuid4()
    await repo.connection.execute(
        program_share.insert().values(
            id=identifier,
            owner_id=repo.owner_id,
            program_id=uid(program_id),
            token="p_" + secrets.token_urlsafe(24),
            snapshot=data,
            created_at=now,
        )
    )
    return str(identifier)


async def revoke(repo, identifier, now):
    # Владелец уже заблокирован первой блокировкой команды. Импорт берёт только
    # свою identity и эту строку, никогда не блокирует identity автора.
    row = (
        await repo.connection.execute(
            sa.select(program_share.c.id)
            .where(
                program_share.c.id == uid(identifier),
                program_share.c.owner_id == repo.owner_id,
            )
            .with_for_update()
        )
    ).first()
    if row is None:
        raise CatalogError("Публикация недоступна.")
    await repo.connection.execute(
        program_share.update()
        .where(program_share.c.id == uid(identifier))
        .values(revoked_at=now)
    )


async def import_plan(repo, identifier):
    row = await read(repo.connection, identifier)
    prior = await repo.connection.scalar(
        sa.select(program_import.c.program_id).where(
            program_import.c.owner_id == repo.owner_id,
            program_import.c.share_id == row["id"],
        )
    )
    if prior:
        deleted = await repo.connection.scalar(
            sa.select(program.c.deleted).where(
                program.c.id == prior, program.c.owner_id == repo.owner_id
            )
        )
        if not deleted:
            return prior, False
        await repo.connection.execute(
            program_import.delete().where(
                program_import.c.owner_id == repo.owner_id,
                program_import.c.share_id == row["id"],
            )
        )
    data = row["snapshot"]
    plan = await repo.create(program, data["program"]["name"])
    number = await repo.connection.scalar(
        sa.select(sa.func.coalesce(sa.func.max(exercise.c.number), 0)).where(
            exercise.c.owner_id == repo.owner_id
        )
    )
    entries, slots, sets, refs = [], [], [], {}
    for i, entry in enumerate(data["exercises"], 1):
        eid = uuid4()
        refs[entry["key"]] = eid
        entries.append(
            dict(
                id=eid,
                owner_id=repo.owner_id,
                number=number + i,
                name=entry["name"],
                description=entry["description"],
            )
        )
    for item in data["slots"]:
        sid = uuid4()
        slots.append(
            dict(
                id=sid,
                owner_id=repo.owner_id,
                program_id=plan["id"],
                exercise_id=refs[item["exercise"]],
                position=item["position"],
                rest=item["rest"],
            )
        )
        sets.extend(
            dict(id=uuid4(), owner_id=repo.owner_id, slot_id=sid, position=i, raw=value)
            for i, value in enumerate(item["sets"], 1)
        )
    for table, rows in ((exercise, entries), (plan_slot, slots), (plan_set, sets)):
        for start in range(0, len(rows), 250):
            await repo.connection.execute(table.insert(), rows[start : start + 250])
    await repo.connection.execute(
        program_import.insert().values(
            owner_id=repo.owner_id, share_id=row["id"], program_id=plan["id"]
        )
    )
    return plan["id"], True


def preview(data, page=0):
    # Одна позиция на экран: повтор длинного описания в 10k позициях не
    # размножается в общей строке. Финальный пагинатор делит только этот текст.
    lines = [
        f"Программа: {data['program']['name']}",
        f"Опубликованная версия {data['program']['version']}",
        "Независимая копия сохранённого плана. История и настройки "
        "автора не передаются.",
    ]
    if not data["slots"]:
        lines.append("Пустая программа: упражнений пока нет.")
        return "\n".join(lines)
    page = max(0, min(page, len(data["slots"]) - 1))
    slot = data["slots"][page]
    entry = next(item for item in data["exercises"] if item["key"] == slot["exercise"])
    rest = (
        "настройка получателя"
        if slot["rest"] is None
        else ("выключен" if slot["rest"] == 0 else f"{slot['rest']} с")
    )
    lines.extend(
        [
            f"Упражнение №{slot['position']} из {len(data['slots'])}: {entry['name']}",
            entry["description"],
            f"Отдых: {rest}",
        ]
    )
    lines.extend(f"{i}. {value}" for i, value in enumerate(slot["sets"], 1))
    if not slot["sets"]:
        lines.append("Подходов пока нет.")
    return "\n".join(lines)


class Sharing:
    def __init__(self, catalogue):
        self.c = catalogue

    async def execute(self, action, data):
        cat = self.c
        if action == "share_publish":
            if not username(cat.bot_username):
                raise CatalogError(
                    "Публикация временно недоступна: не удалось определить имя бота."
                )
            identifier = await publish(cat.repo, data["program_id"], cat.work.repo.now)
            cat.state = dict(view="publication", id=identifier, back=dict(cat.state))
            return "sharing.published"
        if action == "share_revoke":
            await revoke(cat.repo, data["share_id"], cat.work.repo.now)
            cat.state = dict(
                view="share_revoked", back=cat.state.get("back", {"view": "programs"})
            )
            return "sharing.revoked"
        if action == "share_import":
            identifier, created = await import_plan(cat.repo, data["share_id"])
            cat.state = dict(
                view="program", id=str(identifier), back={"view": "programs"}
            )
            return "sharing.imported" if created else "sharing.already_imported"
        return None

    async def render(self):
        cat, state = self.c, self.c.state
        back = nav("Назад", state.get("back", {"view": "main"}))
        if state["view"] == "share_revoked":
            return Screen(
                "Ссылка отозвана. Новые просмотры и импорты закрыты; ранее "
                "добавленные копии остаются.",
                [[back]],
            )
        if state["view"] == "sharing":
            plan = await cat.repo.get(program, state["program_id"])
            shares = (
                (
                    await cat.connection.execute(
                        sa.select(program_share.c.id, program_share.c.created_at)
                        .where(
                            program_share.c.owner_id == cat.owner["id"],
                            program_share.c.program_id == plan["id"],
                            program_share.c.revoked_at.is_(None),
                        )
                        .order_by(program_share.c.created_at.desc(), program_share.c.id)
                        .limit(9)
                        .offset(state.get("page", 0) * 8)
                    )
                )
                .mappings()
                .all()
            )
            rows = [
                [
                    Button(
                        "Опубликовать снимок",
                        "share_publish",
                        {
                            "program_id": str(plan["id"]),
                            "expected_program": plan["version"],
                        },
                    )
                ]
            ]
            for i, share in enumerate(shares[:8], 1):
                rows.append(
                    [
                        nav(
                            f"Публикация {state.get('page', 0) * 8 + i}",
                            dict(
                                view="publication",
                                id=str(share["id"]),
                                back=dict(state),
                            ),
                        )
                    ]
                )
            pager = []
            if state.get("page", 0):
                pager.append(nav("←", dict(state, page=state["page"] - 1)))
            if len(shares) > 8:
                pager.append(nav("→", dict(state, page=state.get("page", 0) + 1)))
            if pager:
                rows.append(pager)
            rows.append([back])
            return Screen(
                "Поделиться сохранённой программой. Ссылка открывает "
                "неизменяемый снимок всем, у кого она есть. Получатели смогут "
                "добавить отдельную копию; отзыв закроет только будущие "
                "просмотры и импорты. Черновики не публикуются.",
                rows,
            )
        try:
            row = await read(
                cat.connection,
                state["id"],
                owner_id=cat.owner["id"] if state["view"] == "publication" else None,
            )
        except CatalogError:
            cat.state = {
                "view": "share_revoked",
                "back": state.get("back", {"view": "main"}),
            }
            return Screen(
                "Ссылка недоступна или отозвана. Уже добавленная копия "
                "остаётся у получателя.",
                [[back]],
            )
        page = max(
            0, min(state.get("page", 0), max(0, len(row["snapshot"]["slots"]) - 1))
        )
        state["page"] = page
        pager = []
        if page:
            pager.append(nav("←", dict(state, page=page - 1, text_page=0)))
        if page + 1 < len(row["snapshot"]["slots"]):
            pager.append(nav("→", dict(state, page=page + 1, text_page=0)))
        navigation = [pager] if pager else []
        if state["view"] == "publication":
            name = username(cat.bot_username)
            if not name:
                raise CatalogError(
                    "Не удалось определить имя бота. Откройте публикацию позже."
                )
            text = (
                f"Ссылка на сохранённый снимок:\nhttps://t.me/{name}?start={row['token']}\n\n"
                + preview(row["snapshot"], page)
            )
            return Screen(
                text,
                navigation
                + [
                    [forward_plan_button(name, row["token"])],
                    [
                        Button(
                            "Отозвать ссылку",
                            "share_revoke",
                            {"share_id": str(row["id"])},
                        )
                    ],
                    [back],
                ],
            )
        return Screen(
            preview(row["snapshot"], page),
            navigation
            + [
                [Button("Добавить себе", "share_import", {"share_id": str(row["id"])})],
                [back],
            ],
        )
