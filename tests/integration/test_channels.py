"""Paso del ciclo que lee los canales de Telegram (spec de canales §2, §4 y §5)."""

from __future__ import annotations

import logging
import random
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any

import psycopg
import pytest
from pydantic import SecretStr

from discountz.app.channels import ChannelsResult, due_channels, run_channels
from discountz.app.collect import SourceRun
from discountz.app.held import Slot, admit
from discountz.config import AppParams, Topics, load_params
from discountz.domain.community import ChannelPost
from discountz.domain.errors import ParseError
from discountz.domain.health import BreakerState, effective_state
from discountz.domain.interests import Interest, compile_interest
from discountz.domain.merit import MeritRules, compile_brand, compile_phrase
from discountz.domain.model import AlertKind
from discountz.domain.money import Currency, Money
from discountz.domain.topics import TOPIC_CODES
from discountz.domain.urls import SafeUrl
from discountz.infra import db as repo
from discountz.infra.http import FakeHttp, HttpResponse, PacedClient
from discountz.sources.base import ChannelPage, NoCredentials, SourceContext, SourceDescriptor
from discountz.sources.blocks import detect_block_common
from discountz.sources.registry import load_all
from tests.profiles import all_cards, spec_profile

pytestmark = pytest.mark.integration

T = datetime(2026, 10, 17, 15, 0, tzinfo=UTC)
CLOSED = BreakerState("closed", None, 0, 0, 0, 0)
PARAMS = load_params()
# La mecánica de los canales se prueba con todos los temas en tarjeta; el perfil, con el del
# spec (ADR 0013). Ninguna depende de los modos que David edite.
TOPICS = all_cards()
PROFILE = spec_profile()
# La regla de mérito (ADR 0023) con listas de juguete, sobre el perfil del spec.
FLOOR = MappingProxyType({Currency.USD: 1500, Currency.COP: 60_000})
MERIT = MeritRules(
    min_price=MappingProxyType(dict.fromkeys(TOPIC_CODES, FLOOR)),
    brands=(compile_brand(["Stanley"]), compile_brand(["Bosch"])),
    unusable=(compile_phrase("S&S"),),
    excluded=(compile_phrase("usado"),),
    brand_cards=2,
)
STRICT = replace(PROFILE, merit=MERIT)
TOOLS = ("herramientas",)
URL = "https://t.me/s/fake"


def deal(
    channel: str,
    post_id: int,
    *,
    title: str = "Set de 7 cuchillos de cocina",
    coupon: str | None = None,
    age: timedelta = timedelta(minutes=5),
    price: int = 1200,
    hashtags: tuple[str, ...] = ("cocina",),
) -> ChannelPost:
    return ChannelPost(
        channel=channel,
        post_id=post_id,
        published_at=T - age,
        title=title,
        price=Money(price, Currency.USD),
        coupon=coupon,
        store=None,
        hashtags=hashtags,
        image_url=None,
        link=SafeUrl.parse(f"https://t.me/x/{post_id}", frozenset({"t.me"})),
    )


@dataclass
class FakeChannel:
    """Canal falso: una petición por `fetch_posts` y páginas programadas."""

    code: str
    pages: list[ChannelPage | Exception]
    afters: list[int | None] = field(default_factory=list)
    channel: str = "fake"

    def __post_init__(self) -> None:
        real = load_all()[self.code].descriptor
        self.descriptor: SourceDescriptor = real

    def fetch_posts(self, ctx: SourceContext, after_id: int | None) -> ChannelPage:
        ctx.http.request("GET", URL)
        self.afters.append(after_id)
        item = self.pages[min(len(self.afters) - 1, len(self.pages) - 1)]
        if isinstance(item, Exception):
            raise item
        return item

    def detect_block(self, resp: HttpResponse) -> None:
        return detect_block_common(resp)  # type: ignore[return-value]


def run_for(fake: FakeChannel, breaker: BreakerState = CLOSED) -> SourceRun:
    budget = PARAMS.budgets[fake.code]
    paced = PacedClient(
        FakeHttp({URL: HttpResponse(200, URL, {}, b"ok", 0)}),
        budget,
        lambda s: None,
        lambda: 0.0,
        random.Random(1),
        fake.detect_block,
        source=fake.code,
    )
    return SourceRun(fake, paced, budget, breaker, deque())  # type: ignore[arg-type]


def run(
    conn: psycopg.Connection,
    *fakes: FakeChannel,
    now: datetime = T,
    topics: Topics = TOPICS,
    interests: tuple[Interest, ...] = (),
    params: AppParams = PARAMS,
) -> ChannelsResult:
    runs = [run_for(f) for f in fakes]
    return run_channels(conn, runs, now, params, topics, random.Random(1), 1e9, interests=interests)


def page(
    *posts: ChannelPost, max_id: int | None = None, more: bool = False, unparsed: int = 0
) -> ChannelPage:
    top = max_id if max_id is not None else max((p.post_id for p in posts), default=None)
    return ChannelPage(tuple(posts), top, more, unparsed, unparsed)


def outbox(conn: psycopg.Connection) -> list[tuple[str, str | None, str]]:
    rows = conn.execute(
        "SELECT dedup_key, topic, card->>'kind' FROM discountz.outbox ORDER BY id"
    ).fetchall()
    return [(r[0], r[1], r[2]) for r in rows]


