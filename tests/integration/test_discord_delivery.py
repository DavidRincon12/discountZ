"""Pase de Discord contra Postgres: independiente de Telegram y sin repetir (ADR 0025)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from pydantic import SecretStr

from discountz.app.deliver import PhotoPending
from discountz.app.discord import deliver_discord
from discountz.infra import db as repo
from discountz.infra.discord import DiscordWebhook
from discountz.infra.http import FakeHttp, HttpResponse

pytestmark = pytest.mark.integration
T = datetime(2026, 12, 29, 15, tzinfo=UTC)
URL = "https://discord.com/api/webhooks/123456/secreto-de_prueba"
CARD: dict[str, object] = {
    "store": "exito",
    "topic": "tecnologia",
    "title": "Celular",
    "url": "https://www.exito.com/celular/p",
    "image_url": "https://exitocol.vteximg.com.br/a.jpg",
    "price_minor": 59_900,
    "currency": "COP",
    "kind": "catalog_drop",
}


def enqueue(
    conn: psycopg.Connection,
    key: str,
    *,
    purpose: repo.Purpose = "alert",
    priority: int = 3,
    ttl: timedelta = timedelta(hours=12),
    card: dict[str, object] | None = None,
    created: datetime = T,
) -> int:
    oid = repo.enqueue(
        conn,
        purpose,
        f"<b>{key}</b>",
        priority=priority,
        dedup_key=key,
        now=created,
        ttl=ttl,
        card=card,
        reply_markup={
            "inline_keyboard": [
                [{"text": "Ver oferta", "url": f"https://www.exito.com/{key}"}],
                [{"text": "Silenciar", "callback_data": "mute:L1:30"}],
            ]
        },
    )
    conn.execute("UPDATE discountz.outbox SET created_at = %s WHERE id = %s", (created, oid))
    return oid


def pending(conn: psycopg.Connection, now: datetime = T) -> list[int]:
    return [r.id for r in repo.discord_pending(conn, 15, now)]


def test_pending_takes_only_current_offers_by_priority(db: psycopg.Connection) -> None:
    low = enqueue(db, "baja", priority=5)
    high = enqueue(db, "alta", priority=1)
    digest = enqueue(db, "resumen", purpose="digest", priority=6)
    enqueue(db, "respuesta", purpose="reply")
    enqueue(db, "sistema", purpose="system")
    enqueue(db, "vencida", ttl=timedelta(minutes=1), created=T - timedelta(hours=1))
    enqueue(db, "futura", created=T + timedelta(minutes=5))
    assert pending(db) == [high, low, digest]
    repo.mark_discord(db, high, T)
    assert pending(db) == [low, digest]


def test_pending_ignores_the_telegram_status(db: psycopg.Connection) -> None:
    sent, failed = enqueue(db, "enviada"), enqueue(db, "fallida")
    repo.claim_outbox(db, 15, T)
    repo.mark_sent(db, sent, 1, T)
    db.execute(
        "UPDATE discountz.outbox SET status = 'failed', sending_since = NULL WHERE id = %s",
        (failed,),
    )
    assert pending(db) == [sent, failed]


def resp(status: int = 200) -> HttpResponse:
    return HttpResponse(status, URL, {}, b"{}", 1)


def run(
    conn: psycopg.Connection,
    *responses: HttpResponse,
    now: datetime = T,
    photos: object = None,
    monotonic: float = 0.0,
) -> tuple[int, FakeHttp]:
    http = FakeHttp({f"{URL}?wait=true": list(responses) or resp()})
    sent = deliver_discord(
        conn,
        DiscordWebhook(SecretStr(URL), http),
        now,
        sleep=lambda s: None,
        monotonic=lambda: monotonic,
        deadline=100.0,
        photos=photos,  # type: ignore[arg-type]
    )
    return sent, http


def contents(http: FakeHttp) -> list[object]:
    return [body["content"] for _, _, body in http.calls if body is not None]


def test_each_offer_goes_out_once_with_its_links(db: psycopg.Connection) -> None:
    enqueue(db, "uno")
    enqueue(db, "dos")
    sent, http = run(db)
    assert sent == 2
    assert contents(http) == [
        f"**{k}**\n[Ver oferta](<https://www.exito.com/{k}>)" for k in ("uno", "dos")
    ]
    assert run(db)[1].calls == []
    assert db.execute("SELECT DISTINCT status FROM discountz.outbox").fetchall() == [("pending",)]


def test_card_is_uploaded_as_an_image(db: psycopg.Connection) -> None:
    enqueue(db, "tarjeta", card=CARD)
    _, http = run(db)
    files = http.uploads[0][1]
    assert files is not None
    assert files["files[0]"][1].startswith(b"\x89PNG")


def test_rejected_message_is_marked_and_the_rest_goes_on(db: psycopg.Connection) -> None:
    enqueue(db, "mala")
    enqueue(db, "buena")
    sent, http = run(db, resp(400), resp())
    assert (sent, len(http.calls)) == (1, 2)
    assert pending(db) == []


@pytest.mark.parametrize("status", [401, 404, 429, 500])
def test_channel_failure_stops_and_keeps_the_queue(
    db: psycopg.Connection, status: int, caplog: pytest.LogCaptureFixture
) -> None:
    ids = [enqueue(db, "uno"), enqueue(db, "dos")]
    sent, http = run(db, resp(status))
    assert (sent, len(http.calls)) == (0, 1)
    assert pending(db) == ids
    assert ("discord_off" in caplog.text) == (status in (401, 404))
    assert "secreto" not in caplog.text


def test_pending_photo_waits_without_blocking_then_goes_out(db: psycopg.Connection) -> None:
    def broken(source: str, url: str) -> bytes | None:
        raise PhotoPending("network")

    card = enqueue(db, "sin foto", card=CARD)
    enqueue(db, "texto", priority=5)
    sent, http = run(db, photos=broken)
    assert (sent, http.uploads) == (1, [])
    assert pending(db) == [card]
    later = T + timedelta(minutes=9)
    sent, http = run(db, photos=broken, now=later)
    assert (sent, len(http.uploads)) == (1, 1)
    assert pending(db, later) == []


def test_no_time_left_sends_nothing(db: psycopg.Connection) -> None:
    oid = enqueue(db, "uno")
    assert run(db, monotonic=100.0)[1].calls == []
    assert pending(db) == [oid]


def test_long_digest_goes_in_parts_with_buttons_only_at_the_end(db: psycopg.Connection) -> None:
    line = f'• <a href="https://www.exito.com/{"x" * 150}">Producto</a>'
    oid = enqueue(db, "largo", purpose="digest")
    db.execute(
        "UPDATE discountz.outbox SET body_html = %s WHERE id = %s", ("\n".join([line] * 30), oid)
    )
    sent, http = run(db)
    parts = [str(c) for c in contents(http)]
    assert sent == 1
    assert len(parts) == 3
    assert ["Ver oferta" in p for p in parts] == [False, False, True]


def test_failure_halfway_never_repeats_the_first_part(db: psycopg.Connection) -> None:
    oid = enqueue(db, "largo", purpose="digest")
    db.execute(
        "UPDATE discountz.outbox SET body_html = %s WHERE id = %s",
        ("\n".join(["x" * 99] * 30), oid),
    )
    _, http = run(db, resp(), resp(500))
    assert len(http.calls) == 2
    assert pending(db) == []


def test_card_that_cannot_be_drawn_goes_as_text(db: psycopg.Connection) -> None:
    enqueue(db, "rota", card={**CARD, "kind": "desconocido"})
    enqueue(db, "buena", priority=5)
    sent, http = run(db)
    assert (sent, len(http.calls), http.uploads) == (2, 2, [])
