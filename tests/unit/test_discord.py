"""Cliente del webhook de Discord y paso del HTML de Telegram a su Markdown (ADR 0025)."""

from __future__ import annotations

import json

import pytest
from pydantic import SecretStr

from discountz.app.discord import split_message, to_markdown
from discountz.domain.errors import DiscordError, DiscordOff, DiscordRejected
from discountz.infra.discord import DiscordWebhook, parse_routes
from discountz.infra.http import FakeHttp, HttpResponse

URL = "https://discord.com/api/webhooks/123456/secreto-de_prueba"
POST = f"{URL}?wait=true"


def resp(status: int) -> HttpResponse:
    return HttpResponse(status, URL, {}, b'{"message": "Invalid Webhook Token"}', 1)


def client(status: int = 200, url: str = URL) -> tuple[DiscordWebhook, FakeHttp]:
    http = FakeHttp({POST: resp(status)})
    return DiscordWebhook(SecretStr(url), http), http


def test_send_text_without_mentions_or_previews() -> None:
    hook, http = client()
    hook.send("hola @everyone", None, silent=False)
    assert http.calls == [
        ("POST", POST, {"content": "hola @everyone", "allowed_mentions": {"parse": []}, "flags": 4})
    ]


def test_send_card_uploads_the_image_and_silences_it() -> None:
    hook, http = client()
    hook.send("oferta", b"PNG", silent=True)
    data, files = http.uploads[0]
    assert data is not None
    assert json.loads(data["payload_json"]) == {
        "content": "oferta",
        "allowed_mentions": {"parse": []},
        "flags": 4 | 4096,
    }
    assert files == {"files[0]": ("oferta.png", b"PNG", "image/png")}


@pytest.mark.parametrize(
    ("status", "exc", "code"),
    [
        (400, DiscordRejected, "http_400"),
        (413, DiscordRejected, "http_413"),
        (401, DiscordOff, "http_401"),
        (403, DiscordOff, "http_403"),
        (404, DiscordOff, "http_404"),
        (429, DiscordError, "http_429"),
        (502, DiscordError, "http_502"),
    ],
)
def test_errors_carry_only_a_code(status: int, exc: type[DiscordError], code: str) -> None:
    hook, _ = client(status)
    with pytest.raises(DiscordError) as info:
        hook.send("x", None, silent=False)
    assert type(info.value) is exc
    assert str(info.value) == code


@pytest.mark.parametrize(
    "url",
    [
        "https://discord.com.evil.co/api/webhooks/1/abc",
        "http://discord.com/api/webhooks/1/abc",
        "https://discord.com/api/webhooks/1/abc/../../users",
        "discord.com/api/webhooks/1/abc",
    ],
)
def test_foreign_url_is_never_called(url: str) -> None:
    hook, http = client(url=url)
    with pytest.raises(DiscordOff) as info:
        hook.send("x", None, silent=False)
    assert str(info.value) == "bad_url"
    assert http.calls == []


def test_url_with_blanks_around_works_and_stays_out_of_repr() -> None:
    hook, http = client(url=f" {URL}\n")
    hook.send("x", None, silent=False)
    assert len(http.calls) == 1
    assert "secreto" not in repr(hook)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("<b>US$4,99</b>\nCupón <code>T6_YL</code>", "**US$4,99**\nCupón `T6_YL`"),
        ("<i>antes</i> <s>$99.900</s>", "*antes* ~~$99.900~~"),
        ("Cable 2*3 [USB_C] ~A~ | `x`", "Cable 2\\*3 \\[USB\\_C\\] \\~A\\~ \\| \\`x\\`"),
        ("Celular &lt;Moto&gt; A&amp;B", "Celular \\<Moto\\> A&B"),
        (
            '• <a href="https://x.co/a_(b)?c=1&amp;d=2">Lonchera [Totto]</a> · 1',
            "• [Lonchera \\[Totto\\]](<https://x.co/a_(b)?c=1&d=2>) · 1",
        ),
    ],
)
def test_to_markdown(body: str, expected: str) -> None:
    assert to_markdown(body) == expected


def test_split_message_cuts_between_lines() -> None:
    line = f"• [Producto](<https://www.exito.com/{'x' * 150}>)"
    parts = split_message("\n".join([line] * 50))
    assert len(parts) > 1
    assert all(len(p) <= 2000 for p in parts)
    assert "\n".join(parts).split("\n") == [line] * 50
    assert split_message("corto") == ["corto"]
    assert [len(p) for p in split_message("x" * 2500)] == [2000, 500]


def test_parse_routes_forgives_the_format_and_counts_what_it_skips() -> None:
    text = f"""
    tecnologia {URL}
    #Hogar = {URL}

    moda={URL}
    tecnolgia {URL}
    libros
    otros https://example.com/x
    """
    routes, bad = parse_routes(text, {"tecnologia", "hogar", "moda", "libros", "otros"})
    assert {name: url.get_secret_value() for name, url in routes.items()} == {
        "tecnologia": URL,
        "hogar": URL,
        "moda": URL,
    }
    assert bad == 3
