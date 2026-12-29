"""Cliente de la API de Telegram sobre `FakeHttp` (spec §5.1, §5.4, §5.5 y §7.1)."""

from __future__ import annotations

import json

import pytest
from pydantic import SecretStr

from discountz.domain.errors import (
    TelegramBadRequest,
    TelegramConflict,
    TelegramError,
    TelegramForbidden,
    TelegramRetryAfter,
    TelegramThreadNotFound,
    Unavailable,
)
from discountz.infra.http import FakeHttp, HttpResponse
from discountz.infra.telegram import CallbackQuery, IncomingMessage, TelegramClient, Update

TOKEN = "123456:ABC-secreto_de_prueba"  # noqa: S105 - token falso de prueba
API = f"https://api.telegram.org/bot{TOKEN}"


def resp(payload: object, status: int = 200) -> HttpResponse:
    return HttpResponse(status, "https://api.telegram.org/", {}, json.dumps(payload).encode(), 5)


def client(routes: dict[str, HttpResponse | list[HttpResponse]]) -> tuple[TelegramClient, FakeHttp]:
    http = FakeHttp(routes)
    return TelegramClient(SecretStr(TOKEN), http), http


def test_get_updates_parses_messages_and_callbacks() -> None:
    payload = {
        "ok": True,
        "result": [
            {
                "update_id": 10,
                "message": {
                    "message_id": 5,
                    "from": {"id": 42, "is_bot": False},
                    "chat": {"id": 42, "type": "private"},
                    "text": "/ayuda",
                },
            },
            {
                "update_id": 11,
                "callback_query": {
                    "id": "cbq1",
                    "from": {"id": 42},
                    "message": {"message_id": 7, "chat": {"id": 42}},
                    "data": "mute:L1:30",
                },
            },
            {"update_id": 12, "edited_message": {"weird": True}},
            {"update_id": 13, "message": {"message_id": "x"}},
        ],
    }
    tg, http = client({f"{API}/getUpdates": resp(payload)})
    updates = tg.get_updates(offset=10)
    assert updates == [
        Update(10, IncomingMessage(5, 42, 42, "/ayuda"), None),
        Update(11, None, CallbackQuery("cbq1", 42, 42, 7, "mute:L1:30")),
        Update(12, None, None),
        Update(13, None, None),
    ]
    method, _, body = http.calls[0]
    assert method == "POST"
    assert body == {
        "offset": 10,
        "timeout": 0,
        "limit": 100,
        "allowed_updates": ["message", "callback_query"],
    }


def test_send_message_posts_html_without_preview() -> None:
    tg, http = client({f"{API}/sendMessage": resp({"ok": True, "result": {"message_id": 99}})})
    markup = {"inline_keyboard": [[{"text": "Seguir", "callback_data": "fol:L1"}]]}
    mid = tg.send_message(42, "<b>hola</b>", markup, silent=True, reply_to_message_id=5)
    assert mid == 99
    assert http.calls[0][2] == {
        "chat_id": 42,
        "text": "<b>hola</b>",
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
        "disable_notification": True,
        "reply_markup": markup,
        "reply_parameters": {"message_id": 5, "allow_sending_without_reply": True},
    }


def test_send_plain_text_omits_parse_mode() -> None:
    tg, http = client({f"{API}/sendMessage": resp({"ok": True, "result": {"message_id": 1}})})
    tg.send_message(42, "a < b", None, silent=False, parse_mode=None)
    body = http.calls[0][2]
    assert body is not None
    assert "parse_mode" not in body
    assert "reply_markup" not in body


def test_edit_and_answer_callback() -> None:
    tg, http = client(
        {
            f"{API}/editMessageText": resp({"ok": True, "result": True}),
            f"{API}/answerCallbackQuery": resp({"ok": True, "result": True}),
        }
    )
    tg.edit_message(42, 7, "<i>x</i>", None)
    tg.answer_callback("cbq1", "Listo")
    assert http.calls[0][2] == {
        "chat_id": 42,
        "message_id": 7,
        "text": "<i>x</i>",
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }
    assert http.calls[1][2] == {"callback_query_id": "cbq1", "text": "Listo"}


@pytest.mark.parametrize(
    ("status", "payload", "exc"),
    [
        (
            429,
            {"ok": False, "error_code": 429, "parameters": {"retry_after": 7}},
            TelegramRetryAfter,
        ),
        (400, {"ok": False, "error_code": 400, "description": "can't parse"}, TelegramBadRequest),
        (403, {"ok": False, "error_code": 403, "description": "blocked"}, TelegramForbidden),
        (409, {"ok": False, "error_code": 409, "description": "webhook"}, TelegramConflict),
        (502, {"ok": False, "error_code": 502}, TelegramError),
    ],
)
def test_errors_map_to_types_without_secrets(
    status: int, payload: dict[str, object], exc: type[TelegramError]
) -> None:
    tg, _ = client({f"{API}/sendMessage": resp(payload, status)})
    with pytest.raises(exc) as info:
        tg.send_message(42, "x", None, silent=False)
    assert TOKEN not in str(info.value)
    assert "parse" not in str(info.value)  # nunca la descripción de Telegram
    if isinstance(info.value, TelegramRetryAfter):
        assert info.value.retry_after == 7


