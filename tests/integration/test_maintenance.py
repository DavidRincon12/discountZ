"""Mantenimiento diario, canarios y resumen diario contra Postgres real (Task 20)."""

from __future__ import annotations

import random
from collections import deque
from dataclasses import replace
from datetime import date, timedelta

import psycopg
import pytest

from discountz.app import cycle
from discountz.app.collect import Collector, SourceRun
from discountz.app.crawl import run_crawl
from discountz.app.cycle import _daily
from discountz.app.held import Slot, admit
from discountz.app.maintenance import (
    MB,
    daily_summary,
    maintenance_due,
    run_maintenance,
    summary_due,
)
from discountz.app.render import render_daily
from discountz.config import Canary, load_params
from discountz.domain.errors import ParseError
from discountz.domain.health import BreakerState
from discountz.domain.model import AlertKind, ListingRef, Maturity
from discountz.domain.money import Currency, Money
from discountz.domain.scheduling import Task
from discountz.infra import db as repo
from discountz.infra.http import FakeHttp, PacedClient
from discountz.sources.base import ListingFailed, ListingFound, ListingGone, ListingOutcome
from discountz.sources.fixtures import load_fixture
from discountz.sources.vtex import STORES, VtexSource
from tests.factories import offer
from tests.integration.test_crawl import Clock, FakeCatalog, deps, page_of
from tests.unit.series import T

pytestmark = pytest.mark.integration
DAY = timedelta(days=1)


def _listing(conn: psycopg.Connection, sku: str = "123456") -> int:
    return repo.upsert_listing(
        conn, offer(external_id=sku), "otros", "https://www.exito.com/x/p", T
    ).id


def _segment(
    conn: psycopg.Connection,
    lid: int,
    start: timedelta,
    end: timedelta | None,
    price: int,
    status: str = "o",
) -> None:
    started = T - start
    ended = None if end is None else T - end
    last = (ended or T) - timedelta(minutes=30)
    conn.execute(
        """INSERT INTO discountz.price_segment (listing_id, started_at, last_seen_at, ended_at,
               price_minor, in_stock, seller_class, unit_key, status, sample_count)
           VALUES (%s, %s, %s, %s, %s, true, 'f', 'un|1', %s, 10)""",
        (lid, started, last, ended, price, status),
    )


def test_old_segments_are_deleted_and_alltime_min_kept(db: psycopg.Connection) -> None:
    lid = _listing(db)
    _segment(db, lid, 420 * DAY, 410 * DAY, 80_000)
    _segment(db, lid, 410 * DAY, 405 * DAY, 50_000, status="g")  # error: no cuenta para el mínimo
    _segment(db, lid, 405 * DAY, None, 100_000)
    report = run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    assert report.segments_deleted == 2
    row = db.execute(
        "SELECT alltime_min_minor FROM discountz.listing WHERE id = %s", (lid,)
    ).fetchone()
    assert row == (80_000,)
    left = db.execute("SELECT count(*) FROM discountz.price_segment").fetchone()
    assert left == (1,)


def test_glitch_older_than_7_days_becomes_open(db: psycopg.Connection) -> None:
    lid = _listing(db)
    _segment(db, lid, 30 * DAY, 8 * DAY, 100_000)
    _segment(db, lid, 8 * DAY, None, 10_000, status="g")  # U37: dura una semana ⇒ es el precio real
    other = _listing(db, "999")
    _segment(db, other, 3 * DAY, None, 10_000, status="g")
    report = run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    assert report.glitches_reclassified == 1
    rows = db.execute(
        "SELECT listing_id, status FROM discountz.price_segment WHERE ended_at IS NULL ORDER BY 1"
    ).fetchall()
    assert rows == [(lid, "o"), (other, "g")]


def test_size_guard_pauses_discovery(db: psycopg.Connection) -> None:
    report = run_maintenance(db, T, load_params(), db_bytes=485 * MB)
    assert report.discovery_paused
    paused = db.execute("SELECT discovery_paused FROM discountz.bot_state").fetchone()
    assert paused == (True,)
    urgent = db.execute(
        "SELECT body_html FROM discountz.outbox WHERE purpose = 'system'"
    ).fetchall()
    assert any("480" in r[0] for r in urgent)
    run_maintenance(db, T + DAY, load_params(), db_bytes=100 * MB)
    paused = db.execute("SELECT discovery_paused FROM discountz.bot_state").fetchone()
    assert paused == (False,)


