# Menos basura y fuentes revividas: plan de implementación (PR 1)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** bajar de ~260 a ~105 ofertas al día quitando basura, revivir Éxito, Homecenter y DescuentosTech, y callar los avisos que no piden nada.

**Architecture:** la regla de mérito es una función pura (`domain/merit.py`) con sus listas en `config/topics.toml`; `app/channels.py` la aplica antes de buscar duplicados. Lo demás son arreglos puntuales en los adaptadores, el rastreo y los avisos. Sin migración.

**Tech Stack:** Python 3.13, psycopg 3, pydantic v2, pytest, Postgres 17.

**Spec:** `docs/superpowers/specs/2026-12-28-menos-basura-design.md`

**Modo de ejecución:** Native (regla de David).

## Global Constraints

- Dinero solo en enteros de unidad menor; porcentajes en `_bp`; fechas UTC; el reloj llega como `now`.
- `domain/` no importa psycopg, httpx ni pydantic. Capas `app → sources → infra → domain`.
- Logs: solo campos de `ALLOWED_FIELDS`; ni títulos ni precios.
- Textos y comentarios en español, identificadores en inglés. Commits `tipo(alcance): descripción`.
- Una prueba que falla antes de cada cambio de comportamiento; las de BD, `@pytest.mark.integration`.
- Las pruebas de mecánica no dependen de las listas que David edite: usan `tests/profiles.py`.

## Review Focus

