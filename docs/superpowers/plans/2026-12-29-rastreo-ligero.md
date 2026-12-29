# Rastreo ligero: plan de implementación (PR 2)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** que el rastreo pueda ir al 100 % de su ritmo dentro de los 5 GB de Supabase, y que eBay y Slickdeals dejen de trabarse solos.

**Architecture:** una consulta nueva (`load_catalog_page`) trae solo las filas del catálogo en las que `observe` puede hacer algo; el rastreo guarda solo lo que puede salir en tarjeta. En el ciclo, la salud de cada fuente se lee en una consulta, el plan no pide lo que va a descartar y el feed de Slickdeals se lee para todas sus búsquedas a la vez. Sin migración.

**Tech Stack:** Python 3.13, psycopg 3, pytest, Postgres 17.

**Spec:** `docs/superpowers/specs/2026-12-29-rastreo-ligero-design.md`

**Modo de ejecución:** Native (regla de David).

## Global Constraints

- Las alertas no cambian: la regla del «antes», del mínimo y de la mediana sigue en `domain/catalog.py`, y SQL solo filtra.
- Sin migración: `SCHEMA_VERSION` sigue en 21.
- Toda consulta del rastreo va por índice y acotada a la página (`statement_timeout` de 15 s, 250 IOPS).
- Dinero en enteros de unidad menor; fechas UTC; el reloj llega como `now`. Logs solo con campos de `ALLOWED_FIELDS`.
- Textos y comentarios en español, identificadores en inglés. Commits `tipo(alcance): descripción`.
- Una prueba que falla antes de cada cambio de comportamiento; las de BD, `@pytest.mark.integration`.

## Review Focus

1. Un producto quieto que baja de precio después de varios días sin escribirse: debe alertar igual que hoy, con su «antes» y su mínimo. → Tarea 2.
2. La confirmación de una bajada falla por red: la siguiente lectura la vuelve a detectar. → Tarea 2 (ya hay prueba; debe seguir verde).
3. Un producto que la tienda muestra en dos categorías, una de un tema apagado: no pierde su histórico. → Tarea 3.
4. Una tienda sin canario que se bloquea: su salud pasa a mala y vuelve a sana sola. → Tarea 5.
5. El RSS de Slickdeals falla: las 40 búsquedas se reprograman juntas y sin duplicar peticiones. → Tarea 6.

---

### Task 1: ADR y consulta de la página del catálogo

**Files:** Create `docs/decisions/0024-traer-de-la-base-solo-lo-que-pide-trabajo.md`; Modify `src/discountz/infra/db.py` (junto a `load_catalog_states`); Test `tests/integration/test_catalog_db.py`.

**Interfaces:**
- Consumes: `observe`, `MIN_READS`, `STABLE_FOR` de `discountz.domain.catalog`; `CATALOG_SEEN_STEP`.
- Produces: `db.load_catalog_page(conn, source: str, seen: Sequence[tuple[str, int]], now: datetime) -> dict[str, CatalogState | None]`: estado = guardado que pide trabajo; `None` = nuevo; clave ausente = guardado y quieto.

- [ ] ADR 0024: contexto con las cifras del spec §1, decisión (§4.1 y §4.2), enfoques del §3 con el spike, y «Cuándo revisar».
- [ ] Prueba que falla, `test_page_brings_only_what_the_rule_would_move`: guarda las 144 combinaciones de precio (igual, distinto) × «antes» (ninguno, igual, otro) × lecturas (1, 2, 5) × `stable_since` (hace 1 h, hace 25 h) × última vista (hace 1 h, hace 25 h) × `model_key` (no, sí) y pide todas en una llamada. Para cada una calcula con `observe` si cambia algo que se use: candidato, precio, «antes», mínimo, o lecturas por debajo de `MIN_READS`; una fila vuelve si y solo si cambia algo de eso, tiene modelo o toca renovar `last_seen_at`. Lo que vuelve es igual a `load_catalog_states`.
- [ ] Pruebas cortas: `test_page_marks_new_products_with_none`, `test_page_without_products_is_empty`, `test_page_ignores_other_sources`.
- [ ] Correr y ver que fallan por `AttributeError: load_catalog_page`.
- [ ] Implementar con `unnest(%s::text[], %s::bigint[]) LEFT JOIN catalog_item`, en binario; `price_minor` nulo en la fila unida ⇒ `None`.
- [ ] Verde y commit `perf(rastreo): consulta que trae solo lo que cambió de una página`.

