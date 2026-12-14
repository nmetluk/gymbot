"""Изолированный HTTP Bot API для настоящего aiogram без внешнего Telegram."""

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiohttp import web

from gymbot.telegram.transport import Outgoing, TelegramTransport


@asynccontextmanager
async def bot_api():
    api = SimpleNamespace(
        updates=[],
        commands={},
        messages={},
        sent=[],
        answers=[],
        methods=[],
        photos=[],
        documents=[],
        document_outcomes=[],
        photo_outcomes=[],
        deletes=[],
        delete_outcomes=[],
    )

    async def endpoint(request):
        method = request.match_info["method"]
        api.methods.append(method)
        data = await request.post()
        if method == "getUpdates":
            offset = int(data["offset"]) if "offset" in data else None
            updates, api.updates[:] = list(api.updates), []
            result = [u for u in updates if offset is None or u["update_id"] >= offset]
        elif method in {"setMyCommands", "getMyCommands"}:
            scope = json.loads(data["scope"])["type"]
            key = (scope, data.get("language_code", ""))
            if method == "setMyCommands":
                api.commands[key] = json.loads(data["commands"])
                result = True
            else:
                result = [
                    dict(command, extra_field=True) for command in api.commands[key]
                ]
        elif method == "answerCallbackQuery":
            api.answers.append(data["callback_query_id"])
            result = True
        elif method == "deleteMessage":
            key = (int(data["chat_id"]), int(data["message_id"]))
            api.deletes.append(key)
            if api.delete_outcomes:
                outcome = api.delete_outcomes.pop(0)
                if outcome == "disconnect":
                    request.transport.close()
                    return web.Response()
                if outcome is not None:
                    return web.json_response(outcome, status=outcome["error_code"])
            api.messages.pop(key, None)
            result = True
        else:
            chat = int(data["chat_id"])
            identifier = (
                int(data["message_id"]) if "message_id" in data else len(api.sent) + 1
            )
            keyboard = (
                json.loads(data["reply_markup"]) if "reply_markup" in data else None
            )
            entities = json.loads(data["entities"]) if "entities" in data else None
            photo = None
            document, filename = None, None
            if method == "sendDocument":
                reference = data["document"]
                assert reference.startswith("attach://")
                upload = data[reference.removeprefix("attach://")]
                assert request.content_type == "multipart/form-data"
                filename, document = upload.filename, upload.file.read()
                api.documents.append((chat, filename, document))
                outcome = (
                    api.document_outcomes.pop(0) if api.document_outcomes else None
                )
                if outcome == "disconnect":
                    request.transport.close()
                    return web.Response()
                if outcome is not None:
                    return web.json_response(outcome, status=outcome["error_code"])
            if method == "sendPhoto":
                reference = data["photo"]
                assert reference.startswith("attach://")
                upload = data[reference.removeprefix("attach://")]
                assert request.content_type == "multipart/form-data"
                assert upload.filename == "progress.png"
                photo = upload.file.read()
                api.photos.append((chat, photo))
                outcome = api.photo_outcomes.pop(0) if api.photo_outcomes else None
                if outcome == "disconnect":
                    request.transport.close()
                    return web.Response()
                if outcome is not None:
                    return web.json_response(outcome, status=outcome["error_code"])
            previous = api.messages.get((chat, identifier))
            value = data.get(
                "caption", data.get("text", previous.text if previous else "")
            )
            if method == "editMessageReplyMarkup" and previous:
                entities = previous.entities
            outgoing = Outgoing(
                chat,
                value,
                keyboard=keyboard,
                message_id=identifier,
                entities=entities,
                photo=photo,
                document=document,
                filename=filename,
            )
            api.sent.append(outgoing)
            api.messages[(chat, identifier)] = outgoing
            result = {
                "message_id": identifier,
                "date": 1800000000,
                "chat": {"id": chat, "type": "private"},
                "text": value,
            }
        return web.json_response({"ok": True, "result": result})

    server = web.Application()
    server.router.add_post("/bot{token}/{method}", endpoint)
    runner = web.AppRunner(server)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    session = AiohttpSession(
        api=TelegramAPIServer.from_base(f"http://127.0.0.1:{port}")
    )
    transport = TelegramTransport(Bot("999:" + "x" * 35, session=session))
    transport.updates, transport.messages = api.updates, api.messages
    transport.sent, transport.answers = api.sent, api.answers
    try:
        yield transport, api
    finally:
        await session.close()
        await runner.cleanup()