def test_first_read_saves_cursor_without_sending(db: psycopg.Connection) -> None:
    fake = FakeChannel("tg_cajitatech", [page(*(deal("tg_cajitatech", i) for i in range(1, 6)))])
    result = run(db, fake)
    assert outbox(db) == []
    assert repo.get_channel_cursor(db, "tg_cajitatech") == repo.ChannelCursor(5, T)
    assert fake.afters == [None]
    assert result.requests == 1 and result.sent == 0


def test_new_posts_are_queued_in_their_topic(db: psycopg.Connection) -> None:
    repo.save_channel_cursor(db, "tg_cajitatech", 100, T - timedelta(hours=1))
    fake = FakeChannel(
        "tg_cajitatech",
        [page(deal("tg_cajitatech", 101), deal("tg_cajitatech", 102, title="Teclado mecánico"))],
    )
    result = run(db, fake)
    assert outbox(db) == [
        ("canal:tg_cajitatech:101", "hogar", "community_deal"),
        ("canal:tg_cajitatech:102", "tecnologia", "community_deal"),
    ]
    assert fake.afters == [100]
    assert repo.get_channel_cursor(db, "tg_cajitatech") == repo.ChannelCursor(102, T)
    assert result.sent == 2
    row = db.execute(
        "SELECT priority, reply_markup IS NOT NULL FROM discountz.outbox LIMIT 1"
    ).fetchone()
    assert row == (9, True)


def test_new_posts_go_out_with_the_resolved_link(db: psycopg.Connection) -> None:
    repo.save_channel_cursor(db, "tg_clubgratis", 100, T - timedelta(hours=1))
    store = SafeUrl.parse("https://www.amazon.com/dp/B0FT9S8KLR", frozenset({"www.amazon.com"}))
    seen: list[str] = []

    def resolve(link: SafeUrl) -> SafeUrl:
        seen.append(str(link))
        return store

    fake = FakeChannel("tg_clubgratis", [page(deal("tg_clubgratis", 101))])
    run_channels(db, [run_for(fake)], T, PARAMS, TOPICS, random.Random(1), 1e9, resolve=resolve)
    row = db.execute("SELECT card->>'url', reply_markup::text FROM discountz.outbox").fetchone()
    assert row is not None
    assert row[0] == str(store)
    assert str(store) in row[1]
    assert seen == ["https://t.me/x/101"]


def test_first_read_does_not_resolve_links(db: psycopg.Connection) -> None:
    seen: list[SafeUrl] = []

    def resolve(link: SafeUrl) -> SafeUrl:
        seen.append(link)
        return link

    fake = FakeChannel("tg_clubgratis", [page(deal("tg_clubgratis", 1))])
    run_channels(db, [run_for(fake)], T, PARAMS, TOPICS, random.Random(1), 1e9, resolve=resolve)
    assert seen == []


def test_pages_follow_after_until_three(db: psycopg.Connection) -> None:
    repo.save_channel_cursor(db, "tg_cajitatech", 100, T - timedelta(hours=1))
    pages: list[ChannelPage | Exception] = [
        page(deal("tg_cajitatech", 100 + i * 20), more=True) for i in range(1, 5)
    ]
    fake = FakeChannel("tg_cajitatech", pages)
    run(db, fake)
    assert fake.afters == [100, 120, 140]
    assert repo.get_channel_cursor(db, "tg_cajitatech") == repo.ChannelCursor(160, T)


def test_old_posts_are_marked_read_not_sent(db: psycopg.Connection) -> None:
    repo.save_channel_cursor(db, "tg_cajitatech", 100, T - timedelta(hours=1))
    fake = FakeChannel("tg_cajitatech", [page(deal("tg_cajitatech", 101, age=timedelta(hours=7)))])
    result = run(db, fake)
    assert outbox(db) == []
    assert repo.get_channel_cursor(db, "tg_cajitatech") == repo.ChannelCursor(101, T)
    assert result.skipped == 1


def test_stale_cursor_reads_the_latest_page(db: psycopg.Connection) -> None:
    """Una página que no se puede leer dejó a DescuentosTech pidiéndola un mes y medio: tras 6 h
    sin una lectura buena se lee lo último, que es lo único que todavía se enviaría."""
    repo.save_channel_cursor(db, "tg_cajitatech", 100, T - timedelta(hours=7))
    latest = page(
        deal("tg_cajitatech", 90, title="Ya leída"),
        deal("tg_cajitatech", 480, title="Batidora de pedestal", age=timedelta(hours=8)),
        deal("tg_cajitatech", 500),
        more=True,
    )
    fake = FakeChannel("tg_cajitatech", [latest])
    run(db, fake)
    assert fake.afters == [None]
    assert [k for k, _, _ in outbox(db)] == ["canal:tg_cajitatech:500"]
    assert repo.get_channel_cursor(db, "tg_cajitatech") == repo.ChannelCursor(500, T)


def test_recent_cursor_keeps_reading_after_it(db: psycopg.Connection) -> None:
    repo.save_channel_cursor(db, "tg_cajitatech", 100, T - timedelta(hours=6))
    fake = FakeChannel("tg_cajitatech", [page(deal("tg_cajitatech", 101))])
    run(db, fake)
    assert fake.afters == [100]