def test_prune_at_400_mb_drops_stale_discoveries(db: psycopg.Connection) -> None:
    stale = _listing(db, "111")
    db.execute(
        "UPDATE discountz.listing SET last_seen_at = %s, first_seen_at = %s WHERE id = %s",
        (T - 90 * DAY, T - 100 * DAY, stale),
    )
    followed = _listing(db, "222")
    db.execute(
        "UPDATE discountz.listing SET last_seen_at = %s, first_seen_at = %s WHERE id = %s",
        (T - 90 * DAY, T - 100 * DAY, followed),
    )
    repo.create_watch_on_listing(db, "exito", followed, None, T)
    report = run_maintenance(db, T, load_params(), db_bytes=410 * MB)
    assert report.listings_pruned == 1
    ids = [r[0] for r in db.execute("SELECT id FROM discountz.listing").fetchall()]
    assert ids == [followed]


def test_retention_of_runs_and_outbox(db: psycopg.Connection) -> None:
    old = repo.start_run(db, T - 40 * DAY, "schedule", 1, 1)
    repo.finish_run(db, old, T - 40 * DAY, "ok", repo.RunCounters())
    recent = repo.start_run(db, T - DAY, "schedule", 2, 1)
    repo.finish_run(db, recent, T - DAY, "ok", repo.RunCounters())
    repo.enqueue(db, "system", "x", priority=2, dedup_key="old:1", now=T - 40 * DAY, ttl=DAY)
    db.execute("UPDATE discountz.outbox SET created_at = %s", (T - 40 * DAY,))
    run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    assert db.execute("SELECT id FROM discountz.run").fetchall() == [(recent,)]
    assert db.execute("SELECT count(*) FROM discountz.outbox").fetchone() == (0,)


def test_due_windows_follow_bogota_time(db: psycopg.Connection) -> None:
    early = T.replace(hour=7, minute=0)  # 02:00 Bogotá
    assert not maintenance_due(db, early)
    assert maintenance_due(db, T)  # 10:00 Bogotá
    run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    assert not maintenance_due(db, T + timedelta(hours=1))
    assert not summary_due(db, T.replace(hour=12, minute=59))  # 07:59 Bogotá
    assert summary_due(db, T)


def test_summary_counts_cycles_by_trigger_and_token_warning(db: psycopg.Connection) -> None:
    for i in range(3):
        rid = repo.start_run(db, T - timedelta(hours=i + 1), "workflow_dispatch", 10 + i, 1)
        repo.finish_run(db, rid, T - timedelta(hours=i + 1), "ok", repo.RunCounters())
    rid = repo.start_run(db, T - timedelta(hours=5), "schedule", 99, 1)
    repo.finish_run(db, rid, T - timedelta(hours=5), "ok", repo.RunCounters())
    db.execute(
        "UPDATE discountz.bot_state SET dispatch_token_expires_on = %s",
        (date(2026, 10, 23),),
    )
    view = daily_summary(db, T)
    assert view.cycles == 4
    assert view.by_trigger == {"workflow_dispatch": 3, "schedule": 1}
    html = render_daily(view).html
    assert "3 por disparo externo, 1 por schedule" in html
    assert "token de disparo vence el 2026-10-23" in html


def test_out_of_range_canary_puts_source_in_quarantine(db: psycopg.Connection) -> None:
    params = load_params()
    store = STORES["exito"]
    url = f"{store.api_base}/catalog_system/pub/products/search?fq=skuId%3A102058783"
    http = FakeHttp({url: load_fixture("vtex", "exito_ficha_102058783")})
    budget = params.budgets["exito"]
    rnd = random.Random(1)
    paced = PacedClient(
        http, budget, lambda s: None, lambda: 0.0, rnd, lambda r: None, source="exito"
    )
    canary = Canary("exito", "102058783", "SSD", 10_000, 20_000)  # el precio real queda fuera
    collector = Collector(
        db, T, params, {"exito": [canary]}, rnd, lambda: 0.0, 1e9, timedelta(minutes=15)
    )
    run = SourceRun(
        VtexSource(store),
        paced,
        budget,
        BreakerState("closed", None, 0, 0, 0, 0),
        deque([Task("canary", "exito", ())]),
    )
    collector.run([run])
    assert run.canary_ok is False
    assert run.breaker.quarantine_cycles == 3
    row = db.execute("SELECT canary_ok FROM discountz.source WHERE code = 'exito'").fetchone()
    assert row == (False,)