### Task 2: el rastreo no reescribe lo quieto

**Files:** Modify `src/discountz/app/crawl.py` (`process`, `within_cap`); Test `tests/integration/test_crawl.py`.

**Interfaces:** Consumes: `db.load_catalog_page` (Tarea 1). Produces: `within_cap(items, states: Mapping[str, CatalogState | None])`, donde «nuevo» es `states[id] is None`.

- [ ] Pruebas que fallan: `test_crawl_leaves_what_did_not_change_alone` (producto sembrado con 20 lecturas; una corrida con el mismo precio deja `reads_at_price = 20` y cuenta `items == 1`; otra, un día después, mueve `last_seen_at`).
- [ ] Prueba de guarda, `test_drop_after_quiet_reads_still_alerts`: tres corridas al mismo precio en el mismo día y luego la bajada ⇒ 1 alerta con el «antes» sembrado.
- [ ] `process`: contar `self.items` con todo lo leído, pedir la página con `load_catalog_page` y seguir solo con lo que vuelve.
- [ ] Verde (`test_crawl*.py`, `test_ebay_crawl.py`) y commit `perf(rastreo): lo que no cambió ni se trae ni se escribe`.

### Task 3: guardar solo lo que puede salir en tarjeta

**Files:** Modify `src/discountz/app/crawl.py` (`process`, `carded`, `model_peers`), `src/discountz/infra/db.py`; Test `tests/integration/test_crawl.py`, `tests/integration/test_catalog_db.py`.

**Interfaces:**
- Produces: `_Run.in_profile(topic: str, interest: str | None) -> bool`; `db.delete_catalog_items(conn, source: str, external_ids: Sequence[str]) -> int`.
- `model_peers(items, page)`: claves de `items`, precios de toda la página.

- [ ] Pruebas que fallan: `test_ebay_does_not_store_what_no_interest_asks_for` (dos publicaciones nuevas, una coincide ⇒ 1 fila); `test_ebay_drops_stored_listings_without_an_interest` (tope lleno de publicaciones sin interés: al verlas se borran y en la página siguiente entra la nueva que sí coincide); `test_page_listings_outside_the_profile_still_count_as_peers` (cinco sin interés y una con interés del mismo modelo, más barata ⇒ `MODEL_LOW` con 5 pares); `test_product_in_an_off_category_keeps_its_history` (Éxito, sembrado, leído con ruta de Belleza ⇒ la fila no cambia ni se borra).
- [ ] Ajustar `test_drop_in_a_non_card_topic_is_not_confirmed` y `test_ebay_without_an_interest_neither_alerts_nor_spends_quota`: ya no guardan el precio nuevo.
- [ ] `in_profile`: con interés, sí; si no, tema en `card` y que la fuente no sea eBay con `interest_only`. `carded` = `in_profile` más el precio mínimo de eBay. `off_profile` cuenta lo leído fuera del perfil y los candidatos bajo ese mínimo.
- [ ] Borrar lo ya guardado solo con tope (`max_items`), y restarlo de `self.stored`.
- [ ] Verde y commit `perf(ebay): guarda solo lo que toca un interés`.

### Task 4: la salud de una fuente en una consulta

**Files:** Modify `src/discountz/domain/health.py`, `src/discountz/infra/db.py`, `src/discountz/app/cycle.py` (`_close_source`); Test `tests/unit/test_health.py`, `tests/integration/test_db.py`.

**Interfaces:**
- Produces: `HealthWindow(requests, ok, soft_empty, confirm_mismatch, requests_6h, blocked_6h)`; `classify_health(window: HealthWindow, breaker, canary_in_range, consecutive_empty_searches) -> Health`; `db.source_health(conn, source, now) -> SourceHealthRow` con `health`, `notified_health`, `canary_ok`, `consecutive_empty` y `window`.
- Se borran `load_hour_stats` y `max_consecutive_empty`.

