"""Привязки сообщения, версии представления и непрозрачные ключи действий."""

import json
import secrets
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from gymbot.catalog.repository import CatalogError
from gymbot.storage.schema import action_key, card, dialog, draft_session, outbox
from gymbot.telegram.messages import INTRODUCTION_PREFIXES, with_introduction
from gymbot.telegram.text_pages import caption


async def resolve(connection, callback, owner_id):
    if callback.data and callback.data.startswith("v1.t."):
        from gymbot.delivery.timers import resolve as resolve_timer

        return await resolve_timer(connection, callback, owner_id)
    if callback.data and callback.data.startswith("v1.w."):
        from gymbot.workouts.cards import resolve as resolve_work

        return await resolve_work(connection, callback, owner_id)
    key = (
        (
            await connection.execute(
                sa.select(action_key).where(
                    action_key.c.token == callback.data,
                    action_key.c.owner_id == owner_id,
                )
            )
        )
        .mappings()
        .first()
    )
    if key is None or callback.message is None:
        raise CatalogError("Кнопка недоступна. Откройте актуальное меню.")
    panel = (
        (
            await connection.execute(
                sa.select(card)
                .where(
                    card.c.id == key["card_id"],
                    card.c.owner_id == owner_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .one()
    )
    if (
        callback.message.chat.type != "private"
        or panel["chat_id"] != callback.message.chat.id
        or panel["message_id"] != callback.message.message_id
        or panel["generation"] != key["generation"]
    ):
        raise CatalogError("Сообщение устарело. Откройте актуальное меню.")
    if not key["relaxed"] and panel["version"] != key["version"]:
        raise CatalogError("Кнопка устарела. Используйте актуальную карточку.")
    if key["relaxed"]:
        state = await connection.scalar(
            sa.select(dialog.c.state).where(dialog.c.owner_id == owner_id)
        )
        if state.get("view") != "editor" or state.get("id") != str(key["editor_id"]):
            raise CatalogError("Редактор сейчас не открыт. Вернитесь к черновику.")
    if key["editor_id"]:
        draft = (
            (
                await connection.execute(
                    sa.select(draft_session)
                    .where(
                        draft_session.c.id == key["editor_id"],
                        draft_session.c.owner_id == owner_id,
                    )
                    .with_for_update()
                )
            )
            .mappings()
            .first()
        )
        if draft is None or draft["status"] != "active":
            raise CatalogError("Черновик закрыт. Откройте редактор снова.")
        if not key["relaxed"] and draft["revision"] != key["editor_revision"]:
            raise CatalogError("Черновик изменён. Используйте актуальную карточку.")
    return key


async def present(connection, owner, screen, *, finalize=None, replace=False):
    await connection.execute(
        insert(card)
        .values(id=uuid4(), owner_id=owner["id"], chat_id=owner["private_chat_id"])
        .on_conflict_do_nothing(index_elements=[card.c.owner_id])
    )
    panel = (
        (
            await connection.execute(
                sa.select(card).where(card.c.owner_id == owner["id"]).with_for_update()
            )
        )
        .mappings()
        .one()
    )
    in_flight = False
    if replace and panel["message_id"] is None:
        in_flight = await connection.scalar(
            sa.select(
                sa.exists().where(
                    outbox.c.card_id == panel["id"],
                    outbox.c.card_generation == panel["generation"],
                    outbox.c.status == "sending",
                    outbox.c.dispatch_admitted,
                )
            )
        )
    if replace and (panel["message_id"] is not None or in_flight):
        reset = dict(
            generation=panel["generation"] + 1,
            message_id=None,
            sent_text=None,
            sent_entities=None,
            sent_version=None,
        )
        await connection.execute(
            card.update().where(card.c.id == panel["id"]).values(**reset)
        )
        panel = dict(panel, **reset)
    if panel["message_id"] is None:
        uncertain = await connection.scalar(
            sa.select(outbox.c.id)
            .where(
                outbox.c.card_id == panel["id"],
                outbox.c.card_generation == panel["generation"],
                outbox.c.status == "uncertain",
            )
            .limit(1)
        )
        if uncertain:
            unseen_intro = await connection.scalar(
                sa.select(outbox.c.id)
                .where(
                    outbox.c.card_id == panel["id"],
                    outbox.c.card_generation == panel["generation"],
                    sa.or_(
                        *(
                            outbox.c.text.startswith(prefix)
                            for prefix in INTRODUCTION_PREFIXES
                        )
                    ),
                    outbox.c.status == "uncertain",
                )
                .limit(1)
            )
            panel = dict(panel, generation=panel["generation"] + 1)
            await connection.execute(
                card.update()
                .where(card.c.id == panel["id"])
                .values(
                    generation=panel["generation"],
                    sent_text=None,
                    sent_entities=None,
                    sent_version=None,
                )
            )
            if unseen_intro:
                screen.text = with_introduction(screen.text)
    if finalize is not None:
        screen = finalize(screen)
    version = panel["version"] + 1
    # Строгие ключи относятся только к текущей версии; relaxed живут ровно
    # до закрытия того же редактора и переиспользуются при его перерисовке.
    active = sa.exists(
        sa.select(draft_session.c.id).where(
            draft_session.c.id == action_key.c.editor_id,
            draft_session.c.status == "active",
        )
    )
    await connection.execute(
        action_key.delete().where(
            action_key.c.card_id == panel["id"],
            sa.or_(
                ~action_key.c.relaxed,
                ~active,
                action_key.c.generation != panel["generation"],
            ),
        )
    )
    reusable = (
        (
            await connection.execute(
                sa.select(action_key).where(
                    action_key.c.card_id == panel["id"],
                    action_key.c.relaxed,
                )
            )
        )
        .mappings()
        .all()
    )
    tokens = {
        (
            row["editor_id"],
            row["action"],
            json.dumps(row["payload"], sort_keys=True),
        ): row["token"]
        for row in reusable
    }
    pending = []
    keyboard = {"inline_keyboard": []}
    for row in screen.rows:
        buttons = []
        for button in row:
            if button.disabled:
                buttons.append({"text": caption(button.display_text), "disabled": {}})
                continue
            if button.url is not None:
                buttons.append(
                    {"text": caption(button.display_text), "url": button.url}
                )
                continue
            editor_id = screen.editor["id"] if screen.editor else None
            identity = (
                editor_id,
                button.action,
                json.dumps(button.payload, sort_keys=True),
            )
            token = tokens.get(identity) if button.relaxed else None
            if token is None:
                token = "v1.p." + secrets.token_urlsafe(16)
                pending.append(
                    dict(
                        token=token,
                        owner_id=owner["id"],
                        card_id=panel["id"],
                        generation=panel["generation"],
                        version=version,
                        action=button.action,
                        payload=button.payload,
                        editor_id=editor_id,
                        editor_revision=screen.editor["revision"]
                        if screen.editor
                        else None,
                        relaxed=button.relaxed,
                    )
                )
            buttons.append(
                {"text": caption(button.display_text), "callback_data": token}
            )
        keyboard["inline_keyboard"].append(buttons)
    if pending:
        await connection.execute(action_key.insert(), pending)
    await connection.execute(
        card.update()
        .where(card.c.id == panel["id"])
        .values(
            version=version,
            text=screen.text,
            keyboard=keyboard,
            share_id=screen.share_id,
        )
    )
    return dict(panel, version=version, keyboard=keyboard)