1. Un interés de David con título raro (sin marca, barato, en tema apagado): debe salir. → Tarea 6.
2. Una marca pegada a otra palabra o con signos («Levi's», «NEW_BALANCE», «U.S. Polo»): cuenta como marca. → Tarea 5.
3. Dos publicaciones de modelos distintos con títulos parecidos y precios lejanos: no son la misma. → Tarea 6.
4. Un canal apagado varios días y vuelto a encender: no manda ofertas viejas de golpe. → Tarea 4.
5. Un canario con dos productos y uno agotado: sigue probando con el otro. → Tarea 1.

---

### Task 1: ADR y canario que tolera un producto agotado

**Files:** Create `docs/decisions/0023-regla-de-merito-para-las-ofertas.md`; Modify `src/discountz/app/collect.py` (`_canary`), `config/canaries.toml`; Test `tests/e2e/test_cycle.py`.

**Interfaces:** Produces: evento `canary status=ok|stale|out_of_range`.

- [ ] ADR 0023: enfoques, regla elegida y números del spec §1 a §3, con «Cuándo revisar».
- [ ] Pruebas que fallan: `test_sold_out_canary_keeps_the_source_healthy` (en stock `False` y sin precio ⇒ `source.canary_ok` es `true` y el breaker entreabierto queda `closed`); `test_gone_canary_is_stale`; `test_one_canary_in_range_and_one_sold_out_is_ok`; la que ya existe con precio fuera de rango sigue rota.
- [ ] `_canary`: `failed`/fuera de rango ⇒ `out_of_range`; `ListingGone` o sin precio ⇒ `stale` si nada falló; el estado nuevo solo va al log.
- [ ] Canarios nuevos de Éxito (leído por su API) y Pepe Ganga (de la BD), ±60 %.
- [ ] Verde y commit `fix(salud): un canario agotado ya no marca rota la tienda`.

### Task 2: el rastreo no se queda pegado

**Files:** Modify `src/discountz/app/crawl.py` (`sweep`, `guarded`), `src/discountz/sources/homecenter.py` (`fetch_catalog_page`); Test `tests/integration/test_crawl.py`, `tests/sources/test_homecenter.py`.

**Interfaces:** Produces: `_Run.next_partition() -> bool` (avanza la partición o cierra la vuelta; `False` si se acabó).

- [ ] Pruebas que fallan: `test_three_illegible_pages_move_to_the_next_partition` (tres `ParseError` seguidos ⇒ `partial` y el cursor en la partición 1, página 0); `test_illegible_last_partition_closes_the_sweep`; `test_redirect_past_the_last_page_ends_the_category` (302 con `currentpage=208` ⇒ `CatalogPage((), False)`); `test_redirect_on_the_first_page_is_an_error` (`ParseError`).
- [ ] Código y ajuste de las pruebas viejas que fijaban `page + 1` tras tres fallas.
- [ ] Verde y commit `fix(rastreo): una categoría ilegible ya no detiene toda la tienda`.

### Task 3: títulos y precios de los canales

**Files:** Modify `src/discountz/sources/telegram_channels.py`; Test `tests/sources/test_telegram_channels.py`; Create `tests/fixtures/telegram/publicaciones-raras.json` (publicaciones reales, solo texto).

**Interfaces:** Produces: `ChannelPost.local: bool = False` (la vende una tienda de Colombia en pesos).

- [ ] Prueba parametrizada que falla, con texto real → título, precio, moneda y cupón esperados: DescuentosTech en pesos, con «Pagando con Daviplata» y `COP$0` (ninguna); Clubgratis con «Cupón: X», «Son dos unidades», «Preventa», «Y seguir a la tienda», «Requiere suscripción», «Precio aplica», precio suelto y `2,422,260`; DescuentosHome con el título en el párrafo del precio y el anuncio de Prime (ninguna); cajitatech con asteriscos.
- [ ] `test_local_store_deals_are_marked` (COP en DescuentosTech, Clubgratis y cajitatech ⇒ `local`; OFERTU no).
- [ ] Código; las fixtures de páginas reales siguen iguales.
- [ ] Verde y commit `fix(canales): lee precios en pesos y deja de tomar avisos como título`.

### Task 4: cursor viejo de un canal

**Files:** Modify `src/discountz/app/channels.py` (`_run_one`); Test `tests/integration/test_channels.py`.

- [ ] Pruebas que fallan: `test_stale_cursor_reads_the_latest_page` (última lectura hace 7 h ⇒ `fetch_posts(ctx, None)`, el cursor salta al máximo, solo sale lo de menos de 6 h y con id mayor que el cursor); `test_recent_cursor_keeps_reading_after_it`.
- [ ] Código: `after = None` si `now - cursor.updated_at > MAX_AGE`.
- [ ] Verde y commit `fix(canales): un canal atascado vuelve a leer desde lo último`.

### Task 5: regla de mérito (dominio y configuración)

**Files:** Create `src/discountz/domain/merit.py`, `tests/unit/test_merit.py`, `tests/unit/test_merit_labels.py`, `tests/fixtures/topics/ofertas-merito.jsonl`; Modify `src/discountz/domain/interests.py` (hace públicas `phrase_words`, `contains_phrase`), `src/discountz/config.py` (`Topics.merit`), `config/topics.toml`, `tests/profiles.py` (sin reglas de mérito), `tests/unit/test_config.py`.

**Interfaces:**
- Produces: `Brand = tuple[str, ...]`; `TopicMerit(min_price: Mapping[Currency, int], brands: tuple[Brand, ...])`; `MeritRules(topics, unusable, excluded, min_score, brand_cards)` (vacía deja pasar todo); `is_unusable(title, rules) -> bool`; `brand_of(title, topic, rules) -> Brand | None`; `rejection(post, topic, mode, rules) -> str | None` con `topic_off | cheap | excluded | low_score | no_brand`.
- Produces: `ChannelPost.score: int | None = None`.

- [ ] Pruebas que fallan, una por motivo y borde: piso exacto pasa y un centavo menos no; pesos y dólares; «Levi's», «NEW_BALANCE», «U.S. Polo» dan marca y «Coachella» no da «Coach»; `local` no exige marca; `score=None` pasa y 29 no; regla vacía deja pasar todo.
- [ ] Conjunto etiquetado: ≥ 250 publicaciones reales con `sirve: true|false`; `test_merit_keeps_good_and_drops_junk` exige ≥ 90 % de basura fuera y ≥ 95 % de lo bueno dentro (con los intereses de la semilla).
- [ ] `load_topics` valida: temas conocidos, marca repetida en un tema ⇒ `ConfigError`.
- [ ] Verde y commit `feat(canales): regla de mérito con motivo para las ofertas`.

### Task 6: mérito, marcas y repetidas en el ciclo

**Files:** Modify `src/discountz/app/channels.py`, `src/discountz/infra/db.py`, `src/discountz/domain/community.py` (`find_duplicate`), `src/discountz/app/maintenance.py`; Test `tests/integration/test_channels.py`, `tests/integration/test_channels_db.py`, `tests/unit/test_community.py`.

**Interfaces:**
- Consumes: Tarea 5.
- Produces: `db.similar_channel_posts(conn, currency, price_minor, since) -> list[RecentPost]` (reemplaza `recent_channel_posts`; franja de ± 10 %, con `seen_at`); `db.count_brand_posts(conn, topic, brand, since) -> int`; `find_duplicate(post, recent, now) -> str | None`; `CHANNEL_POSTS_KEEP = 8 días`; evento `channel_filtered source= code= count=`.

- [ ] Pruebas que fallan: lo descartado queda `baseline` y no sale; un interés salta todo menos `unusable`; tercera tarjeta de la misma marca y tema en 24 h no sale y al día siguiente sí; repetida a los 3 días al mismo precio no sale, 5 % más barata sí, y a 40 % más cara sí (otro modelo); `low_score` no se marca y sale cuando sube; un ciclo sin candidatas no consulta repetidas.
- [ ] Código: sale `_Recent`; `_worth_by_casillero` queda dentro de la regla.
- [ ] Verde y commit `feat(canales): filtra por mérito, marca y repetidas de la semana`.

### Task 7: votos de Slickdeals y resúmenes de 9to5Toys

**Files:** Modify `src/discountz/sources/slickdeals.py`, `src/discountz/sources/ninetofivetoys.py`; Test `tests/sources/test_slickdeals.py`, `tests/sources/test_ninetofivetoys.py`.

- [ ] Pruebas que fallan: `Thumb Score: +42` ⇒ `score == 42`, sin el dato ⇒ `None`, negativo ⇒ negativo; «Best Buy 24 Days of Deals – Day 16: …», «12 Days of Gaming – Day 11 deals», «Weekly roundup» ⇒ sin precio.
- [ ] Código y commit `feat(canales): votos de Slickdeals y sin resúmenes de 9to5Toys`.

### Task 8: rastreo sin errores falsos ni repeticiones, y eBay solo por interés

**Files:** Modify `src/discountz/domain/catalog.py`, `src/discountz/app/crawl.py`, `src/discountz/config.py`, `config/discountz.toml`; Test `tests/unit/test_catalog.py`, `tests/integration/test_crawl.py`, `tests/e2e/test_ebay_crawl.py`.

**Interfaces:** Produces: `ERROR_WARMUP = timedelta(days=14)`; `COOLDOWN = timedelta(days=30)`; `EbayParams.interest_only: bool`, `EbayParams.min_card_usd: int`; `card_floor(code, params) -> CardFloor | None`.

- [ ] Pruebas que fallan: caída ≥ `g_bp` con el precio en el mínimo ya visto ⇒ nada; con 5 días de historia ⇒ `CATALOG_DROP`; con 20 días y por debajo del mínimo ⇒ `PRICE_ERROR`; misma rebaja a los 10 días ⇒ nada, 3 % más barata ⇒ sí, a los 31 días ⇒ sí; eBay sin interés no confirma ni gasta cuota; con interés a US$49,99 no y a US$50 sí.
- [ ] Código y commit `fix(rastreo): errores de precio reales y eBay solo con interés`.

### Task 9: exclusiones de intereses y vocabulario

**Files:** Modify `config/interests.toml`, `config/topics.toml`; Test `tests/unit/test_interest_seed.py`, `tests/unit/test_topic_precision.py`.

- [ ] Casos reales que fallan: los falsos positivos del spec §5.3 no coinciden; sus verdaderos siguen coincidiendo.
- [ ] Config, precisión de temas ≥ 95 % y commit `fix(intereses): quita coincidencias falsas medidas en producción`.

### Task 10: avisos que no piden nada

**Files:** Modify `src/discountz/app/collect.py`, `src/discountz/app/cycle.py`, `src/discountz/app/deliver.py`, `src/discountz/app/crawl.py`, `src/discountz/config.py`, `config/discountz.toml`; Test `tests/integration/test_auto_watch.py`, `tests/e2e/test_cycle.py`, `tests/integration/test_deliver.py`, `tests/integration/test_crawl.py`.

**Interfaces:** Produces: `AppParams.forum_topics: bool = False`; `deliver(…, forum_topics: bool = False)`.

- [ ] Pruebas que fallan: un seguimiento automático resuelto o no encontrado no encola `reply` y uno de David sí; degradada → bloqueada → rota avisa una vez y al sanar otra; sin Temas no hay `message_thread_id`, ni `topics-missing`, ni `pe-line`, y con Temas todo sigue igual.
- [ ] Código y commit `feat(avisos): solo avisa lo que pide algo de David`.

### Task 11: cierre

- [ ] Repetición con las ~3.900 publicaciones reales de las últimas dos semanas: tarjetas por día y por motivo; ajustar listas si pasa de 120 o baja de 80.
- [ ] `CLAUDE.md`, `docs/architecture.md`, `README.md` si aplica y `docs/estado.md` (≤ 40 líneas).
- [ ] Verificación completa del repo e integración, revisión del diff con `calidad-y-seguridad` §6, `git-guard.sh check`, push y PR.
