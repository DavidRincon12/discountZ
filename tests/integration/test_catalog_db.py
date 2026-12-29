"""Repositorio del catálogo, cursores, temas y outbox con tarjeta (migración 0002)."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import product

import psycopg
import pytest

from discountz.config import load_params
from discountz.domain.catalog import MIN_READS, CatalogObservation, CatalogState, observe
from discountz.domain.model import SellerClass
from discountz.domain.money import Currency, Money
from discountz.infra import db as repo
from discountz.infra.db import CatalogRow, CrawlCursor, SeedMark
from tests.profiles import spec_profile

pytestmark = pytest.mark.integration
T = datetime(2026, 10, 16, 12, tzinfo=UTC)


def state(price: int, *, last_changed: datetime | None = None, reads: int = 1) -> CatalogState:
    return CatalogState(price, None, None, T, T, reads, last_changed, None, None)


def row(
    ext: str,
    price: int,
    *,
    ean: str | None = None,
    last_changed: datetime | None = None,
    reads: int = 1,
    model_key: str | None = None,
    currency: str = "COP",
) -> CatalogRow:
    state_ = state(price, last_changed=last_changed, reads=reads)
    return CatalogRow(ext, ean, "tecnologia", currency, state_, model_key)


def count(db: psycopg.Connection, table: str) -> int:
    r = db.execute(f"SELECT count(*) FROM discountz.{table}").fetchone()  # noqa: S608
    assert r is not None
    return int(r[0])


def test_save_page_upserts_and_logs_only_changes(db: psycopg.Connection) -> None:
    repo.save_catalog_page(db, "exito", [row("1", 99_900), row("2", 50_000)], T)
    repo.save_catalog_page(
        db,
        "exito",
        [
            row("1", 99_900, reads=2),
            row("2", 45_000, last_changed=T + timedelta(hours=1)),
        ],
        T + timedelta(hours=1),
    )
    states = repo.load_catalog_states(db, "exito", ["1", "2", "3"])
    assert set(states) == {"1", "2"}
    assert states["1"].reads_at_price == 2
    assert states["2"].price_minor == 45_000
    assert count(db, "catalog_item") == 2
    changed = db.execute(
        "SELECT last_changed_at FROM discountz.catalog_item WHERE external_id = '2'"
    ).fetchone()
    assert changed == (T + timedelta(hours=1),)


def test_save_page_moves_last_seen_at_most_once_a_day(db: psycopg.Connection) -> None:
    """Mover `last_seen_at` en cada lectura deja basura en los 7 índices (spec BD autorregulada)."""

    def seen() -> datetime:
        r = db.execute("SELECT last_seen_at FROM discountz.catalog_item").fetchone()
        assert r is not None
        return r[0]  # type: ignore[no-any-return]

    repo.save_catalog_page(db, "exito", [row("1", 99_900)], T)
    assert seen() == T
    repo.save_catalog_page(db, "exito", [row("1", 99_900, reads=2)], T + timedelta(hours=3))
    assert seen() == T
    later = T + timedelta(hours=25)
    repo.save_catalog_page(db, "exito", [row("1", 99_900, reads=3)], later)
    assert seen() == later


def test_page_brings_only_what_the_rule_would_move(db: psycopg.Connection) -> None:
    """La consulta filtra y no decide: `observe` dice qué movería esta lectura, y solo eso vuelve,
    más lo que tiene modelo y lo que toca marcar como visto hoy (ADR 0024)."""
    topic, glob = spec_profile().params["tecnologia"], load_params().glob
    batches: dict[datetime, list[CatalogRow]] = {}
    seen: list[tuple[str, int]] = []
    expected: set[str] = set()
    combos = product(
        (99_900, 89_900),  # precio leído: igual o distinto del guardado
        (None, 99_900, 120_000),  # «antes»: ninguno, ya es este precio, otro
        (1, 2, 5),  # lecturas a este precio
        (23, 24),  # horas a este precio
        (23, 24),  # horas desde la última marca de visto
        (None, "123456"),  # modelo
    )
    for i, (price, usual, reads, stable_h, seen_h, model) in enumerate(combos):
        ext, first = str(1000 + i), T - timedelta(days=9)
        stable_since = T - timedelta(hours=stable_h)
        before = CatalogState(99_900, usual, usual, first, stable_since, reads, None, None, None)
        o = CatalogObservation(
            ext, Money(price, Currency.COP), "/", None, SellerClass.FIRST_PARTY, model
        )
        after, candidate, _ = observe(before, o, T, topic, glob)
        same = replace(after, reads_at_price=reads, min_seen_at=None) == before
        moves = candidate is not None or not same or reads < MIN_READS
        if moves or model is not None or seen_h == 24:
            expected.add(ext)
        item = CatalogRow(ext, None, "tecnologia", "COP", before, model)
        batches.setdefault(T - timedelta(hours=seen_h), []).append(item)
        seen.append((ext, price))
    for at, items in batches.items():
        repo.save_catalog_page(db, "exito", items, at)
    page = repo.load_catalog_page(db, "exito", seen, T)
    assert set(page) == expected
    assert page == repo.load_catalog_states(db, "exito", sorted(expected))
    assert 0 < len(expected) < len(seen)


def test_filtered_reads_find_the_same_drops(db: psycopg.Connection) -> None:
    """Un mes de precios al azar: leer solo lo que pide trabajo detecta las mismas bajadas, en el
    mismo momento y contra el mismo «antes», que aplicar todas las lecturas."""
    topic, glob, rnd = spec_profile().params["tecnologia"], load_params().glob, random.Random(7)
    prices = {str(1000 + i): 199_900 for i in range(40)}
    every: dict[str, CatalogState] = {}
    now, drops = T, 0
    for _ in range(60):
        now += timedelta(hours=rnd.randint(1, 23))
        for ext in prices:
            if rnd.random() < 0.15:
                prices[ext] = rnd.choice((219_900, 199_900, 169_900, 139_900, 99_900))
        page = repo.load_catalog_page(db, "exito", list(prices.items()), now)
        rows = []
        for ext, price in prices.items():
            o = CatalogObservation(
                ext, Money(price, Currency.COP), "/", None, SellerClass.FIRST_PARTY
            )
            every[ext], expected, _ = observe(every.get(ext), o, now, topic, glob)
            found = None
            if ext in page:
                state_, found, _ = observe(page[ext], o, now, topic, glob)
                rows.append(CatalogRow(ext, None, "tecnologia", "COP", state_))
            assert found == expected
            drops += found is not None
        repo.save_catalog_page(db, "exito", rows, now)
    assert drops > 20


def test_page_marks_new_products_with_none(db: psycopg.Connection) -> None:
    """El mismo id guardado en otra tienda también es nuevo aquí."""
    repo.save_catalog_page(db, "carulla", [row("1", 99_900)], T)
    assert repo.load_catalog_page(db, "exito", [("1", 99_900)], T) == {"1": None}
    assert repo.load_catalog_page(db, "exito", [], T) == {}


def test_page_with_a_product_twice_brings_it_if_either_price_moved(db: psycopg.Connection) -> None:
    quiet = row("1", 99_900, reads=MIN_READS)
    repo.save_catalog_page(db, "exito", [quiet], T)
    assert repo.load_catalog_page(db, "exito", [("1", 99_900)], T) == {}
    page = repo.load_catalog_page(db, "exito", [("1", 99_900), ("1", 89_900)], T)
    assert page == {"1": quiet.state}


def test_hot_ids_ordered_by_recent_change(db: psycopg.Connection) -> None:
    repo.save_catalog_page(
        db,
        "exito",
        [
            row("1", 10_000, last_changed=T - timedelta(days=1)),
            row("2", 20_000, last_changed=T - timedelta(hours=1)),
            row("3", 30_000, last_changed=T - timedelta(days=9)),
            row("4", 40_000),
        ],
        T,
    )
    assert repo.hot_catalog_ids(db, "exito", T - timedelta(days=7), 10) == ["2", "1"]
    assert repo.hot_catalog_ids(db, "exito", T - timedelta(days=7), 1) == ["2"]


def test_cursor_roundtrip(db: psycopg.Connection) -> None:
    empty = repo.get_cursor(db, "exito")
    assert empty == CrawlCursor("exito", 0, 0, 0, None, None, None, None)
    assert (empty.partitions, empty.day, empty.day_requests) == ((), None, 0)
    assert empty.seed_after is None
    saved = CrawlCursor(
        "exito",
        2,
        5,
        7,
        T,
        3600,
        T,
        T - timedelta(hours=1),
        partitions=("C:/1/", "C:/2/|P:[1 TO 99]"),
        day=T.date(),
        day_requests=321,
        seed_after=SeedMark(2_000_000, 41),
    )
    repo.save_cursor(db, saved)
    assert repo.get_cursor(db, "exito") == saved


def test_crawl_lease_is_exclusive_per_source(db: psycopg.Connection) -> None:
    ttl = timedelta(minutes=60)
    assert repo.acquire_crawl_lease(db, "exito", "a", T, ttl)
    assert not repo.acquire_crawl_lease(db, "exito", "b", T, ttl)
    assert repo.acquire_crawl_lease(db, "carulla", "b", T, ttl)
    assert repo.acquire_crawl_lease(db, "exito", "b", T + ttl + timedelta(seconds=1), ttl)
    repo.release_crawl_lease(db, "exito", "b")
    assert repo.acquire_crawl_lease(db, "exito", "c", T, ttl)


def test_recent_alert_for_ean_tolerance(db: psycopg.Connection) -> None:
    repo.save_catalog_page(db, "exito", [row("1", 100_000, ean="7701234567890")], T)
    repo.mark_catalog_alert(db, "exito", "1", 100_000, T)
    since = T - timedelta(hours=6)
    ean = "7701234567890"
    assert repo.recent_alert_for_ean(db, ean, "COP", 99_000, since, exclude_source="carulla")
    assert not repo.recent_alert_for_ean(db, ean, "COP", 98_000, since, exclude_source="carulla")
    assert not repo.recent_alert_for_ean(db, ean, "COP", 99_000, since, exclude_source="exito")
    assert not repo.recent_alert_for_ean(
        db, ean, "COP", 99_000, T + timedelta(minutes=1), exclude_source="carulla"
    )
    s = repo.load_catalog_states(db, "exito", ["1"])["1"]
    assert (s.last_alert_at, s.last_alert_minor) == (T, 100_000)


def test_topics_roundtrip(db: psycopg.Connection) -> None:
    assert repo.topic_threads(db) == {}
    repo.save_topic(db, "tecnologia", "📱 Tecnología", 77)
    repo.save_topic(db, "tecnologia", "📱 Tecnología", 78)
    assert repo.topic_threads(db) == {"tecnologia": 78}


def test_enqueue_with_card_and_topic(db: psycopg.Connection) -> None:
    card = {"store": "exito", "price_minor": 59_900}
    repo.enqueue(
        db,
        "alert",
        "<b>x</b>",
        priority=2,
        dedup_key="cat:1",
        now=T,
        ttl=timedelta(hours=24),
        topic="tecnologia",
        card=card,
    )
    (claimed,) = repo.claim_outbox(db, 5, T)
    assert claimed.topic == "tecnologia"
    assert claimed.card == card


def test_watch_origin_defaults_manual(db: psycopg.Connection) -> None:
    db.execute(
        """INSERT INTO discountz.watch (source, pending_ref, next_check_at)
           VALUES ('exito', 'id:123', now())"""
    )
    assert db.execute("SELECT origin, expires_at FROM discountz.watch").fetchone() == (
        "manual",
        None,
    )


def test_alert_accepts_catalog_drop(db: psycopg.Connection) -> None:
    db.execute(
        """INSERT INTO discountz.listing (source, external_id, canonical_url, title,
               first_seen_at, last_seen_at, last_in_stock, last_seller_class)
           VALUES ('exito', '1', 'https://www.exito.com/x/p', 't', now(), now(), true, 'f')"""
    )
    db.execute(
        """INSERT INTO discountz.alert (listing_id, kind, maturity, price_minor, observed_at)
           SELECT id, 'catalog_drop', 'warm', 59900, now() FROM discountz.listing"""
    )
    assert count(db, "alert") == 1


def ebay(ext: str, price: int, model_key: str | None = "123456") -> CatalogRow:
    return row(ext, price, model_key=model_key, currency="USD")


def test_model_peer_prices_groups_and_window(db: psycopg.Connection) -> None:
    repo.save_catalog_page(db, "ebay_us", [ebay("111111111", 9000)], T - timedelta(days=8))
    repo.save_catalog_page(
        db,
        "ebay_us",
        [ebay("222222222", 10000), ebay("333333333", 11000), ebay("444444444", 12000)],
        T,
    )
    repo.save_catalog_page(db, "ebay_us", [ebay("555555555", 500, model_key="999999")], T)
    peers = repo.model_peer_prices(db, "ebay_us", ["123456", "777777"], T - timedelta(days=7))
    assert sorted(peers["123456"]) == [
        ("222222222", 10000),
        ("333333333", 11000),
        ("444444444", 12000),
    ]
    assert "777777" not in peers


def test_save_page_keeps_model_key_when_missing(db: psycopg.Connection) -> None:
    repo.save_catalog_page(db, "ebay_us", [ebay("222222222", 10000)], T)
    repo.save_catalog_page(db, "ebay_us", [ebay("222222222", 9000, model_key=None)], T)
    r = db.execute("SELECT model_key FROM discountz.catalog_item").fetchone()
    assert r == ("123456",)


def test_delete_catalog_items_only_in_its_source(db: psycopg.Connection) -> None:
    repo.save_catalog_page(db, "ebay_us", [row("1", 1), row("2", 2)], T)
    repo.save_catalog_page(db, "exito", [row("1", 99_900)], T)
    assert repo.delete_catalog_items(db, "ebay_us", ["1", "9"]) == 1
    assert repo.delete_catalog_items(db, "ebay_us", []) == 0
    left = db.execute(
        "SELECT source, external_id FROM discountz.catalog_item ORDER BY 1"
    ).fetchall()
    assert left == [("ebay_us", "2"), ("exito", "1")]


def test_count_catalog_items(db: psycopg.Connection) -> None:
    repo.save_catalog_page(db, "ebay_us", [ebay("222222222", 1), ebay("333333333", 2)], T)
    repo.save_catalog_page(db, "exito", [row("1", 99_900)], T)
    assert repo.count_catalog_items(db, "ebay_us") == 2


def test_recent_alert_for_model_excludes_self_and_tolerance(db: psycopg.Connection) -> None:
    repo.save_catalog_page(db, "ebay_us", [ebay("222222222", 10000)], T)
    repo.mark_catalog_alert(db, "ebay_us", "222222222", 10000, T - timedelta(hours=2))
    since = T - timedelta(hours=6)
    assert repo.recent_alert_for_model(db, "ebay_us", "123456", 10050, since, "333333333")
    assert not repo.recent_alert_for_model(db, "ebay_us", "123456", 10200, since, "333333333")
    assert not repo.recent_alert_for_model(db, "ebay_us", "123456", 10000, since, "222222222")


def test_min_seen_at_round_trips(db: psycopg.Connection) -> None:
    """La ventana de 90 días del mínimo necesita saber cuándo se vio (migración 0009)."""
    at = T - timedelta(days=10)
    s = CatalogState(99_900, 99_900, 89_900, T, T, 3, None, None, None, at)
    repo.save_catalog_page(db, "exito", [CatalogRow("1", None, "tecnologia", "COP", s)], T)
    assert repo.load_catalog_states(db, "exito", ["1"])["1"].min_seen_at == at
    later = CatalogState(99_900, 99_900, 89_900, T, T, 4, None, None, None, T)
    repo.save_catalog_page(db, "exito", [CatalogRow("1", None, "tecnologia", "COP", later)], T)
    assert repo.load_catalog_states(db, "exito", ["1"])["1"].min_seen_at == T
