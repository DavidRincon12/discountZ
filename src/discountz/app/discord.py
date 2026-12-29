"""Pase de Discord (ADR 0025): cada oferta y cada resumen sale también por un webhook.

No depende de la entrega a Telegram: lee de `outbox` lo vigente sin `discord_at`, esté como esté
su `status`, y lo marca apenas sale su primer mensaje: una caída en medio repite como mucho ese, y
un resumen partido que falla a la mitad pierde el resto en vez de repetir el comienzo.

Lo que sale en el canal general se copia, sin sonido, al canal de su tema y, si se leyó de un canal
de Telegram, también a `telegram` (ADR 0026). Una copia que falla no se repite.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from html.parser import HTMLParser

import psycopg

from discountz.app.deliver import (
    MAX_PER_CYCLE,
    PACE_S,
    PhotoFetcher,
    PhotoPending,
    card_png,
    link_buttons_only,
)
from discountz.domain.errors import DiscordError, DiscordOff, DiscordRejected
from discountz.domain.topics import TOPIC_CODES
from discountz.infra import db
from discountz.infra.discord import MAX_CONTENT, DiscordWebhook
from discountz.infra.log import event

log = logging.getLogger(__name__)

PHOTO_WAIT = timedelta(minutes=9)  # lo mismo que espera Telegram antes del cuadro gris
FALLBACK_ROUTE = "otros"  # temas sin canal propio
TELEGRAM_ROUTE = "telegram"
ROUTES = frozenset({*TOPIC_CODES, TELEGRAM_ROUTE})
_MARKS = {"b": "**", "i": "*", "s": "~~", "code": "`"}
_SPECIAL_RE = re.compile(r"([\\*_~`|<>\[\]])")


class _Markdown(HTMLParser):
    """HTML de Telegram → Markdown de Discord. El texto se escapa, salvo dentro de `<code>`."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._code = False
        self._href = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._href = dict(attrs).get("href") or ""
            self.out.append("[")
        self._code = self._code or tag == "code"
        self.out.append(_MARKS.get(tag, ""))

    def handle_endtag(self, tag: str) -> None:
        self.out.append(f"](<{self._href}>)" if tag == "a" else _MARKS.get(tag, ""))
        self._code = self._code and tag != "code"

    def handle_data(self, data: str) -> None:
        self.out.append(data if self._code else _SPECIAL_RE.sub(r"\\\1", data))


def to_markdown(body_html: str) -> str:
    parser = _Markdown()
    parser.feed(body_html)
    parser.close()
    return "".join(parser.out)


def split_message(text: str, limit: int = MAX_CONTENT) -> list[str]:
    """Parte entre líneas, para no cortar un enlace; solo corta una línea que no quepa sola."""
    parts: list[str] = []
    for line in text.split("\n"):
        if parts and len(parts[-1]) + 1 + len(line) <= limit:
            parts[-1] += f"\n{line}"
        else:
            parts.extend(line[i : i + limit] for i in range(0, len(line) or 1, limit))
    return parts


def _content(row: db.DiscordRow) -> str:
    keyboard = (link_buttons_only(row.reply_markup) or {}).get("inline_keyboard", [])
    links = [f"[{b['text']}](<{b['url']}>)" for buttons in keyboard for b in buttons]
    return "\n".join([to_markdown(row.body_html), *([" · ".join(links)] if links else [])])


def _routes_for(row: db.DiscordRow) -> list[tuple[str, ...]]:
    """Canales de una oferta; cada uno con su reemplazo. Un resumen de varios temas, ninguno."""
    out: list[tuple[str, ...]] = []
    if row.topic:
        out.append((row.topic, FALLBACK_ROUTE))
    if row.dedup_key.startswith("canal:tg_"):
        out.append((TELEGRAM_ROUTE,))
    return out


def deliver_discord(
    conn: psycopg.Connection,
    hook: DiscordWebhook,
    now: datetime,
    *,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
    deadline: float,
    photos: PhotoFetcher | None = None,
    limit: int = MAX_PER_CYCLE,
    routes: Mapping[str, DiscordWebhook] | None = None,
) -> int:
    """Envía lo pendiente y devuelve cuántas filas salieron. Un fallo del canal la corta."""
    sent = 0
    routes = routes or {}
    gone: set[str] = set()

    def copy(row: db.DiscordRow, parts: list[str], png: bytes | None) -> None:
        for options in _routes_for(row):
            name = next((n for n in options if n in routes), None)
            if name is None or name in gone:
                continue
            try:
                for i, part in enumerate(parts):
                    routes[name].send(part, png if i == 0 else None, silent=True)
            except DiscordError as exc:
                if isinstance(exc, DiscordOff):
                    gone.add(name)
                    event(log, "discord_off", logging.ERROR, ref=name, code=str(exc))
                else:
                    event(log, "discord_failed", logging.WARNING, ref=name, code=str(exc))

    for row in db.discord_pending(conn, limit, now):
        if monotonic() >= deadline:
            break
        png = None
        if row.card is not None:
            url, photo = row.card.get("image_url"), None
            if photos and isinstance(url, str):
                try:
                    photo = photos(str(row.card["store"]), url)
                except PhotoPending:
                    if now < row.created_at + PHOTO_WAIT:
                        continue
            try:
                png = card_png(row.card, photo)
            except Exception as exc:  # una tarjeta mala no puede trabar las demás: sale el texto
                event(log, "render_bug", logging.ERROR, ref=f"O{row.id}", error=type(exc).__name__)
        parts = split_message(_content(row))
        try:
            for i, part in enumerate(parts):
                hook.send(part, png if i == 0 else None, silent=row.silent)
                if i == 0:
                    db.mark_discord(conn, row.id, now)
                sleep(PACE_S)
        except DiscordRejected as exc:
            db.mark_discord(conn, row.id, now)
            event(log, "discord_rejected", logging.WARNING, ref=f"O{row.id}", code=str(exc))
        except DiscordOff as exc:
            event(log, "discord_off", logging.ERROR, code=str(exc))
            break
        except DiscordError as exc:
            event(log, "discord_failed", logging.WARNING, code=str(exc))
            break
        else:
            sent += 1
            copy(row, parts, png)
    if sent:
        event(log, "discord_sent", count=sent)
    return sent