def test_cross_channel_duplicate_sent_once(db: psycopg.Connection) -> None:
    repo.save_channel_cursor(db, "tg_clubgratis", 59500, T - timedelta(hours=1))
    repo.save_channel_cursor(db, "tg_cajitatech", 88160, T - timedelta(hours=1))
    club = FakeChannel(
        "tg_clubgratis", [page(deal("tg_clubgratis", 59510, title="TV OLED", coupon="TVZE10"))]
    )
    caj = FakeChannel(
        "tg_cajitatech", [page(deal("tg_cajitatech", 88168, title="Televisor", coupon="tvze10"))]
    )
    result = run(db, club, caj)
    assert [k for k, _, _ in outbox(db)] == ["canal:tg_clubgratis:59510"]
    dup = db.execute(
        "SELECT duplicate_of FROM discountz.channel_post WHERE channel = 'tg_cajitatech'"
    ).fetchone()
    assert dup == ("tg_clubgratis:59510",)
    assert result.duplicates == 1


def test_replayed_page_does_not_resend(db: psycopg.Connection) -> None:
    repo.save_channel_cursor(db, "tg_cajitatech", 100, T - timedelta(hours=1))
    pages: list[ChannelPage | Exception] = [page(deal("tg_cajitatech", 101))]
    run(db, FakeChannel("tg_cajitatech", pages))
    db.execute("UPDATE discountz.channel_cursor SET last_id = 100")
    run(db, FakeChannel("tg_cajitatech", pages), now=T + timedelta(minutes=10))
    assert len(outbox(db)) == 1