class _Answers(VtexSource):
    """Éxito con las respuestas de sus canarios ya escritas."""

    def __init__(self, *outcomes: ListingOutcome) -> None:
        super().__init__(STORES["exito"])
        self.outcomes = list(outcomes)

    def fetch_listings(self, ctx: object, refs: object) -> list[ListingOutcome]:
        return self.outcomes


def _probe(conn: psycopg.Connection, *outcomes: ListingOutcome) -> SourceRun:
    """Lee los canarios `1`, `2`… (rango 100.000 a 200.000) con el breaker a prueba."""
    params, rnd = load_params(), random.Random(1)
    budget = params.budgets["exito"]
    paced = PacedClient(
        FakeHttp({}), budget, lambda s: None, lambda: 0.0, rnd, lambda r: None, source="exito"
    )
    canaries = [
        Canary("exito", str(i), "canario", 100_000, 200_000) for i in range(1, len(outcomes) + 1)
    ]
    run = SourceRun(
        _Answers(*outcomes),
        paced,
        budget,
        BreakerState("open", T, 3, 1, 0, 0, T - DAY, "parse"),
        deque([Task("canary", "exito", ())]),
    )
    interval = timedelta(minutes=15)
    Collector(conn, T, params, {"exito": canaries}, rnd, lambda: 0.0, 1e9, interval).run([run])
    return run


def _found(sku: str, price: int | None) -> ListingFound:
    money = None if price is None else Money(price, Currency.COP)
    return ListingFound(replace(offer(external_id=sku), price=money, in_stock=price is not None))


SOLD_OUT = _found("1", None)
GONE = ListingGone(ListingRef("exito", "1"))
FAILED = ListingFailed(ListingRef("exito", "1"), ParseError("format"))


@pytest.mark.parametrize("outcome", [SOLD_OUT, GONE])
def test_sold_out_canary_keeps_the_source_healthy(
    db: psycopg.Connection, outcome: ListingOutcome
) -> None:
    """Agotado o retirado no es un formato roto: la tienda respondió. Éxito quedó sin rastreo
    dos semanas porque se agotó su canario."""
    run = _probe(db, outcome)
    assert run.canary_ok is True
    assert run.breaker.state == "closed"
    row = db.execute("SELECT canary_ok FROM discountz.source WHERE code = 'exito'").fetchone()
    assert row == (True,)


def test_sold_out_canary_does_not_hide_the_other_one(db: psycopg.Connection) -> None:
    assert _probe(db, SOLD_OUT, _found("2", 150_000)).canary_ok is True
    broken = _probe(db, SOLD_OUT, _found("2", 900_000))
    assert broken.canary_ok is False
    assert broken.breaker.state == "open"


def test_unreadable_canary_is_still_a_failure(db: psycopg.Connection) -> None:
    run = _probe(db, FAILED)
    assert run.canary_ok is False
    assert run.breaker.state == "open"


# ───────────── Catálogo (spec del rastreo §7.2 y §8)