- [ ] Pruebas que fallan: las de `classify_health` con `HealthWindow` (mismos casos y umbrales); `test_source_health_sums_the_last_24_and_6_hours` (horas en `T-24h`, `T-23h`, `T-6h`, `T-5h` y `T`: la primera no cuenta en 24 h y la tercera no cuenta en 6 h); `test_source_health_without_stats_is_zero`.
- [ ] Implementar con un `LEFT JOIN` agrupado por fuente y `FILTER` para las 6 horas.
- [ ] Verde y commit `perf(salud): la salud de cada fuente sale de una sola consulta`.

### Task 5: el plan pide solo lo que va a usar

**Files:** Modify `src/discountz/infra/db.py` (`load_plan_input`), `src/discountz/app/cycle.py` (`_work`), `src/discountz/app/crawl.py` (`guarded`); Test `tests/integration/test_db.py`, `tests/e2e/test_cycle.py`, `tests/integration/test_crawl.py`.

**Interfaces:** Produces: `load_plan_input(conn, now, budgets, events, canaries: Container[str]) -> PlanInput` (`canaries`: tiendas con canario configurado; reemplaza a `cycle`, que no se usaba).

- [ ] Pruebas que fallan: `test_plan_skips_the_canary_of_a_store_without_one` (Alkosto limpia ⇒ no está en `canaries_due`; con `trips = 1` ⇒ sí; Éxito con canario ⇒ sí); `test_plan_asks_nothing_of_a_source_with_the_breaker_open` (seguimiento y búsqueda vencidos: con el breaker abierto no vienen, entreabierto sí); `test_scattered_illegible_pages_do_not_open_the_breaker` (tres páginas ilegibles separadas por buenas ⇒ breaker cerrado y `consecutive_parse = 0`).
- [ ] Prueba de guarda, `test_store_without_canary_heals_by_itself`: Alkosto con el breaker vencido ⇒ el ciclo lo cierra y la salud queda `degraded`; 25 h después del bloqueo ⇒ `trips = 0` y `healthy`; el ciclo siguiente ya no la abre (sin fila nueva en `source_hourly_stat`).
- [ ] `guarded`: una lectura buena corta la racha también en las páginas (`attempt > 1 or self.fail_streak`).
- [ ] Verde y commit `perf(ciclo): el plan no pide lo que va a descartar`.

### Task 6: Slickdeals parejo todo el día

**Files:** Modify `src/discountz/app/collect.py` (`_feed`, `_search`), `src/discountz/infra/db.py`; Test `tests/e2e/test_cycle.py`.

**Interfaces:** Produces: `db.feed_searches(conn, source: str) -> list[SearchRow]`; `db.record_search_run(conn, search_ids: Sequence[int], now, next_at, *, result_count)`.

- [ ] Pruebas que fallan: `test_feed_serves_every_search_and_reschedules_them_together` (tres búsquedas, una vencida ⇒ una petición, la que no estaba vencida también encola su lead y las tres quedan con el mismo `next_run_at`); `test_feed_failure_reschedules_every_search_together` (RSS con 500 ⇒ mismo `next_run_at` y una falla en cada una).
- [ ] `_feed(r)` lee `feed_searches`; `_execute` deja de pasarle los ids.
- [ ] Verde y commit `fix(slickdeals): lee el feed todo el día, no solo de madrugada`.

### Task 7: cursores de canales en una consulta

**Files:** Modify `src/discountz/app/channels.py` (`due_channels`), `src/discountz/infra/db.py`; Test `tests/integration/test_channels.py`.

**Interfaces:** Produces: `db.channel_read_times(conn) -> dict[str, datetime]`.

- [ ] Pruebas que fallan: `test_channel_read_times_brings_every_cursor` (dos canales leídos ⇒ sus dos horas; uno sin leer no está) y `test_due_channels_asks_the_database_once` (con todos los canales encendidos, la conexión recibe una sola consulta y el resultado es el de hoy).
- [ ] Verde y commit `perf(canales): una consulta para saber qué canales tocan`.

### Task 8: documentación

**Files:** Modify `CLAUDE.md`, `docs/architecture.md`, `docs/estado.md`, `config/discountz.toml` (comentario de `max_items`).

- [ ] `CLAUDE.md`: 1-2 líneas en Egress y eBay. `architecture.md`: pasos 1, 3 y 4 de los flujos. `estado.md` reescrito.
- [ ] Verificación completa: `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run lint-imports && uv run pytest -q` y `uv run pytest -q -m integration`.
- [ ] Commit `docs: documenta el rastreo ligero`.
