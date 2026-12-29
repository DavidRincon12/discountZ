"""Rastreo del catálogo de una tienda (spec del rastreo §2.2, §3.2 y §4).

Una corrida: lease propio, capa caliente (relectura de lo que cambió hace poco), vuelta completa
desde el cursor, detección por producto, confirmación por la ficha y alerta encolada con su
tarjeta. Para al acabar el plazo, el presupuesto o la vuelta, o ante un bloqueo.

Una fuente sembrada con EAN (Mercado Libre, ADR 0018) no tiene vuelta: relee lo que sigue y busca
los EAN de las demás tiendas.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any, Literal

import psycopg

from discountz.app.held import Slot, admit
from discountz.app.render import (
    esc,
    held_catalog_line,
    render_catalog_alert,
    reply_markup,
    source_name,
    truncate,
)
from discountz.config import AppParams, Topics
from discountz.domain.catalog import (
    CatalogCandidate,
    CatalogObservation,
    CatalogState,
    is_service_title,
    meets_floors,
    model_candidate,
    observe,
)
from discountz.domain.errors import (
    BudgetExhausted,
    CredentialUnavailable,
    HardBlock,
    NotFound,
    ParseError,
    SourceError,
    Unavailable,
)
from discountz.domain.gtin import gtin_ok
from discountz.domain.guards import check_offer
from discountz.domain.health import (
    TRIPS_RESET,
    BreakerEvent,
    BreakerState,
    breaker_transition,
    effective_state,
)
from discountz.domain.interests import Interest, match_interest
from discountz.domain.model import AlertKind, ListingRef, Maturity, Offer, SellerClass
from discountz.domain.money import Currency, format_money
from discountz.domain.scheduling import CrawlBudget, paced_cap
from discountz.domain.segments import Observation, SegmentStatus, gap_h
from discountz.domain.topics import TopicParams, assign_topic, crawl_wanted
from discountz.infra import db
from discountz.infra.http import CATALOG_MAX_BODY_BYTES, HttpClient, PacedClient
from discountz.infra.log import event
from discountz.sources.base import (
    CardFacts,
    CatalogPartition,
    CrawlSource,
    CredentialStore,
    EanCatalogSource,
    ListingFailed,
    ListingFound,
    SourceContext,
)

log = logging.getLogger(__name__)

LEASE_TTL = timedelta(minutes=60)
HOT_WINDOW = timedelta(days=7)
EAN_WINDOW = timedelta(hours=6)
MODEL_WINDOW = timedelta(days=7)  # pares del mismo modelo (spec de eBay §4.2)
QUOTA = "quota"  # cuota diaria de una API agotada: no es una falla de la fuente
ALERT_TTL = timedelta(hours=24)
PARSE_STOP = 3  # errores de parseo seguidos que detienen la corrida
# Un corte de la tienda puede durar más que los reintentos del cliente HTTP (~6 s): antes de
# rendirse, la misma petición se repite tras una pausa (corridas VTEX cortadas por
# `retries_exhausted` en sus primeros minutos, 2026-10-18 y 19).
UNAVAILABLE_TRIES = 3
UNAVAILABLE_PAUSE_S = 60.0
# Caída de la BD a mitad de corrida (pooler, 18-oct 20:42 y 19-oct 11:00): reconexiones y pausa.
DB_RECONNECTS = 2
DB_RECONNECT_PAUSE_S = 30.0
# Lo único que una pausa puede arreglar: red, descarga lenta y 5xx o 429 tras los reintentos.
TRANSIENT_CODES = frozenset({"network", "timeout", "deadline", "retries_exhausted"})
CONFIRM_TOL_PCT = 1  # la relectura debe quedar a ±1 % del precio visto
SAMPLE_GAP = gap_h(timedelta(hours=6))
ERRORS_TOPIC = "errores"
EBAY = "ebay_us"
# Fuentes sembradas con EAN (spec de Mercado Libre §1.3).
REFRESH_AFTER = timedelta(hours=6)  # lo seguido y leído hace menos no se relee
SEED_CHUNK = 20  # lecturas que se guardan juntas (y se conservan si la corrida para)
SEED_WINDOW = 200  # filas del índice de semillas por consulta (ADR 0019)
SEED_WINDOWS = 25  # ventanas por corrida, como máximo

# Con la BD en ≥ 480 MB el mantenimiento pausa el descubrimiento: también el rastreo de las
# tiendas más grandes (spec del rastreo §7.2).
PAUSED_BY_SIZE = frozenset({"exito", "carulla", EBAY, "alkosto", "jumbo"})
CrawlStatus = Literal[
    "ok", "partial", "blocked", "breaker_open", "skipped_locked", "skipped_schema", "disabled"
]  # breaker_open: ya estaba abierto al empezar; no es una falla nueva (exit 0)


@dataclass(frozen=True)
class CrawlDeps:
    conn: psycopg.Connection
    source: CrawlSource
    http: HttpClient  # transporte crudo; la corrida lo envuelve en PacedClient
    credentials: CredentialStore
    topics: Topics
    params: AppParams
    budget: CrawlBudget
    holder: str
    monotonic: Callable[[], float]
    sleep: Callable[[float], None]
    rnd: random.Random
    max_items: int | None = None  # tope de guardadas (eBay: 150 mil) o seguidas (Mercado Libre)
    interests: tuple[Interest, ...] = ()  # semilla y personales (`active_interests`)
    interest_cap: int = 3  # tarjetas por interés al día (`daily_cards_per_interest`)


@dataclass(frozen=True, slots=True)
class CrawlResult:
    status: CrawlStatus
    pages: int
    items: int
    changes: int
    alerts: int
    requests: int


@dataclass(frozen=True, slots=True)
class _Found:
    obs: CatalogObservation
    candidate: CatalogCandidate
    topic: str
    peers: int = 0  # > 0: la referencia es la mediana de esos pares del mismo modelo
    interest: str | None = None  # el interés que la saca (spec del perfil §3.3)


@dataclass
class _Batch:
    """Lo leído en un lote de una fuente sembrada: se guarda aunque la corrida pare."""

    obs: list[CatalogObservation] = field(default_factory=list)
    topics: dict[str, str] = field(default_factory=dict)  # tema de la semilla o de la fila
    lookups: list[tuple[str, str | None]] = field(default_factory=list)  # EAN → producto
    checked: list[str] = field(default_factory=list)  # relecturas terminadas
    new: int = 0  # productos nuevos para la fuente

    def add(self, items: Sequence[CatalogObservation], ean: str | None, topic: str) -> None:
        for o in items:
            self.obs.append(replace(o, ean=ean))
            self.topics[o.external_id] = topic


class _Stop(Exception):
    """Fin anticipado de la corrida con su estado. `failed`: la petición en curso falló (no se
    acabaron el tope, el plazo ni la cuota), así que su producto o EAN cuenta como pedido."""

    def __init__(self, status: CrawlStatus, *, failed: bool = False) -> None:
        super().__init__(status)
        self.status = status
        self.failed = failed


class _Run:
    def __init__(self, deps: CrawlDeps, now: datetime, end: float, breaker: BreakerState) -> None:
        self.deps = deps
        self.conn = deps.conn
        self.now = now
        self.end = end
        self.code = deps.source.descriptor.code
        self.breaker = breaker
        self.cursor = db.get_cursor(self.conn, self.code)
        if self.cursor.day != now.date():
            self.cursor = replace(self.cursor, day=now.date(), day_requests=0)
        self.day_base = self.cursor.day_requests
        pace = db.bot_state(self.conn).crawl_pace_bp  # el mantenimiento lo ajusta al egress
        self.cap = paced_cap(deps.budget.run_cap(self.day_base, now.hour), pace)
        self.http = PacedClient(
            deps.http,
            deps.budget.paced(self.code, max(self.cap, 1)),
            deps.sleep,
            deps.monotonic,
            deps.rnd,
            deps.source.detect_block,
            source=self.code,
            deadline=end,
            max_body=CATALOG_MAX_BODY_BYTES,
        )
        self.ctx = SourceContext(self.http, deps.credentials, end, now)
        self.pages = self.items = self.changes = self.alerts = 0
        self.off_profile = 0  # leídos que no pueden ir en tarjeta (ADR 0013 y 0024)
        self.fail_streak = 0  # lecturas fallidas seguidas
        self.ok_pages = 0
        self.stored: int | None = None  # publicaciones guardadas o seguidas, para el tope
        self.seeds_searched = self.seeds_found = 0

    # ───────────── Bucle

    def time_left(self) -> bool:
        return self.deps.monotonic() < self.end and self.http.used < self.cap

    def run(self) -> CrawlStatus:
        if self.cap == 0:
            return "ok"
        if isinstance(self.deps.source, EanCatalogSource):
            return self.seeded(self.deps.source)
        self.hot_tier()
        return self.sweep()

    def topics_in(self, mode: str) -> list[str]:
        return [c for c, p in self.deps.topics.params.items() if p.mode == mode]

    def hot_tier(self) -> None:
        cap = self.cap * self.deps.budget.hot_share_bp // 10_000
        d = self.deps.source.descriptor
        if d.supports_changed:
            since = self.cursor.changed_since
            if since is None:
                self.cursor = replace(self.cursor, changed_since=self.now)
                return
            page, more = 0, True
            while more and self.http.used < cap and self.time_left():
                result = self.guarded(
                    partial(self.deps.source.fetch_changed, self.ctx, since, page)
                )
                if result is None:
                    page += 1
                    continue
                self.process(result.items)
                more = result.has_more
                page += 1
            if not more:
                self.cursor = replace(self.cursor, changed_since=self.now)
            return
        # Lo de un tema apagado no se relee: no puede alertar y así vence con la retención.
        off = self.topics_in("off")
        since = self.now - HOT_WINDOW
        ids = db.hot_catalog_ids(self.conn, self.code, since, cap * d.max_batch, off)
        for i in range(0, len(ids), d.max_batch):
            if self.http.used >= cap or not self.time_left():
                return
            batch = ids[i : i + d.max_batch]
            items = self.guarded(partial(self.deps.source.fetch_catalog_items, self.ctx, batch))
            if items is not None:
                self.process(items)

    def sweep(self) -> CrawlStatus:
        while self.time_left():
            self.check_breaker()
            c = self.cursor
            if not c.partitions:
                found = self.guarded(lambda: self.deps.source.catalog_partitions(self.ctx))
                if not found:
                    return "partial"
                keys = self.wanted(found)
                if not keys:  # todo fuera del perfil: nada que barrer, sin guardar un barrido vacío
                    return "ok"
                self.cursor = replace(
                    c,
                    sweep_no=c.sweep_no + 1,
                    partitions=keys,
                    partition_idx=0,
                    page=0,
                    sweep_started_at=self.now,
                )
                self.save_cursor()
                continue
            part = c.partitions[c.partition_idx]
            try:
                result = self.guarded(
                    partial(self.deps.source.fetch_catalog_page, self.ctx, part, c.page)
                )
            except _Stop:
                if self.fail_streak >= PARSE_STOP:  # la categoría entera no se lee: a la siguiente
                    self.next_partition()
                raise
            if result is None:  # página ilegible: se salta
                self.cursor = replace(c, page=c.page + 1)
            elif result.split:
                parts = (*c.partitions[: c.partition_idx], *result.split)
                parts += c.partitions[c.partition_idx + 1 :]
                self.cursor = replace(c, partitions=parts, page=0)
            else:
                self.process(result.items)
                if result.has_more:
                    self.cursor = replace(c, page=c.page + 1)
                elif not self.next_partition():
                    return "ok"
            self.save_cursor()
        return "ok"

    def next_partition(self) -> bool:
        """Pasa a la partición siguiente; en la última cierra la vuelta y devuelve `False`."""
        c = self.cursor
        if c.partition_idx + 1 < len(c.partitions):
            self.cursor = replace(c, partition_idx=c.partition_idx + 1, page=0)
            return True
        self.finish_sweep()
        return False

    # ───────────── Fuentes sembradas con EAN (spec de Mercado Libre §1.3)

    def seeded(self, src: EanCatalogSource) -> CrawlStatus:
        """Relee lo seguido, busca EAN nuevos y, con lo que quede de la corrida, relee más."""
        self.refresh(self.cap * self.deps.budget.hot_share_bp // 10_000)
        if self.seeds_allowed():
            self.seed(src)
        self.refresh(self.cap)
        return "ok"

    def refresh(self, limit: int) -> None:
        """Lo seguido que no se pidió en `REFRESH_AFTER`, primero lo pedido hace más tiempo."""
        room = limit - self.http.used
        if room <= 0 or not self.time_left():
            return
        before = self.now - REFRESH_AFTER
        off = self.topics_in("off")  # no puede alertar: vence con la retención
        due = db.catalog_refresh_items(self.conn, self.code, before, room, off)
        for i in range(0, len(due), SEED_CHUNK):
            if self.http.used >= limit or not self.time_left():
                return
            self.check_breaker()
            self.batched(partial(self.read_tracked, due[i : i + SEED_CHUNK], limit))

    def read_tracked(self, chunk: Sequence[db.TrackedItem], limit: int, batch: _Batch) -> None:
        src = self.deps.source
        for t in chunk:
            if self.http.used >= limit or not self.time_left():
                return
            with self.attempt(partial(batch.checked.append, t.external_id)):
                read = partial(src.fetch_catalog_items, self.ctx, [t.external_id])
                got = self.guarded(read, item=True)
            batch.checked.append(t.external_id)  # con o sin precio, o fallida: vuelve en 6 h
            batch.add(got or (), t.ean, t.topic)

    def seeds_allowed(self) -> bool:
        """Las semillas paran con la BD casi llena o con el tope de productos seguidos."""
        cap = self.deps.max_items
        if cap is not None:
            if self.stored is None:
                self.stored = db.count_catalog_items(self.conn, self.code)
            if self.stored >= cap:
                return False
        return not db.bot_state(self.conn).discovery_paused

    def seed(self, src: EanCatalogSource) -> None:
        """EAN de los temas en tarjeta que la fuente no sigue, del más caro al más barato, por
        ventanas desde la marca de la corrida anterior (ADR 0019). La marca avanza solo con la
        ventana terminada: una cortada se relee y lo ya buscado se salta."""
        cards = self.topics_in("card")
        floor = self.deps.params.glob.min_price[Currency.COP]  # el índice pone su piso
        try:
            for _ in range(SEED_WINDOWS):
                if not self.time_left() or not self.seeds_allowed():
                    return
                window = db.ean_seed_window(
                    self.conn, self.code, cards, floor, self.cursor.seed_after, SEED_WINDOW
                )
                for i in range(0, len(window.seeds), SEED_CHUNK):
                    if not self.time_left() or not self.seeds_allowed():
                        return
                    self.check_breaker()
                    self.batched(partial(self.read_seeds, src, window.seeds[i : i + SEED_CHUNK]))
                if not self.time_left():
                    return  # `read_seeds` pudo dejar semillas sin buscar
                self.cursor = replace(self.cursor, seed_after=window.after)
                self.save_cursor()
                if window.after is None:
                    return  # se acabó el catálogo: la próxima corrida empieza por el más caro
        finally:
            event(
                log,
                "crawl_seeds",
                source=self.code,
                count=self.seeds_searched,
                found=self.seeds_found,
            )

    def read_seeds(self, src: EanCatalogSource, chunk: Sequence[db.EanSeed], batch: _Batch) -> None:
        """Busca cada EAN y lee una sola vez cada producto nuevo, con el EAN y el tema de su
        semilla. Una semilla se anota cuando termina: si la corrida para antes, se repite."""
        hits: list[tuple[db.EanSeed, str]] = []
        for s in chunk:
            if not gtin_ok(s.ean):  # código interno o roto: ningún catálogo lo tiene
                batch.lookups.append((s.ean, None))
                continue
            if not self.time_left():
                return
            with self.attempt(partial(batch.lookups.append, (s.ean, None))):
                found = self.guarded(partial(src.find_by_ean, self.ctx, s.ean), item=True)
            if found is None:  # no está, o la búsqueda falló
                batch.lookups.append((s.ean, None))
            else:
                hits.append((s, found))
        ids = [p for _, p in hits]
        seen = set(db.load_catalog_states(self.conn, self.code, ids)) if ids else set()
        for s, product in hits:
            if product not in seen:
                if not self.time_left():
                    return
                with self.attempt(partial(batch.lookups.append, (s.ean, product))):
                    read = partial(src.fetch_catalog_items, self.ctx, [product])
                    got = self.guarded(read, item=True) or ()
                seen.add(product)
                batch.add(got, s.ean, s.topic)
                batch.new += len(got)
            batch.lookups.append((s.ean, product))

    @contextmanager
    def attempt(self, done: Callable[[], None]) -> Iterator[None]:
        """Un producto o EAN que se pide: si la corrida para porque esa petición falló, `done` lo
        da por pedido, para que uno roto no vuelva primero en cada corrida."""
        try:
            yield
        except _Stop as stop:
            if stop.failed:
                done()
            raise

    def batched(self, fill: Callable[[_Batch], None]) -> None:
        """Llena un lote y lo guarda; si la corrida para, guarda lo hecho sin confirmar nada."""
        batch = _Batch()
        try:
            fill(batch)
        except _Stop:
            self.save_batch(batch, confirm=False)
            raise
        self.save_batch(batch, confirm=True)

    def save_batch(self, batch: _Batch, *, confirm: bool) -> None:
        db.record_ean_lookups(self.conn, self.code, batch.lookups, self.now)
        db.mark_catalog_checked(self.conn, self.code, batch.checked, self.now)
        self.seeds_searched += len(batch.lookups)
        self.seeds_found += batch.new
        self.process(batch.obs, batch.topics, confirm=confirm)

    def wanted(self, parts: Sequence[CatalogPartition]) -> tuple[str, ...]:
        """Claves de las particiones que entran en el perfil de temas (ADR 0013)."""
        rules, params = self.deps.topics.rules, self.deps.topics.params
        keys = tuple(p.key for p in parts if crawl_wanted(rules, params, self.code, p.path))
        if skipped := len(parts) - len(keys):
            event(log, "crawl_partitions_skipped", source=self.code, count=skipped)
        return keys

    def finish_sweep(self) -> None:
        started = self.cursor.sweep_started_at or self.now
        self.cursor = replace(
            self.cursor,
            partitions=(),
            partition_idx=0,
            page=0,
            last_sweep_s=int((self.now - started).total_seconds()),
        )
        self.save_cursor()

    def guarded[R](self, call: Callable[[], R], *, item: bool = False) -> R | None:
        """Ejecuta una petición de la fuente; `None` si la página no se pudo leer.

        Un error pasajero (red, 5xx) repite la misma petición tras una pausa, hasta
        `UNAVAILABLE_TRIES` veces; después la corrida para y la próxima sigue desde esa página.
        `PARSE_STOP` páginas ilegibles seguidas también la paran. Una lectura buena tras una falla,
        de esta corrida o de la anterior, se lo dice al breaker: así cuenta solo las seguidas y no
        las sueltas entre miles.

        Con `item`, la petición es de un solo producto o EAN (fuente sembrada): un error propio de
        ese producto (ilegible, 4xx) lo salta en vez de parar la corrida.
        """
        for attempt in range(1, UNAVAILABLE_TRIES + 1):
            try:
                result = call()
            except ParseError as exc:
                self.log_error(exc)
                self.fail_streak += 1
                self.breaker_event(BreakerEvent.PARSE_ERROR)
                if self.fail_streak >= PARSE_STOP:
                    raise _Stop("partial", failed=True) from None
                return None
            except BudgetExhausted:
                raise _Stop("ok") from None
            except HardBlock as exc:
                self.log_error(exc)
                self.breaker_event(BreakerEvent.HARD_BLOCK)
                raise _Stop("blocked", failed=True) from None
            except SourceError as exc:
                self.log_error(exc)
                if exc.code != QUOTA:  # la cuota vuelve sola mañana: no cuenta para el breaker
                    self.breaker_event(BreakerEvent.UNAVAILABLE)
                if self.can_retry(exc, attempt):
                    self.deps.sleep(UNAVAILABLE_PAUSE_S)
                    continue
                if item and self.skips(exc):
                    self.fail_streak += 1
                    if self.fail_streak < PARSE_STOP:
                        return None
                failed = exc.code not in ("deadline", QUOTA)
                failed = failed and not isinstance(exc, CredentialUnavailable)
                raise _Stop("partial", failed=failed) from None
            if self.breaker.consecutive_unavailable or self.breaker.consecutive_parse:
                self.breaker_event(BreakerEvent.OK)  # sus fallas ya no son seguidas
            self.fail_streak = 0
            self.ok_pages += 1
            return result
        raise AssertionError("inalcanzable")  # el último intento retorna o para la corrida

    def skips(self, exc: SourceError) -> bool:
        """Un error de un solo producto (4xx, 404, demasiado grande): no un corte, la cuota, las
        credenciales ni un breaker que ya se abrió."""
        return (
            isinstance(exc, (Unavailable, NotFound))
            and exc.code not in TRANSIENT_CODES
            and exc.code != QUOTA
            and effective_state(self.breaker, self.now) != "open"
        )

    def can_retry(self, exc: SourceError, attempt: int) -> bool:
        """Solo un corte pasajero, con intentos, breaker cerrado y tiempo para la pausa."""
        return (
            isinstance(exc, Unavailable)
            and exc.code in TRANSIENT_CODES
            and attempt < UNAVAILABLE_TRIES
            and effective_state(self.breaker, self.now) != "open"
            and self.deps.monotonic() + UNAVAILABLE_PAUSE_S < self.end
        )

    def log_error(self, exc: ParseError | SourceError) -> None:
        status = exc.http_status if isinstance(exc, SourceError) else None
        event(
            log,
            "source_error",
            logging.WARNING,
            source=self.code,
            code=exc.code,
            http_status=status,
        )

    def breaker_event(self, ev: BreakerEvent) -> None:
        """Transición atómica sobre la fila de la BD: el ciclo de la v1 escribe la misma fila."""
        with self.conn.transaction():
            current = db.load_breaker_for_update(self.conn, self.code) or self.breaker
            self.breaker = breaker_transition(current, ev, self.now, self.deps.rnd)
            db.save_breaker(self.conn, self.code, self.breaker)

    def check_breaker(self) -> None:
        """Si otro proceso abrió el breaker durante la corrida, el rastreo para."""
        current = db.load_breaker_for_update(self.conn, self.code)
        if current is not None and effective_state(current, self.now) == "open":
            self.breaker = current
            raise _Stop("blocked")

    def save_cursor(self) -> None:
        db.save_cursor(self.conn, self.with_requests())

    def with_requests(self) -> db.CrawlCursor:
        return replace(
            self.cursor,
            last_run_at=self.now,
            day_requests=self.day_base + self.http.used,
        )

    # ───────────── Detección

    def process(
        self,
        items: Sequence[CatalogObservation],
        topics: Mapping[str, str] | None = None,
        *,
        confirm: bool = True,
    ) -> None:
        """Detecta, guarda y confirma. `topics` da el tema de cada producto de una fuente
        sembrada; `confirm=False` guarda sin pedir nada a la fuente (la corrida está parando)."""
        if not items:
            return
        self.pages += 1
        self.items += len(items)
        params, glob = self.deps.topics.params, self.deps.params.glob
        tags = {o.external_id: (self.topic_of(o, topics), self.interest_of(o)) for o in items}
        inside = {ext for ext, tag in tags.items() if self.in_profile(*tag)}
        self.off_profile += sum(o.external_id not in inside for o in items)
        if self.deps.max_items is not None:  # con tope, lo que no puede salir deja su lugar
            gone = db.delete_catalog_items(self.conn, self.code, tags.keys() - inside)
            self.stored = None if self.stored is None else self.stored - gone
        if not inside:
            return
        read = [(o.external_id, o.price.minor) for o in items if o.external_id in inside]
        states = db.load_catalog_page(self.conn, self.code, read, self.now)
        # Lo guardado que no cambió no está en `states`: ni se trabaja ni se escribe (ADR 0024).
        work = self.within_cap([o for o in items if o.external_id in states], states)
        peers = self.model_peers(work, items)
        rows: dict[str, db.CatalogRow] = {}
        found: list[_Found] = []
        for o in work:
            topic, interest = tags[o.external_id]
            prev = states[o.external_id]
            state, cand, changed = observe(
                prev, o, self.now, params[topic], glob, floors=interest is None
            )
            currency = o.price.currency.value
            rows[o.external_id] = db.CatalogRow(
                o.external_id, o.ean, topic, currency, state, o.model_key
            )
            self.changes += int(changed)
            if is_service_title(o.title):  # garantías y servicios no son ofertas
                continue
            best = self.best_candidate(prev, o, cand, peers, topic, interest)
            if best is not None and self.carded(o, topic, interest):
                found.append(best)
        fresh = _cheapest_per_model([f for f in found if not self.duplicate(f)])
        # Un candidato no mueve su estado hasta que la confirmación responda: si falla por red,
        # bloqueo o corte, la próxima lectura lo vuelve a detectar (revisión final, hallazgo 2).
        real = {f.obs.external_id: rows[f.obs.external_id] for f in fresh}
        for ext, row in real.items():
            prev = states[ext]
            if prev is not None:
                rows[ext] = replace(row, state=prev)
        db.save_catalog_page(self.conn, self.code, list(rows.values()), self.now)
        if fresh and confirm:
            self.confirm(fresh, real)

    def in_profile(self, topic: str, interest: str | None) -> bool:
        """¿Puede ir algún día en tarjeta? Un interés salta el perfil de temas y eBay sale solo con
        uno (ADR 0023). Lo que no puede, ni se guarda (ADR 0024)."""
        if self.code == EBAY and self.deps.params.ebay.interest_only:
            return interest is not None
        return interest is not None or self.deps.topics.params[topic].mode == "card"

    def carded(self, o: CatalogObservation, topic: str, interest: str | None) -> bool:
        """¿Va en tarjeta a este precio? Bajo el mínimo de eBay se guarda igual: cuenta para la
        mediana de su modelo."""
        floor = self.deps.params.ebay.min_card_usd if self.code == EBAY else 0
        return o.price.minor >= floor and self.in_profile(topic, interest)

    def interest_of(self, o: CatalogObservation) -> str | None:
        hit = match_interest(o.title or "", self.deps.interests)
        return hit.name if hit is not None else None

    def topic_of(self, o: CatalogObservation, topics: Mapping[str, str] | None) -> str:
        """El tema dado (semilla o fila) si sigue en el perfil; si no, el de la ruta."""
        given = topics.get(o.external_id) if topics else None
        if given is not None and given in self.deps.topics.params:
            return given
        return assign_topic(self.deps.topics.rules, self.code, o.category_path)

    def within_cap(
        self, items: Sequence[CatalogObservation], states: Mapping[str, CatalogState | None]
    ) -> Sequence[CatalogObservation]:
        """Con el tope alcanzado solo se actualizan las publicaciones ya guardadas.

        Se cuenta una vez por corrida y se suman las nuevas de cada página.
        """
        cap = self.deps.max_items
        if cap is None:
            return items
        if self.stored is None:
            self.stored = db.count_catalog_items(self.conn, self.code)
        if self.stored >= cap:
            return [o for o in items if states[o.external_id] is not None]
        self.stored += sum(1 for o in items if states[o.external_id] is None)
        return items

    def model_peers(
        self, items: Sequence[CatalogObservation], page: Sequence[CatalogObservation]
    ) -> dict[str, list[tuple[str, int]]]:
        """Pares guardados de los modelos de `items` más los de toda la página, con el precio de la
        página: las publicaciones de un modelo suelen salir juntas, así que la primera lectura de
        una categoría también compara."""
        keys = sorted({o.model_key for o in items if o.model_key is not None})
        stored = db.model_peer_prices(self.conn, self.code, keys, self.now - MODEL_WINDOW)
        merged = {k: dict(stored.get(k, ())) for k in keys}
        for o in page:
            if o.model_key is not None and o.model_key in merged:
                merged[o.model_key][o.external_id] = o.price.minor
        return {k: list(v.items()) for k, v in merged.items()}

    def best_candidate(
        self,
        prev: CatalogState | None,
        o: CatalogObservation,
        cand: CatalogCandidate | None,
        peers: Mapping[str, list[tuple[str, int]]],
        topic: str,
        interest: str | None = None,
    ) -> _Found | None:
        """Bajada de la misma publicación (§4.1) o precio bajo frente al modelo (§4.2): gana la
        de mayor descuento. Con un interés no se exigen el precio ni el ahorro mínimos."""
        best = _Found(o, cand, topic, interest=interest) if cand is not None else None
        if o.model_key is None:
            return best
        prices = [p for ext, p in peers.get(o.model_key, []) if ext != o.external_id]
        params = self.deps.topics.params[topic]
        glob = self.deps.params.glob
        model = model_candidate(prev, self.now, o, prices, params, glob, floors=interest is None)
        if model is not None and (best is None or model.drop_bp > best.candidate.drop_bp):
            return _Found(o, model, topic, len(prices), interest)
        return best

    def duplicate(self, f: _Found) -> bool:
        if f.obs.model_key is not None and db.recent_alert_for_model(
            self.conn,
            self.code,
            f.obs.model_key,
            f.obs.price.minor,
            self.now - EAN_WINDOW,
            exclude_external_id=f.obs.external_id,
        ):
            event(log, "catalog_skip", source=self.code, code="model_duplicate")
            return True
        if f.obs.ean is None:
            return False
        dup = db.recent_alert_for_ean(
            self.conn,
            f.obs.ean,
            f.obs.price.currency.value,
            f.obs.price.minor,
            self.now - EAN_WINDOW,
            exclude_source=self.code,
        )
        if dup:
            event(log, "catalog_skip", source=self.code, code="ean_duplicate")
        return dup

    # ───────────── Confirmación y alerta (spec §4)

    def confirm(self, found: Sequence[_Found], real: Mapping[str, db.CatalogRow]) -> None:
        src = self.deps.source
        refs = [ListingRef(self.code, f.obs.external_id) for f in found]
        outcomes = self.guarded(lambda: src.fetch_catalog_listings(self.ctx, refs))
        if outcomes is None:
            return
        by_ext = {
            (o.offer.ref if isinstance(o, ListingFound) else o.ref).external_id: o for o in outcomes
        }
        settled = [
            f
            for f in found
            if f.obs.external_id in by_ext
            and not isinstance(by_ext[f.obs.external_id], ListingFailed)
        ]
        offers = {o.offer.ref.external_id: o.offer for o in outcomes if isinstance(o, ListingFound)}
        ok = [f for f in settled if self.accepts(f, offers.get(f.obs.external_id))]
        rejected = [real[f.obs.external_id] for f in settled if f not in ok]
        db.save_catalog_page(self.conn, self.code, rejected, self.now)
        if not ok:
            return
        ids = [f.obs.external_id for f in ok]
        facts = self.guarded(lambda: src.fetch_card_facts(self.ctx, ids)) or {}
        for f in ok:
            self.alert(f, offers[f.obs.external_id], facts.get(f.obs.external_id))
            db.save_catalog_page(self.conn, self.code, [real[f.obs.external_id]], self.now)

    def accepts(self, f: _Found, raw: Offer | None) -> bool:
        reason = None
        offer = None
        if raw is None:
            reason = "gone"
        else:
            try:
                offer = check_offer(raw, self.deps.source.descriptor.currency, None)
            except ParseError:
                reason = "guard"
        if offer is not None:
            price = offer.price.minor if offer.price is not None else None
            p = f.candidate.price.minor
            cat = self.category(f.topic)
            allowed = self.deps.params.categories[cat].allow_marketplace
            if not offer.in_stock or price is None:
                reason = "out_of_stock"
            elif abs(price - p) * 100 > p * CONFIRM_TOL_PCT:
                reason = "price_mismatch"
            elif offer.seller_class is SellerClass.MARKETPLACE and not allowed:
                reason = "seller"
        if reason is not None:
            event(log, "catalog_reject", source=self.code, code=reason)
        return reason is None

    def category(self, topic: str) -> str:
        return self.deps.topics.params[topic].category

    def alert(self, f: _Found, offer: Offer, facts: CardFacts | None) -> None:
        d = self.deps.source.descriptor
        cand = f.candidate
        kind = cand.kind
        url = facts.url if facts else f"https://{sorted(d.hosts)[0]}{offer.url_path or '/'}"
        title = facts.title if facts and facts.title else offer.title
        topic: TopicParams = self.deps.topics.params[f.topic]
        price = cand.price.minor
        with self.conn.transaction():
            prev = db.upsert_listing(self.conn, offer, topic.category, url, self.now)
            obs = Observation(
                self.now,
                price,
                offer.list_price.minor if offer.list_price else None,
                True,
                offer.seller_class,
                offer.unit_key,
            )
            status = SegmentStatus.GLITCH if kind is AlertKind.PRICE_ERROR else SegmentStatus.OPEN
            seg = db.write_sample(self.conn, prev.id, obs, status, SAMPLE_GAP)
            muted = _later(prev.muted_until, db.global_muted_until(self.conn))
            delivery: Literal["new", "muted"] = (
                "muted" if muted is not None and muted > self.now else "new"
            )
            alert_id = db.insert_alert(
                self.conn,
                db.NewAlert(
                    listing_id=prev.id,
                    segment_started_at=seg.started_at,
                    watch_id=None,
                    kind=kind,
                    maturity=Maturity.WARM if kind is AlertKind.CATALOG_DROP else Maturity.COLD,
                    price_minor=price,
                    reference_minor=cand.usual.minor,
                    real_saving_bp=cand.drop_bp,
                    advertised_saving_bp=None,
                    flags=(),
                    delivery=delivery,
                    observed_at=self.now,
                ),
            )
            db.mark_catalog_alert(self.conn, self.code, f.obs.external_id, price, self.now)
            if alert_id is None or delivery != "new":
                return
            card = _card(self.code, f.topic, title, url, facts, cand, f.peers, f.interest)
            # Con el tope del interés lleno, lo que también saldría sin él usa el de la tienda.
            alone = self.carded(f.obs, f.topic, None) and meets_floors(cand, self.deps.params.glob)
            slot = Slot(self.code, f.topic, kind, cand.drop_bp, f.interest, alone)
            cards, per_interest = self.deps.params.daily_cards, self.deps.interest_cap
            line = held_catalog_line(card)
            if not admit(self.conn, slot, self.now, cards, line, per_interest):
                db.mark_alert_held(self.conn, alert_id)  # va al resumen de la noche
                return
            msg = render_catalog_alert(card, prev.id, topic.title)
            is_error = kind is AlertKind.PRICE_ERROR
            outbox_id = db.enqueue(
                self.conn,
                "alert",
                msg.html,
                priority=0 if is_error else max(2, 9 - cand.drop_bp // 1000),
                dedup_key=f"cat:{alert_id}",
                now=self.now,
                ttl=ALERT_TTL,
                reply_markup=reply_markup(msg.buttons),
                topic=ERRORS_TOPIC if is_error else f.topic,
                card=card,
            )
            db.mark_alerts_queued(self.conn, [alert_id], outbox_id)
            if is_error and self.deps.params.forum_topics:
                db.enqueue(
                    self.conn,
                    "alert",
                    _error_line(self.code, title, cand, prev.id),
                    priority=0,
                    dedup_key=f"pe-line:{alert_id}",
                    now=self.now,
                    ttl=ALERT_TTL,
                    topic=f.topic,
                )
        self.alerts += 1


def _cheapest_per_model(found: Sequence[_Found]) -> list[_Found]:
    """Dos publicaciones del mismo modelo en una página alertan una sola vez: la más barata."""
    best: dict[str, _Found] = {}
    out: list[_Found] = []
    for f in found:
        key = f.obs.model_key
        if key is None:
            out.append(f)
        elif key not in best or f.obs.price.minor < best[key].obs.price.minor:
            best[key] = f
    return out + list(best.values())


def _later(a: datetime | None, b: datetime | None) -> datetime | None:
    if a is None or b is None:
        return a or b
    return max(a, b)


def _card(
    store: str,
    topic: str,
    title: str,
    url: str,
    facts: CardFacts | None,
    cand: CatalogCandidate,
    peers: int = 0,
    interest: str | None = None,
) -> dict[str, Any]:
    if peers:
        label = f"Mediana de {peers} publicaciones del mismo modelo"
    else:
        label = facts.reference_label if facts else "Antes"
    return {
        "store": store,
        "topic": topic,
        "title": title,
        "url": url,
        "image_url": facts.image_url if facts else None,
        "price_minor": cand.price.minor,
        "usual_minor": cand.usual.minor,
        "currency": cand.price.currency.value,
        "drop_bp": cand.drop_bp,
        "min_days": cand.min_days,
        "kind": cand.kind.value,
        "reference_label": label,
        "note": facts.note if facts else None,
        "peers": peers,
        "interest": interest,
    }


def _error_line(store: str, title: str, cand: CatalogCandidate, listing_id: int) -> str:
    return (
        f"🔥 Posible error de precio en {esc(source_name(store))}: "
        f"<b>{esc(truncate(title, 120))}</b> a <b>{format_money(cand.price)}</b> "
        f"(antes {format_money(cand.usual)}). Detalle en «Errores de precio» · L{listing_id}"
    )


def crawl_max_items(code: str, params: AppParams) -> int | None:
    """Tope de publicaciones guardadas (eBay) o seguidas (Mercado Libre); las demás no tienen."""
    if code == EBAY:
        return params.ebay.max_items
    return params.meli.max_items if code == "mercadolibre" else None


def run_crawl(deps: CrawlDeps, now: datetime, minutes: int) -> CrawlResult:
    return _run_crawl(deps, now, deps.monotonic() + minutes * 60)


def run_crawl_reconnecting(
    deps: CrawlDeps, now: datetime, minutes: int, reconnect: Callable[[], psycopg.Connection]
) -> CrawlResult:
    """Corrida que sobrevive a una caída de la BD (el pooler de Supabase corta conexiones).

    Tras la caída espera, abre otra conexión y sigue desde el cursor guardado, con el mismo
    holder del lease y el mismo límite de tiempo; a la tercera caída la corrida se rinde.
    Cierra las conexiones que abre; la primera es de quien llama.
    """
    end = deps.monotonic() + minutes * 60
    opened: list[psycopg.Connection] = []
    try:
        for attempt in range(1, DB_RECONNECTS + 2):
            try:
                return _run_crawl(deps, now, end)
            except psycopg.OperationalError as exc:
                if attempt > DB_RECONNECTS or deps.monotonic() + DB_RECONNECT_PAUSE_S >= end:
                    raise
                event(
                    log,
                    "db_reconnect",
                    logging.WARNING,
                    source=deps.source.descriptor.code,
                    count=attempt,
                    error=type(exc).__name__,  # QueryCanceled: una consulta pasó el timeout
                )
                deps.sleep(DB_RECONNECT_PAUSE_S)
                opened.append(reconnect())
                deps = replace(deps, conn=opened[-1])
        raise AssertionError("inalcanzable")
    finally:
        for conn in opened:
            conn.close()


def _run_crawl(deps: CrawlDeps, now: datetime, end: float) -> CrawlResult:
    code = deps.source.descriptor.code
    if db.schema_version(deps.conn) != db.SCHEMA_VERSION:  # el ciclo ya avisa de la migración
        return _skipped(code, "skipped_schema")
    breaker = db.load_breakers(deps.conn).get(code)
    if breaker is None or (code in PAUSED_BY_SIZE and db.bot_state(deps.conn).discovery_paused):
        return _skipped(code, "disabled")
    if effective_state(breaker, now) == "open":
        return _skipped(code, "breaker_open")
    if not db.acquire_crawl_lease(deps.conn, code, deps.holder, now, LEASE_TTL):
        return _skipped(code, "skipped_locked")
    # Sin canario el ciclo cierra el breaker sin probar nada: dentro de las 24 h del último disparo
    # (`trips` > 0) la corrida sigue siendo la prueba.
    probe = effective_state(breaker, now) == "half_open" or (
        breaker.trips > 0
        and breaker.last_trip_at is not None
        and now - breaker.last_trip_at < TRIPS_RESET
    )
    run = _Run(deps, now, end, breaker)
    try:
        try:
            status = run.run()
        except _Stop as stop:
            status = stop.status
        if probe and status == "blocked":  # la prueba tras el backoff reabre el breaker sin rojo
            status = "breaker_open"
        if status == "ok" and run.ok_pages:
            run.breaker_event(BreakerEvent.OK)
        db.save_cursor(deps.conn, run.with_requests())
    finally:
        db.release_crawl_lease(deps.conn, code, deps.holder)
    result = CrawlResult(status, run.pages, run.items, run.changes, run.alerts, run.http.used)
    event(
        log,
        "crawl_done",
        source=code,
        status=status,
        requests=result.requests,
        alerts=result.alerts,
        count=result.items,
        skipped=run.off_profile,
    )
    return result


def _skipped(code: str, status: CrawlStatus) -> CrawlResult:
    """Corrida que no pidió nada: el log dice por qué."""
    event(log, "crawl_done", source=code, status=status, requests=0)
    return CrawlResult(status, 0, 0, 0, 0, 0)