def _item(conn: psycopg.Connection, ext: str, seen_days_ago: int, source: str = "exito") -> int:
    seen = T - seen_days_ago * DAY
    row = conn.execute(
        """INSERT INTO discountz.catalog_item (source, external_id, topic, currency, price_minor,
               first_seen_at, stable_since, last_seen_at)
           VALUES (%s, %s, 'tecnologia', 'COP', 1000, %s, %s, %s) RETURNING id""",
        (source, ext, seen, seen, seen),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _crawled(conn: psycopg.Connection, source: str, days_ago: int) -> None:
    conn.execute(
        "INSERT INTO discountz.crawl_cursor (source, last_run_at) VALUES (%s, %s)",
        (source, T - days_ago * DAY),
    )


def test_catalog_unseen_30d_is_deleted(db: psycopg.Connection) -> None:
    _crawled(db, "exito", 0)
    _item(db, "1", 0)
    _item(db, "2", 31)
    run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    items = db.execute("SELECT external_id FROM discountz.catalog_item").fetchall()
    assert items == [("1",)]


def test_from_400_mb_unseen_catalog_goes_at_14_days(db: psycopg.Connection) -> None:
    """Escalón de limpieza: antes de pausar nada, se borra antes lo que el rastreo dejó de ver."""
    _crawled(db, "exito", 0)
    _item(db, "1", 10)
    _item(db, "2", 15)
    report = run_maintenance(db, T, load_params(), db_bytes=420 * MB)
    items = db.execute("SELECT external_id FROM discountz.catalog_item").fetchall()
    assert items == [("1",)]
    assert not report.discovery_paused


def test_455_mb_no_longer_pauses_discovery(db: psycopg.Connection) -> None:
    report = run_maintenance(db, T, load_params(), db_bytes=455 * MB)
    assert not report.discovery_paused


def test_unseen_items_of_a_paused_crawl_are_kept(db: psycopg.Connection) -> None:
    """Una tienda pausada (450 MB, breaker, rastreo apagado) no pierde su histórico a los 30 d."""
    _crawled(db, "carulla", 20)
    _item(db, "1", 31, "carulla")  # la tienda dejó de rastrearse antes de que pasaran 30 d
    _item(db, "2", 51, "carulla")  # 30 d sin verse mientras la tienda se rastreaba
    _item(db, "3", 31, "olimpica")  # nunca se rastreó: sin cursor
    run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    items = db.execute("SELECT external_id FROM discountz.catalog_item ORDER BY 1").fetchall()
    assert items == [("1",), ("3",)]


def test_size_guard_480_pauses_exito_carulla_crawl(db: psycopg.Connection) -> None:
    run_maintenance(db, T, load_params(), db_bytes=485 * MB)
    for code, expected in (("exito", "disabled"), ("carulla", "disabled"), ("olimpica", "ok")):
        src = FakeCatalog({"all": [page_of(1)]}, code=code)
        d, _ = deps(db, src, Clock())
        assert run_crawl(d, T, minutes=60).status == expected
    notice = db.execute(
        "SELECT body_html FROM discountz.outbox WHERE purpose = 'system' AND priority = 0"
    ).fetchone()
    assert notice is not None and "Éxito, Alkosto, eBay y Jumbo" in notice[0]


def test_daily_summary_has_catalog_lines(db: psycopg.Connection) -> None:
    item = _item(db, "1", 0)
    _item(db, "2", 0, source="carulla")
    old = _item(db, "3", 0)
    db.execute("UPDATE discountz.catalog_item SET last_changed_at = %s WHERE id = %s", (T, item))
    db.execute(
        "UPDATE discountz.catalog_item SET last_changed_at = %s WHERE id = %s", (T - 2 * DAY, old)
    )
    db.execute("INSERT INTO discountz.crawl_cursor (source, last_sweep_s) VALUES ('exito', 18720)")
    repo.enqueue(
        db, "alert", "x", priority=3, dedup_key="cat:1", now=T, ttl=DAY, topic="tecnologia"
    )
    view = daily_summary(db, T)
    assert view.catalog is not None
    assert view.catalog.items_by_source["exito"] == 2
    assert view.catalog.changes_today == 1
    assert view.catalog.alerts_by_topic == {"tecnologia": 1}
    assert view.catalog.last_sweep_s_by_source["exito"] == 18_720


def _channel_post(conn: psycopg.Connection, post_id: int, age: timedelta, dup: str | None) -> None:
    repo.insert_channel_post(
        conn,
        "tg_cajitatech",
        post_id,
        published_at=T - age,
        title_norm="set cuchillos",
        price_minor=1200,
        currency="USD",
        coupon=None,
        topic="hogar",
        duplicate_of=dup,
        now=T - age,
    )


def test_maintenance_keeps_channel_posts_past_the_week_of_repeats(db: psycopg.Connection) -> None:
    """La ventana de repetidas es de 7 días: el borrado diario le deja uno más."""
    _channel_post(db, 1, timedelta(days=8, hours=1), None)
    _channel_post(db, 2, timedelta(days=7, hours=23), None)
    run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    rows = db.execute("SELECT post_id FROM discountz.channel_post").fetchall()
    assert rows == [(2,)]


def test_maintenance_deletes_ean_lookups_after_30_days(db: psycopg.Connection) -> None:
    repo.record_ean_lookups(db, "mercadolibre", [("7700000000011", None)], T - 31 * DAY)
    repo.record_ean_lookups(db, "mercadolibre", [("7700000000028", "MCO1")], T - 29 * DAY)
    run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    rows = db.execute("SELECT ean FROM discountz.ean_lookup").fetchall()
    assert rows == [("7700000000028",)]


def test_daily_summary_counts_channel_posts(db: psycopg.Connection) -> None:
    for i in range(1, 4):
        _channel_post(db, i, timedelta(hours=i), None)
    _channel_post(db, 4, timedelta(hours=2), "tg_clubgratis:1")
    _channel_post(db, 5, timedelta(hours=30), None)
    repo.insert_channel_post(
        db,
        "dealnews",
        22269285,
        published_at=T,
        title_norm="wand",
        price_minor=4499,
        currency="USD",
        coupon=None,
        topic="belleza",
        duplicate_of=None,
        now=T,
        baseline=True,  # marcada en la primera lectura del feed, sin enviarse
    )
    view = daily_summary(db, T)
    assert view.catalog is not None
    assert (view.catalog.channel_posts, view.catalog.channel_duplicates) == (3, 1)
    assert "\nCanales: 3 ofertas (1 repetidas)" in render_daily(view).html


def test_daily_maintenance_logs_db_size_in_mb(
    db: psycopg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    now = T.replace(hour=9, minute=0)  # 04:00 en Bogotá: ya pasó la hora del mantenimiento
    assert maintenance_due(db, now)
    with caplog.at_level("INFO", logger="discountz.app.cycle"):
        _daily(db, now, load_params())
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("maintenance "))
    assert f"db_mb={repo.db_size(db) // MB}" in line.split()


def test_maintenance_deletes_offer_log_after_7_days(db: psycopg.Connection) -> None:
    for age in (timedelta(days=8), timedelta(days=6)):
        admit(db, Slot("exito", "hogar", AlertKind.CATALOG_DROP, 2000), T - age, 8, "• x")
    run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    left = db.execute("SELECT created_at FROM discountz.offer_log").fetchall()
    assert left == [(T - timedelta(days=6),)]


def test_daily_step_sends_the_held_digest_after_21h(db: psycopg.Connection) -> None:
    repo.set_maintenance_state(db, T.date() + DAY, 10 * MB, False)  # ni mantenimiento…
    repo.set_summary_on(db, T.date() + DAY)  # …ni resumen diario en esta prueba
    admit(db, Slot("exito", "hogar", AlertKind.CATALOG_DROP, 2000), T, 0, "• lonchera")
    nine = T.replace(hour=2, minute=10) + DAY  # 21:10 del mismo día en Bogotá
    _daily(db, nine, load_params())
    rows = db.execute("SELECT purpose, body_html FROM discountz.outbox").fetchall()
    assert [p for p, _ in rows] == ["digest"] and "• lonchera" in rows[0][1]


def test_retention_keeps_queued_alerts_whose_outbox_expired(db: psycopg.Connection) -> None:
    lid = _listing(db)
    alert = repo.NewAlert(
        lid,
        None,
        None,
        AlertKind.GOOD_DEAL,
        Maturity.MATURE,
        1_000,
        2_000,
        5_000,
        None,
        (),
        "new",
        T - 40 * DAY,
    )
    alert_id = repo.insert_alert(db, alert)
    assert alert_id is not None
    out = repo.enqueue(db, "alert", "x", priority=2, dedup_key="a:1", now=T - 40 * DAY, ttl=DAY)
    repo.mark_alerts_queued(db, [alert_id], out)
    db.execute("UPDATE discountz.outbox SET created_at = %s", (T - 40 * DAY,))
    run_maintenance(db, T, load_params(), db_bytes=10 * MB)  # antes: CheckViolation
    row = db.execute("SELECT delivery, outbox_id FROM discountz.alert").fetchone()
    assert row == ("queued", None)  # queda enviada: nunca vuelve a `new` (se reenviaría)


def test_daily_sends_the_digest_even_if_maintenance_fails(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise psycopg.errors.CheckViolation("rota")

    monkeypatch.setattr(cycle, "run_maintenance", broken)
    repo.set_summary_on(db, T.date() + DAY)
    admit(db, Slot("exito", "hogar", AlertKind.CATALOG_DROP, 2000), T, 0, "• lonchera")
    nine = T.replace(hour=2, minute=10) + DAY  # 21:10 en Bogotá; el mantenimiento sigue debido
    _daily(db, nine, load_params())
    purposes = [r[0] for r in db.execute("SELECT purpose FROM discountz.outbox").fetchall()]
    assert purposes == ["digest"]


def test_without_pg_stat_statements_there_is_no_egress_estimate(db: psycopg.Connection) -> None:
    assert repo.select_rows_total(db) is None  # la extensión no está en el Postgres de pruebas
    report = run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    assert report.egress_mb is None
    assert repo.egress_mark(db) == (None, None)


def _system_notices(db: psycopg.Connection) -> list[str]:
    rows = db.execute(
        "SELECT body_html FROM discountz.outbox WHERE purpose = 'system' ORDER BY id"
    ).fetchall()
    return [r[0] for r in rows]


def test_egress_accumulates_within_the_billing_cycle(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.set_egress_cycle(db, date(2026, 9, 28), 10_000_000)
    repo.set_egress_mark(db, 1_000, T - DAY)
    monkeypatch.setattr(repo, "select_rows_total", lambda conn: 1_001_000)
    report = run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    assert repo.egress_cycle(db) == (date(2026, 9, 28), 11_000_000)
    assert report.egress_cycle_mb == 1_783


def test_reset_stats_add_nothing_to_the_cycle(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.set_egress_cycle(db, date(2026, 9, 28), 10_000_000)
    repo.set_egress_mark(db, 5_000_000, T - DAY)
    monkeypatch.setattr(repo, "select_rows_total", lambda conn: 1_000)
    run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    assert repo.egress_cycle(db) == (date(2026, 9, 28), 10_000_000)


def test_spent_budget_turns_the_crawl_off_and_warns_once(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.set_egress_cycle(db, date(2026, 9, 28), 23_000_000)
    repo.set_egress_mark(db, 1_000, T - DAY)
    monkeypatch.setattr(repo, "select_rows_total", lambda conn: 2_001_000)
    report = run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    assert report.egress_cycle_mb == 4_053  # 25 millones de filas ≥ 3.840 MB de presupuesto
    assert repo.bot_state(db).crawl_pace_bp == 0
    monkeypatch.setattr(repo, "select_rows_total", lambda conn: 2_101_000)
    run_maintenance(db, T + DAY, load_params(), db_bytes=10 * MB)
    assert repo.bot_state(db).crawl_pace_bp == 0
    cuts = [b for b in _system_notices(db) if "apago el rastreo" in b]
    assert len(cuts) == 1
    assert "28-oct" in cuts[0]  # vuelve con el ciclo nuevo
    assert not any("90 %" in b for b in _system_notices(db))


def test_ninety_percent_of_the_plan_warns(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.set_egress_cycle(db, date(2026, 9, 28), 28_000_000)
    repo.set_egress_mark(db, 1_000, T - DAY)
    monkeypatch.setattr(repo, "select_rows_total", lambda conn: 501_000)
    run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    assert any("90 %" in b for b in _system_notices(db))


def test_a_new_billing_cycle_restarts_the_count_and_the_crawl(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.set_egress_cycle(db, date(2026, 8, 28), 99_000_000)
    repo.set_crawl_pace(db, 0)
    repo.set_egress_mark(db, 1_000, T - DAY)
    monkeypatch.setattr(repo, "select_rows_total", lambda conn: 301_000)
    run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    assert repo.egress_cycle(db) == (date(2026, 9, 28), 300_000)
    assert repo.bot_state(db).crawl_pace_bp == 2_562  # 1000 × 123 ÷ 48 MB


def test_egress_cycle_round_trips(db: psycopg.Connection) -> None:
    repo.set_egress_cycle(db, date(2026, 11, 28), 1_234)
    assert repo.egress_cycle(db) == (date(2026, 11, 28), 1_234)


def test_high_egress_warns_in_telegram_and_moves_the_mark(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.set_egress_mark(db, 1_000, T - DAY)
    monkeypatch.setattr(repo, "select_rows_total", lambda conn: 2_001_000)
    report = run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    assert report.egress_mb == 324
    (body,) = _system_notices(db)
    assert "Tráfico de la BD" in body and "324 MB" in body
    assert "37 %" in body  # el rastreo baja su ritmo solo: 10000 × 123 ÷ 324 (ADR 0022)
    assert "0.3 GB del ciclo" in body
    assert repo.egress_mark(db) == (2_001_000, T)
    assert repo.bot_state(db).crawl_pace_bp == 3796
    # T es el 13-oct: el ciclo de la siembra (28-oct) no es el suyo y el acumulado empieza de cero
    assert repo.egress_cycle(db) == (date(2026, 9, 28), 2_000_000)
    assert report.egress_cycle_mb == 324


def test_normal_egress_moves_the_mark_without_warning(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.set_egress_mark(db, 1_000, T - DAY)
    monkeypatch.setattr(repo, "select_rows_total", lambda conn: 501_000)
    report = run_maintenance(db, T, load_params(), db_bytes=10 * MB)
    assert report.egress_mb == 81
    assert db.execute("SELECT count(*) FROM discountz.outbox").fetchone() == (0,)
    assert repo.bot_state(db).crawl_pace_bp == 10000  # ya estaba al 100 %
    assert repo.egress_mark(db) == (501_000, T)