def test_network_error_becomes_telegram_error() -> None:
    class Down:
        def request(self, *args: object, **kwargs: object) -> HttpResponse:
            raise Unavailable("telegram", "network")

    tg = TelegramClient(SecretStr(TOKEN), Down())
    with pytest.raises(TelegramError) as info:
        tg.get_updates(offset=0)
    assert str(info.value) == "network"


def test_non_json_body_is_telegram_error() -> None:
    bad = HttpResponse(200, "https://api.telegram.org/", {}, b"<html>", 1)
    tg, _ = client({f"{API}/getUpdates": bad})
    with pytest.raises(TelegramError, match="bad_response"):
        tg.get_updates(offset=0)


def test_repr_hides_token() -> None:
    tg, _ = client({})
    assert TOKEN not in repr(tg)


PNG = b"\x89PNG\r\n\x1a\nfalso"


def test_send_photo_multipart() -> None:
    tg, http = client({f"{API}/sendPhoto": resp({"ok": True, "result": {"message_id": 77}})})
    markup = {"inline_keyboard": [[{"text": "Seguir", "callback_data": "fol:L1"}]]}
    mid = tg.send_photo(1, PNG, "<b>hola</b>", markup, silent=True, thread_id=5)
    assert mid == 77
    method, _, body = http.calls[0]
    assert (method, body) == ("POST", None)
    data, files = http.uploads[0]
    assert files == {"photo": ("alerta.png", PNG, "image/png")}
    assert data is not None
    assert data["chat_id"] == "1"
    assert data["caption"] == "<b>hola</b>"
    assert data["parse_mode"] == "HTML"
    assert data["message_thread_id"] == "5"
    assert data["disable_notification"] == "true"
    assert json.loads(data["reply_markup"]) == markup


def test_send_photo_without_thread_or_markup() -> None:
    tg, http = client({f"{API}/sendPhoto": resp({"ok": True, "result": {"message_id": 1}})})
    tg.send_photo(1, PNG, "x", None, silent=False, thread_id=None)
    data, _ = http.uploads[0]
    assert data is not None
    assert "message_thread_id" not in data
    assert "reply_markup" not in data


def test_send_message_with_thread() -> None:
    tg, http = client({f"{API}/sendMessage": resp({"ok": True, "result": {"message_id": 3}})})
    tg.send_message(1, "hola", None, silent=False, thread_id=9)
    assert http.calls[0][2]["message_thread_id"] == 9  # type: ignore[index]
    tg.send_message(1, "hola", None, silent=False)
    assert "message_thread_id" not in http.calls[1][2]  # type: ignore[operator]


def test_create_forum_topic_returns_thread_id() -> None:
    result = {"message_thread_id": 321, "name": "📱 Tecnología", "icon_color": 7322096}
    tg, http = client({f"{API}/createForumTopic": resp({"ok": True, "result": result})})
    assert tg.create_forum_topic(-100, "📱 Tecnología") == 321
    assert http.calls[0][2] == {"chat_id": -100, "name": "📱 Tecnología"}


@pytest.mark.parametrize(
    ("status", "description", "code"),
    [
        (403, "Forbidden: bot was kicked from the supergroup chat", "forbidden"),
        (400, "Bad Request: chat not found", "chat_not_found"),
        (401, "Unauthorized", "unauthorized"),
    ],
)
def test_lost_access_maps_to_forbidden_with_its_code(
    status: int, description: str, code: str
) -> None:
    """Con el bot bloqueado, Telegram contesta 400 y parecía un mensaje mal armado."""
    body = {"ok": False, "error_code": status, "description": description}
    tg, _ = client({f"{API}/sendMessage": resp(body, status)})
    with pytest.raises(TelegramForbidden) as info:
        tg.send_message(-100, "x", None, silent=False)
    assert str(info.value) == code


def test_error_detail_names_the_method_and_stays_out_of_the_text() -> None:
    body = {"ok": False, "error_code": 400, "description": "Bad Request: BOT_FROZEN"}
    tg, http = client({f"{API}/sendChatAction": resp(body, 400)})
    with pytest.raises(TelegramBadRequest) as info:
        tg.send_typing(-100)
    assert http.calls[0][2] == {"chat_id": -100, "action": "typing"}
    assert str(info.value) == "bad_request"  # lo único que llega al log y a la BD
    assert info.value.detail == "sendChatAction: Bad Request: BOT_FROZEN"


def test_thread_not_found_error() -> None:
    body = {"ok": False, "error_code": 400, "description": "Bad Request: message thread not found"}
    tg, _ = client({f"{API}/sendMessage": resp(body, 400)})
    with pytest.raises(TelegramThreadNotFound) as info:
        tg.send_message(1, "x", None, silent=False, thread_id=4)
    assert isinstance(info.value, TelegramBadRequest)
    assert "thread" in str(info.value)


def test_setup_bot_menu_deletes_webhook_and_sets_chat_commands() -> None:
    tg, http = client(
        {
            f"{API}/deleteWebhook": resp({"ok": True, "result": True}),
            f"{API}/setMyCommands": resp({"ok": True, "result": True}),
        }
    )
    tg.delete_webhook()
    tg.set_my_commands(-1001, (("estado", "Salud de las fuentes"),))
    assert http.calls[0][2] == {"drop_pending_updates": False}
    assert http.calls[1][2] == {
        "commands": [{"command": "estado", "description": "Salud de las fuentes"}],
        "scope": {"type": "chat", "chat_id": -1001},
    }