def test_read_without_candidates_does_not_look_for_repeats(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cada ~2 min se releían los posts de 24 h aunque no llegara ninguno (egress, 2026-11-21);
    lo que la regla de mérito descarta tampoco los necesita."""
    code = "tg_cajitatech"
    repo.save_channel_cursor(db, code, 100, T - timedelta(hours=1))
    calls: list[int] = []
    real = repo.similar_channel_posts

    def counted(
        conn: psycopg.Connection, currency: str, price_minor: int, since: datetime
    ) -> list[repo.RecentPost]:
        calls.append(price_minor)
        return real(conn, currency, price_minor, since)

    monkeypatch.setattr(repo, "similar_channel_posts", counted)
    generic = deal(code, 101, title="Taladro percutor 20V", price=2000, hashtags=TOOLS)
    run(db, FakeChannel(code, [page()]), topics=STRICT)
    run(db, FakeChannel(code, [page(generic)]), topics=STRICT)
    assert calls == []
    known = deal(code, 102, title="Taladro Bosch 20V", price=5000, hashtags=TOOLS)
    run(db, FakeChannel(code, [page(known)]), topics=STRICT)
    assert calls == [5000]


def test_failure_mid_page_keeps_cursor(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.save_channel_cursor(db, "tg_cajitatech", 100, T - timedelta(hours=1))
    real = repo.enqueue
    calls = {"n": 0}

    def flaky(*args: object, **kw: object) -> int:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("falla simulada")
        return real(*args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(repo, "enqueue", flaky)
    fake = FakeChannel(
        "tg_cajitatech",
        [page(deal("tg_cajitatech", 101), deal("tg_cajitatech", 102, title="Teclado mecánico"))],
    )
    run(db, fake)
    assert outbox(db) == []
    assert repo.get_channel_cursor(db, "tg_cajitatech") == repo.ChannelCursor(
        100, T - timedelta(hours=1)
    )
    assert db.execute("SELECT count(*) FROM discountz.channel_post").fetchone() == (0,)


def test_parse_error_opens_breaker_after_threshold(db: psycopg.Connection) -> None:
    repo.save_channel_cursor(db, "tg_cajitatech", 100, T - timedelta(hours=1))
    breaker = CLOSED
    now = T
    for _ in range(3):
        r = run_for(FakeChannel("tg_cajitatech", [ParseError("format")]), breaker)
        run_channels(db, [r], now, PARAMS, TOPICS, random.Random(1), 1e9)
        assert r.failed
        breaker = r.breaker
        now += timedelta(minutes=10)
    assert effective_state(breaker, now) == "open"
    due = due_channels(
        db, load_all(), PARAMS.budgets, {"tg_cajitatech": breaker}, now, PARAMS.channel_interval
    )
    assert "tg_cajitatech" not in due


def test_channel_due_every_three_minutes(db: psycopg.Connection) -> None:
    def due(now: datetime) -> Sequence[str]:
        return due_channels(db, load_all(), PARAMS.budgets, {}, now, PARAMS.channel_interval)

    assert set(due(T)) == {
        "tg_descuentostech",
        "tg_clubgratis",
        "tg_cajitatech",
        "tg_descuentoshome",
        "tg_ofertu",
        "dealnews",
        "slickdeals_amazon",
        "ninetofivetoys",
        "woot",
    }
    repo.save_channel_cursor(db, "tg_cajitatech", 100, T)
    assert "tg_cajitatech" not in due(T + timedelta(minutes=2))
    assert "tg_cajitatech" in due(T + timedelta(minutes=3))
    # DealNews sigue a su ritmo: su presupuesto pide 10 min entre lecturas.
    repo.save_channel_cursor(db, "dealnews", 0, T)
    assert "dealnews" not in due(T + timedelta(minutes=5))
    assert "dealnews" in due(T + timedelta(minutes=10))
    # Un canal apagado con /fuente off no tiene presupuesto en la entrada del plan.
    budgets = {k: v for k, v in PARAMS.budgets.items() if k != "tg_clubgratis"}
    assert "tg_clubgratis" not in due_channels(
        db, load_all(), budgets, {}, T, PARAMS.channel_interval
    )


def test_channel_read_times_brings_every_cursor(db: psycopg.Connection) -> None:
    repo.save_channel_cursor(db, "tg_cajitatech", 100, T)
    repo.save_channel_cursor(db, "woot", 7, T + timedelta(minutes=5))
    read = {"tg_cajitatech": T, "woot": T + timedelta(minutes=5)}
    assert repo.channel_read_times(db) == read


def test_due_channels_asks_the_database_once(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = []
    execute = db.execute

    def spy(*args: Any, **kwargs: Any) -> Any:
        asked.append(args[0])
        return execute(*args, **kwargs)

    monkeypatch.setattr(db, "execute", spy)
    due = due_channels(db, load_all(), PARAMS.budgets, {}, T, PARAMS.channel_interval)
    assert (len(due), len(asked)) == (9, 1)


def test_unparsed_streak_across_reads_is_parse_error(db: psycopg.Connection) -> None:
    """Formato roto a ritmo normal: una publicación con precio y sin oferta por lectura."""
    repo.save_channel_cursor(db, "tg_cajitatech", 100, T - timedelta(hours=1))
    now = T
    results = []
    for i in range(1, 6):
        r = run_for(FakeChannel("tg_cajitatech", [page(max_id=100 + i, unparsed=1)]))
        run_channels(db, [r], now, PARAMS, TOPICS, random.Random(1), 1e9)
        results.append((r.failed, r.counters.parse_errors))
        now += timedelta(minutes=10)
    assert results == [(False, 0)] * 4 + [(True, 1)]
    cursor = repo.get_channel_cursor(db, "tg_cajitatech")
    assert cursor is not None and cursor.last_id == 105
    # Una oferta que sí se lee reinicia la racha.
    r = run_for(FakeChannel("tg_cajitatech", [page(deal("tg_cajitatech", 106))]))
    run_channels(db, [r], now, PARAMS, TOPICS, random.Random(1), 1e9)
    assert not r.failed
    cursor = repo.get_channel_cursor(db, "tg_cajitatech")
    assert cursor is not None and cursor.unparsed_streak == 0


def test_failing_channel_does_not_stop_the_others(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.save_channel_cursor(db, "tg_clubgratis", 59500, T - timedelta(hours=1))
    repo.save_channel_cursor(db, "tg_cajitatech", 100, T - timedelta(hours=1))
    real = repo.insert_channel_post

    def boom(conn: psycopg.Connection, code: str, *args: object, **kw: object) -> bool:
        if code == "tg_clubgratis":
            raise RuntimeError("falla simulada")
        return real(conn, code, *args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(repo, "insert_channel_post", boom)
    club = run_for(FakeChannel("tg_clubgratis", [page(deal("tg_clubgratis", 59501))]))
    caj = run_for(FakeChannel("tg_cajitatech", [page(deal("tg_cajitatech", 101))]))
    result = run_channels(db, [club, caj], T, PARAMS, TOPICS, random.Random(1), 1e9)
    assert club.failed and not caj.failed
    assert [k for k, _, _ in outbox(db)] == ["canal:tg_cajitatech:101"]
    assert result.sent == 1


# ───────────── Tope de tarjetas por canal al día (ADR 0012)


def test_past_the_daily_cap_the_deal_waits_for_the_digest(db: psycopg.Connection) -> None:
    code = "tg_cajitatech"
    repo.save_channel_cursor(db, code, 100, T - timedelta(hours=1))
    titles = [
        "Teclado mecánico",
        "Mouse inalámbrico",
        "Monitor gamer",
        "Audífonos Bluetooth",
        "Parlante portátil",
        "Disco SSD",
        "Cargador USB-C",
        "Cámara web",
        "Silla ergonómica",
    ]
    capped = replace(PARAMS, daily_cards=len(titles) - 1)
    posts = [deal(code, 101 + i, title=t) for i, t in enumerate(titles)]
    result = run(db, FakeChannel(code, [page(*posts)]), params=capped)
    assert (result.sent, result.held) == (capped.daily_cards, 1)
    assert len(outbox(db)) == capped.daily_cards
    held = db.execute("SELECT line FROM discountz.offer_log WHERE NOT carded").fetchone()
    assert held is not None and titles[-1] in held[0]
    # Retenida, sigue siendo la original: la misma oferta en otro canal no sale en tarjeta.
    repo.save_channel_cursor(db, "tg_clubgratis", 59500, T - timedelta(hours=1))
    same = FakeChannel("tg_clubgratis", [page(deal("tg_clubgratis", 59501, title=titles[-1]))])
    assert run(db, same).duplicates == 1


# ───────────── Regla de mérito, marcas y repetidas (ADR 0023)


def test_deal_without_merit_is_seen_but_never_sent(
    db: psycopg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    code = "tg_descuentostech"
    repo.save_channel_cursor(db, code, 100, T - timedelta(hours=1))
    titles = {
        101: ("Taladro Bosch 20V", 1500),
        102: ("Taladro Bosch 12V", 1499),  # cheap
        103: ("Taladro percutor 20V", 5000),  # no_brand
        104: ("Taladro Bosch 18V usado", 5000),  # excluded
        105: ("Taladro Bosch 18V w/ S&S", 5000),  # unusable
    }
    posts = [deal(code, i, title=t, price=p, hashtags=TOOLS) for i, (t, p) in titles.items()]
    posts.append(deal(code, 106, title="Silla Bosch", price=5000, hashtags=("hogar",)))  # topic_off
    with caplog.at_level(logging.INFO, logger="discountz"):
        result = run(db, FakeChannel(code, [page(*posts)]), topics=STRICT)
    assert [k for k, _, _ in outbox(db)] == [f"canal:{code}:101"]
    assert (result.sent, result.skipped) == (1, 5)
    marked = db.execute(
        "SELECT post_id FROM discountz.channel_post WHERE baseline ORDER BY post_id"
    ).fetchall()
    assert marked == [(102,), (103,), (104,), (105,), (106,)]
    # Tampoco esperan el resumen de la noche.
    assert db.execute("SELECT count(*) FROM discountz.offer_log").fetchone() == (1,)
    for reason in ("cheap", "no_brand", "excluded", "unusable", "topic_off"):
        assert f"channel_filtered source={code} count=1 code={reason}" in caplog.text


def test_filtered_deal_is_not_recounted_nor_an_original(db: psycopg.Connection) -> None:
    """No se recuenta en cada lectura de un feed sin orden ni tapa la misma oferta en otro canal."""
    code = "slickdeals_amazon"
    repo.save_channel_cursor(db, code, 1, T - timedelta(minutes=10))
    drill = page(deal(code, 400, title="Taladro 20V", price=5000, hashtags=TOOLS))
    assert run(db, FakeChannel(code, [drill]), topics=STRICT).skipped == 1
    assert repo.channel_post_ids(db, code, [400]) == {400}
    later = T + timedelta(minutes=30)
    assert run(db, FakeChannel(code, [drill]), topics=STRICT, now=later).skipped == 0
    repo.save_channel_cursor(db, "tg_descuentoshome", 100, T - timedelta(hours=1))
    same = deal("tg_descuentoshome", 101, title="Taladro 20V", price=5000, hashtags=TOOLS)
    # Sin la regla (perfil de las pruebas), la segunda sale: la primera no era original.
    assert run(db, FakeChannel("tg_descuentoshome", [page(same)]), now=later).sent == 1


def test_third_deal_of_a_brand_waits_for_another_day(db: psycopg.Connection) -> None:
    """Diez vasos Stanley el mismo día no dicen más que dos."""
    code = "tg_descuentostech"
    repo.save_channel_cursor(db, code, 100, T - timedelta(hours=1))
    titles = ["Taladro percutor", "Sierra circular", "Pulidora angular"]
    posts = [
        deal(code, 101 + i, title=f"{t} Stanley", price=5000, hashtags=TOOLS)
        for i, t in enumerate(titles)
    ]
    bosch = deal(code, 104, title="Lijadora Bosch", price=5000, hashtags=TOOLS)
    result = run(db, FakeChannel(code, [page(*posts, bosch)]), topics=STRICT)
    assert [k for k, _, _ in outbox(db)] == [f"canal:{code}:{i}" for i in (101, 102, 104)]
    assert (result.sent, result.skipped) == (3, 1)
    tomorrow = T + timedelta(hours=24, minutes=1)
    router = deal(code, 105, title="Ruteadora Stanley", price=5000, hashtags=TOOLS)
    fake = FakeChannel(code, [page(replace(router, published_at=tomorrow))])
    assert run(db, fake, topics=STRICT, now=tomorrow).sent == 1


@pytest.mark.parametrize(("price", "sent"), [(5000, 0), (4750, 1), (7000, 1)])
def test_deal_of_the_week_comes_back_only_if_it_is_news(
    db: psycopg.Connection, price: int, sent: int
) -> None:
    """La misma a los 3 días no sale; 5 % más barata sí, y 40 % más cara es otro modelo."""
    code = "tg_descuentostech"
    repo.save_channel_cursor(db, code, 100, T - timedelta(hours=1))
    first = deal(code, 101, title="Taladro Bosch GSB 13 RE", price=5000, hashtags=TOOLS)
    run(db, FakeChannel(code, [page(first)]), topics=STRICT)
    later = T + timedelta(days=3)
    again = replace(first, post_id=102, published_at=later, price=Money(price, Currency.USD))
    result = run(db, FakeChannel(code, [page(again)]), topics=STRICT, now=later)
    assert (result.sent, result.duplicates) == (sent, 1 - sent)


def test_post_in_a_non_card_topic_is_marked_without_sending(db: psycopg.Connection) -> None:
    """Hogar solo llega por interés (ADR 0013): la silla queda vista, sin enviarse."""
    code = "tg_descuentoshome"
    repo.save_channel_cursor(db, code, 100, T - timedelta(hours=1))
    chair = deal(code, 101, title="Silla de comedor tapizada", hashtags=("hogar",))
    result = run(db, FakeChannel(code, [page(chair)]), topics=PROFILE)
    assert outbox(db) == []
    assert (result.sent, result.skipped) == (0, 1)
    row = db.execute(
        "SELECT topic, baseline FROM discountz.channel_post WHERE channel = %s AND post_id = 101",
        (code,),
    ).fetchone()
    assert row == ("hogar", True)


def test_post_in_a_card_topic_is_still_sent(db: psycopg.Connection) -> None:
    code = "tg_descuentoshome"
    repo.save_channel_cursor(db, code, 100, T - timedelta(hours=1))
    drill = deal(code, 101, title="Taladro percutor inalámbrico 20V", hashtags=("herramientas",))
    result = run(db, FakeChannel(code, [page(drill)]), topics=PROFILE)
    assert outbox(db) == [(f"canal:{code}:101", "ferreteria", "community_deal")]
    assert result.sent == 1


DESK = compile_interest("Escritorio", "hogar", ["escritorio", "standing desk"])
METER = compile_interest("Multímetro", "ferreteria", ["multimetro", "multimeter"])


def test_interest_post_in_a_non_card_topic_is_sent(db: psycopg.Connection) -> None:
    """Hogar va solo por interés: el escritorio sale en tarjeta con «🎯 Escritorio»."""
    code = "tg_descuentoshome"
    repo.save_channel_cursor(db, code, 100, T - timedelta(hours=1))
    desk = deal(code, 101, title="Escritorio elevable eléctrico", hashtags=("hogar",))
    chair = deal(code, 102, title="Silla de comedor tapizada", hashtags=("hogar",))
    result = run(db, FakeChannel(code, [page(desk, chair)]), topics=PROFILE, interests=(DESK,))
    assert outbox(db) == [(f"canal:{code}:101", "hogar", "community_deal")]
    assert (result.sent, result.skipped) == (1, 1)
    row = db.execute("SELECT body_html, card->>'interest' FROM discountz.outbox").fetchone()
    assert row is not None
    assert "🎯 Escritorio" in row[0] and row[1] == "Escritorio"
    logged = db.execute("SELECT interest FROM discountz.offer_log").fetchall()
    assert logged == [("Escritorio",)]


def test_interest_skips_every_rule_except_what_cannot_be_bought(db: psycopg.Connection) -> None:
    """Barato, sin marca, excluido o tercero de su marca: un interés sale igual."""
    code = "tg_descuentostech"
    repo.save_channel_cursor(db, code, 100, T - timedelta(hours=1))
    stanley = [
        deal(code, 101 + i, title=f"{t} Stanley", price=5000, hashtags=TOOLS)
        for i, t in enumerate(["Taladro percutor", "Sierra circular"])
    ]
    meters = [
        deal(code, 103, title="AstroAI Digital Multimeter", price=900),
        deal(code, 104, title="Multímetro Stanley usado", price=4000),
        deal(code, 105, title="Multimeter 6000 Counts w/ S&S", price=4000),
    ]
    page_ = page(*stanley, *meters)
    result = run(db, FakeChannel(code, [page_]), topics=STRICT, interests=(METER,))
    assert [k for k, _, _ in outbox(db)] == [f"canal:{code}:{i}" for i in (101, 102, 103, 104)]
    assert (result.sent, result.skipped) == (4, 1)


def test_duplicate_interest_post_is_not_resent(db: psycopg.Connection) -> None:
    """La misma oferta en otro canal sigue siendo un duplicado aunque coincida con un interés."""
    repo.save_channel_cursor(db, "tg_clubgratis", 59500, T - timedelta(hours=1))
    repo.save_channel_cursor(db, "tg_cajitatech", 88160, T - timedelta(hours=1))
    title, tags = "Escritorio elevable", ("hogar",)
    club = deal("tg_clubgratis", 59510, title=title, coupon="DESK10", hashtags=tags)
    caj = deal("tg_cajitatech", 88168, title=title, coupon="desk10", hashtags=tags)
    fakes = FakeChannel("tg_clubgratis", [page(club)]), FakeChannel("tg_cajitatech", [page(caj)])
    result = run(db, *fakes, topics=PROFILE, interests=(DESK,))
    assert [k for k, _, _ in outbox(db)] == ["canal:tg_clubgratis:59510"]
    assert (result.sent, result.duplicates) == (1, 1)


def fill_interest_cap(conn: psycopg.Connection, name: str, topic: str) -> None:
    """Las 3 tarjetas del día del interés ya salieron de otra fuente."""
    for i in range(3):
        slot = Slot("exito", topic, AlertKind.CATALOG_DROP, 1000 + 100 * i, name)
        admit(conn, slot, T, PARAMS.daily_cards, "• x")


def test_full_interest_cap_leaves_a_card_topic_post_to_the_source_cap(
    db: psycopg.Connection,
) -> None:
    """Ferretería va en tarjeta: el multímetro sale aunque su interés ya gastó el tope."""
    code = "tg_descuentostech"
    repo.save_channel_cursor(db, code, 100, T - timedelta(hours=1))
    fill_interest_cap(db, "Multímetro", "ferreteria")
    meter = deal(code, 101, title="Multímetro digital UNI-T", hashtags=("herramientas",))
    result = run(db, FakeChannel(code, [page(meter)]), topics=PROFILE, interests=(METER,))
    assert outbox(db) == [(f"canal:{code}:101", "ferreteria", "community_deal")]
    assert result.sent == 1
    last = "SELECT source, interest FROM discountz.offer_log ORDER BY id DESC"
    assert db.execute(last).fetchone() == (code, None)  # cuenta para el tope del canal


def test_full_interest_cap_holds_a_post_only_the_interest_brings(db: psycopg.Connection) -> None:
    """Hogar va solo por interés: sin cupo en el interés, el escritorio espera al resumen."""
    code = "tg_descuentoshome"
    repo.save_channel_cursor(db, code, 100, T - timedelta(hours=1))
    fill_interest_cap(db, "Escritorio", "hogar")
    desk = deal(code, 101, title="Escritorio elevable eléctrico", hashtags=("hogar",))
    result = run(db, FakeChannel(code, [page(desk)]), topics=PROFILE, interests=(DESK,))
    assert (result.sent, result.held) == (0, 1)


def test_full_interest_cap_holds_a_post_without_merit(db: psycopg.Connection) -> None:
    """A US$9 solo la saca el interés: sin cupo en él, espera al resumen."""
    code = "tg_descuentostech"
    repo.save_channel_cursor(db, code, 100, T - timedelta(hours=1))
    fill_interest_cap(db, "Multímetro", "ferreteria")
    meter = deal(code, 101, title="AstroAI Digital Multimeter", price=900, hashtags=TOOLS)
    result = run(db, FakeChannel(code, [page(meter)]), topics=STRICT, interests=(METER,))
    assert (result.sent, result.held) == (0, 1)


# ───────────── Feeds sin orden de ids (DealNews y Slickdeals Amazon)


def test_unordered_first_read_marks_deals_without_sending(db: psycopg.Connection) -> None:
    keyboard = deal("dealnews", 300, title="Teclado mecánico")
    fake = FakeChannel("dealnews", [page(deal("dealnews", 100), keyboard)])
    result = run(db, fake)
    assert outbox(db) == []
    assert fake.afters == [None]
    assert repo.get_channel_cursor(db, "dealnews") == repo.ChannelCursor(300, T)
    assert repo.channel_post_ids(db, "dealnews", [100, 300]) == {100, 300}
    assert (result.sent, result.duplicates, result.skipped) == (0, 0, 0)


def test_unordered_first_read_of_an_empty_feed_sets_no_baseline(db: psycopg.Connection) -> None:
    run(db, FakeChannel("dealnews", [page()]))
    assert repo.get_channel_cursor(db, "dealnews") is None


def test_unordered_later_read_sends_new_deals_oldest_first(db: psycopg.Connection) -> None:
    repo.save_channel_cursor(db, "dealnews", 1, T - timedelta(minutes=10))
    older = deal("dealnews", 300, title="Teclado mecánico", age=timedelta(minutes=50))
    result = run(db, FakeChannel("dealnews", [page(deal("dealnews", 100), older)]))
    assert [k for k, _, _ in outbox(db)] == ["canal:dealnews:300", "canal:dealnews:100"]
    assert repo.get_channel_cursor(db, "dealnews") == repo.ChannelCursor(300, T)
    assert result.sent == 2


def test_unordered_reread_sends_only_unseen_ids(db: psycopg.Connection) -> None:
    keyboard = deal("dealnews", 300, title="Teclado mecánico")
    run(db, FakeChannel("dealnews", [page(keyboard)]))
    lower = deal("dealnews", 250, title="Monitor gamer", age=timedelta(minutes=2))
    fake = FakeChannel("dealnews", [page(keyboard, lower)])
    result = run(db, fake, now=T + timedelta(minutes=10))
    assert [k for k, _, _ in outbox(db)] == ["canal:dealnews:250"]
    assert fake.afters == [None]
    assert (result.sent, result.duplicates, result.skipped) == (1, 0, 0)


def test_unordered_marked_deal_is_not_an_original_for_duplicates(db: psycopg.Connection) -> None:
    run(db, FakeChannel("dealnews", [page(deal("dealnews", 500, title="OLED TV", coupon="X1"))]))
    repo.save_channel_cursor(db, "tg_cajitatech", 88160, T - timedelta(hours=1))
    telegram = FakeChannel("tg_cajitatech", [page(deal("tg_cajitatech", 88168, coupon="x1"))])
    result = run(db, telegram, now=T + timedelta(minutes=10))
    assert (result.sent, result.duplicates) == (1, 0)  # nadie vio la de DealNews
    assert [k for k, _, _ in outbox(db)] == ["canal:tg_cajitatech:88168"]


def test_unordered_old_posts_and_page_skips_are_not_counted(db: psycopg.Connection) -> None:
    code = "slickdeals_amazon"
    repo.save_channel_cursor(db, code, 1, T - timedelta(minutes=10))
    stale = ChannelPage((deal(code, 400, age=timedelta(hours=7)),), 400, False, skipped=4)
    result = run(db, FakeChannel(code, [stale]))
    assert outbox(db) == []
    assert (result.sent, result.skipped) == (0, 0)  # se repiten en cada lectura del feed
    assert repo.get_channel_cursor(db, code) == repo.ChannelCursor(400, T)


def test_dealnews_sends_an_old_deal_it_features_again(db: psycopg.Connection) -> None:
    """DealNews vuelve a subir ofertas vigentes con su `pubDate` original (hasta 3 meses)."""
    repo.save_channel_cursor(db, "dealnews", 1, T - timedelta(minutes=10))
    again = deal("dealnews", 400, title="Teclado mecánico", age=timedelta(days=86))
    result = run(db, FakeChannel("dealnews", [page(again)]))
    assert [k for k, _, _ in outbox(db)] == ["canal:dealnews:400"]
    assert result.sent == 1


def test_dealnews_first_read_marks_old_deals_too(db: psycopg.Connection) -> None:
    old = deal("dealnews", 400, title="Teclado mecánico", age=timedelta(days=86))
    fake = FakeChannel("dealnews", [page(deal("dealnews", 500), old)])
    run(db, fake)
    run(db, fake, now=T + timedelta(minutes=10))
    assert outbox(db) == []
    assert repo.channel_post_ids(db, "dealnews", [400, 500]) == {400, 500}


def test_unordered_duplicate_is_not_recounted_on_reread(db: psycopg.Connection) -> None:
    repo.save_channel_cursor(db, "tg_cajitatech", 88160, T - timedelta(hours=1))
    repo.save_channel_cursor(db, "dealnews", 1, T - timedelta(minutes=10))
    run(db, FakeChannel("tg_cajitatech", [page(deal("tg_cajitatech", 88168, coupon="TVZE10"))]))
    same = page(deal("dealnews", 500, title="OLED TV", coupon="tvze10"))
    assert run(db, FakeChannel("dealnews", [same])).duplicates == 1
    again = run(db, FakeChannel("dealnews", [same]), now=T + timedelta(minutes=10))
    assert (again.sent, again.duplicates) == (0, 0)
    assert [k for k, _, _ in outbox(db)] == ["canal:tg_cajitatech:88168"]


def test_unordered_feed_without_deals_is_a_format_error(db: psycopg.Connection) -> None:
    repo.save_channel_cursor(db, "dealnews", 1, T - timedelta(minutes=10))
    r = run_for(FakeChannel("dealnews", [page(max_id=400, unparsed=39)]))
    run_channels(db, [r], T, PARAMS, TOPICS, random.Random(1), 1e9)
    assert r.failed and r.counters.parse_errors == 1
    cursor = repo.get_channel_cursor(db, "dealnews")
    assert cursor is not None and cursor.unparsed_streak == 39


def test_unordered_first_read_without_deals_sets_no_baseline(db: psycopg.Connection) -> None:
    """Con el formato roto en la primera lectura, la siguiente sana sigue siendo la primera."""
    r = run_for(FakeChannel("dealnews", [page(max_id=400, unparsed=39)]))
    run_channels(db, [r], T, PARAMS, TOPICS, random.Random(1), 1e9)
    assert r.failed and repo.get_channel_cursor(db, "dealnews") is None
    run(db, FakeChannel("dealnews", [page(deal("dealnews", 400))]), now=T + timedelta(hours=1))
    assert outbox(db) == []
    assert repo.channel_post_ids(db, "dealnews", [400]) == {400}


def test_channel_waits_for_its_budget_interval(db: psycopg.Connection) -> None:
    def due(now: datetime) -> set[str]:
        feeds = {"dealnews", "slickdeals_amazon", "woot"}
        return feeds & set(
            due_channels(db, load_all(), PARAMS.budgets, {}, now, PARAMS.channel_interval)
        )

    for code in ("dealnews", "slickdeals_amazon", "woot"):
        repo.save_channel_cursor(db, code, 1, T)
    assert due(T + timedelta(minutes=10)) == {"dealnews"}  # Slickdeals: cada 30 min
    assert due(T + timedelta(minutes=15)) == {"dealnews", "woot"}  # Woot: cada 15 min
    assert due(T + timedelta(minutes=30)) == {"dealnews", "slickdeals_amazon", "woot"}


@dataclass
class _KeyedChannel(FakeChannel):
    """Canal que, como Woot, pide su clave a las credenciales del ciclo."""

    keys: list[str] = field(default_factory=list)

    def fetch_posts(self, ctx: SourceContext, after_id: int | None) -> ChannelPage:
        self.keys.append(ctx.credentials.bearer("woot").get_secret_value())
        return super().fetch_posts(ctx, after_id)


class _WootKey(NoCredentials):
    def bearer(self, provider: str) -> SecretStr:
        return SecretStr(f"clave-{provider}")


def test_channels_receive_the_cycle_credentials(db: psycopg.Connection) -> None:
    fake = _KeyedChannel("woot", [page(deal("woot", 1))])
    run_channels(
        db, [run_for(fake)], T, PARAMS, TOPICS, random.Random(1), 1e9, credentials=_WootKey()
    )
    assert fake.keys == ["clave-woot"]
