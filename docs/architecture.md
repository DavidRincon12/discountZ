# Arquitectura de discountZ

## Contexto
Monitor **personal** de ofertas para David (Colombia). Rastrea tiendas colombianas (COP) y de EE. UU. que envían a casillero (USD), filtra descuentos inflados con un histórico propio y avisa por Telegram. Escala: decenas a pocos cientos de productos, un solo usuario, costo $0. Diseño completo: `docs/superpowers/specs/2026-10-13-discountz-v1-design.md`; decisiones en `docs/decisions/`.

Sistemas externos: GitHub Actions (cómputo), cron-job.org (disparo cada 5 min), Supabase Postgres (estado), Telegram Bot API (alertas y comandos), un webhook de Discord (copia opcional de las ofertas), tiendas (VTEX ×6, Algolia de Alkosto, el JSON de las categorías de Homecenter y de Falabella, Amazon US, Newegg, Walmart, Best Buy, eBay por la Browse API, el catálogo de Mercado Libre por su API), el RSS de Slickdeals, el RSS de Amazon de DealNews el RSS de 9to5Toys y la API de Woot.

## Contenedores
```mermaid
flowchart LR
  cron[[cron-job.org]] -->|workflow_dispatch cada 5 min| gha[GitHub Actions<br/>python -m discountz run]
  sched[[schedule 7,37 * * * *]] --> gha
  gha -->|HTTPS con ritmo y presupuesto| stores[[Tiendas y RSS]]
  gha -->|t.me/s/canal cada 3 min| chan[[Canales públicos de ofertas]]
  gha -->|RSS cada 10 y 30 min| feeds[[DealNews y Slickdeals<br/>ofertas de Amazon]]
  gha -->|API con clave cada 15 min| woot[[Woot<br/>Computers, Electronics, Tools]]
  gha -->|psycopg, modo sesión, verify-full| db[(Supabase Postgres<br/>esquema discountz)]
  gha -->|getUpdates / sendMessage| tg[[Telegram Bot API]]
  gha -->|webhook| dc[[Discord]]
  david([David]) <-->|comandos y alertas| tg
  gha -.->|ping opcional| hc[[healthchecks.io]]
  cron -->|workflow_dispatch cada hora| crawl[GitHub Actions<br/>python -m discountz crawl<br/>un job por tienda]
  crawl -->|catálogo VTEX y APIs de Best Buy y eBay| stores
  crawl --> db
```

## Estilo y módulos
Monolito modular hexagonal-lite **síncrono** (ADR 0001). Paquete `src/discountz/`:

| Módulo | Responsabilidad |
|---|---|
| `domain/` | Puro: `Money`, modelo, `SafeUrl`, segmentos, estadísticos, guardas, `evaluate`, `decide`, comandos, planificador, salud, ofertas de canales (`community`), regla de mérito (`merit`), perfil de temas (`topics`) e intereses (`interests`). Sin I/O, reloj ni azar del sistema |
| `infra/` | HTTP (`PacedClient` como Decorator), BD (Repository de funciones), migraciones, Telegram, logs, healthchecks |
| `sources/` | Contrato `Source`, registro (`SOURCES`, `route_url`), detección de bloqueos y un adaptador por plataforma (incluidos los canales de Telegram, `kind="channel"`) |
| `app/` | Casos de uso: ciclo (bandeja de entrada, recolección, confirmación, composición, entrega, mantenimiento, render), rastreo del catálogo (`crawl`), tope de tarjetas del día (`held`) e intereses activos (`interests`) |
| `__main__.py` | Composition root y CLI: `run`, `crawl`, `migrate`, `check-config`, `record-fixture` |

Regla de dependencias `app → sources → infra → domain`, comprobada por import-linter en pre-commit y CI:

| Contrato | Tipo | Qué impide |
|---|---|---|
| «Capas» | `layers` | Que una capa importe otra superior |
| «Dominio puro» | `forbidden` | Que `domain` importe `httpx`, `curl_cffi`, `psycopg`, `selectolax`, `pydantic`, `pydantic_settings` o `defusedxml` |
| «Adaptadores independientes» | `independence` | Que un adaptador de `sources/` importe otro |

Además, ruff `TID251` prohíbe `datetime.now`, `utcnow`, `date.today`, `time.time` y `random.random` fuera de `__main__.py` e `infra/http.py`, y ruff `DTZ` prohíbe los datetime naive: `now` se calcula una vez y viaja como parámetro.

## Modelo de datos
Esquema `discountz` (migración `0001_init`):

- `source`: catálogo de fuentes con breaker, salud, rampa y cuarentena.
- `source_hourly_stat`: contadores por hora (presupuesto de 24 h, salud, `/estado`).
- `listing`: una variante vendible en una fuente (`UNIQUE (source, external_id)`), último precio, mínimo histórico robusto, `hot_until`.
- `price_segment`: histórico por segmentos de estado constante, PK `(listing_id, started_at)`, un solo segmento abierto por listing.
- `watch` (seguimiento `pNN`) y `search` (búsqueda `bNN`).
- `alert`: hecho de dominio con `UNIQUE (listing_id, segment_started_at, kind)`.
- `outbox`: todo mensaje saliente con `dedup_key` único.
- `bot_state`, `run_lease`, `run`: singletons de operación, lease con TTL y registro de ciclos.
- `schema_migrations`: versión y sha256 de cada migración aplicada.

Migración `0002_catalogo` (rastreo):

- `catalog_item`: un producto del catálogo, solo números (precio, «antes» estable, mínimo, EAN, tema); título y foto se leen al alertar.
- `catalog_price_change`: cambios de precio; dejó de escribirse en el PR #31 y la migración `0011` la borró junto con el catálogo de Carulla y Olímpica (apagadas).
- `crawl_cursor` y `crawl_lease`: dónde va la vuelta de cada tienda (partición, página, bandas de precio partidas, peticiones del día) y quién la corre.
- `topic`: tema del grupo de Telegram por código y su `message_thread_id`.
- `outbox` gana `topic` y `card` (datos de la tarjeta); `watch` gana `origin` (`manual`/`auto`) y `expires_at`.

Migración `0003_canales` (canales de Telegram, ADR 0005):

- `channel_cursor`: último id leído de cada canal.
- `channel_post`: ofertas leídas de los canales (7 días), con `duplicate_of` cuando ya llegó la misma oferta por otro canal.
- `source.kind` admite `channel`.

Migración `0004_feeds_web` (feeds de Amazon, ADR 0006): fuentes `dealnews` y `slickdeals_amazon`, y `channel_post.baseline` para las ofertas que la primera lectura de un feed deja vistas sin enviar.

Migración `0005_ebay` (ADR 0008): fuente `ebay_us`, `catalog_item.model_key` (el `epid` de eBay, con índice parcial) y `alert.kind = 'model_low'`.

Migración `0007_alkosto` (ADR 0009): fuente `alkosto` (`sources/alkosto.py`), que lee el índice público de Algolia de la tienda.

Migración `0008_jumbo_pepeganga`: fuentes `jumbo` y `pepeganga`, dos tiendas VTEX más (`STORES` en `sources/vtex.py`).

Migración `0009_min_seen_at`: `catalog_item.min_seen_at`; el mínimo de precios estables vence a los 90 días (`domain/catalog.py`, `MIN_WINDOW`).

Migración `0010_tope_diario` (ADR 0012): `offer_log`, cada oferta del rastreo y de los canales frente al tope del día (en tarjeta, o retenida con su línea para el resumen de las 21:00), y `alert.delivery = 'held'`.

Migración `0012_intereses` (spec del perfil §3, ADR 0013): `interest`, los intereses personales de `/interes` (la semilla vive en `config/interests.toml`), y `offer_log.interest`, el interés cuyo tope usó la tarjeta (NULL si usó el de la fuente).

Migración `0013_9to5toys` (ADR 0014): fuente `ninetofivetoys`, el RSS de 9to5Toys como canal sin orden de ids.

Migración `0014_woot` (ADR 0015): fuente `woot`, un canal sin orden de ids sobre `channel_post`.

Migración `0015_homecenter` (ADR 0016): fuente `homecenter` (`sources/homecenter.py`), que lee el `__NEXT_DATA__` de las categorías de la tienda.

Migración `0016_falabella` (ADR 0017): fuente `falabella` (`sources/falabella.py`), que lee el `__NEXT_DATA__` de los listados filtrados por vendedor.

Migración `0017_mercadolibre` (ADR 0018): fuente `mercadolibre` (`sources/mercadolibre.py`); `ean_lookup`, los EAN ya buscados en su catálogo (30 días, con el producto hallado o sin él), y `catalog_item.checked_at`, la última vez que la relectura pidió un producto, lo haya hallado o no.

Migración `0018_semillas_por_ventanas` (ADR 0019): `catalog_item_seed_ix`, índice parcial `(price_minor, id)` de lo que puede ser semilla (en pesos, con EAN y desde 100.000), y `crawl_cursor.seed_price_minor`/`seed_item_id`, la última fila que leyeron las semillas (NULL: la vuelta empieza por la más cara).

Migración `0022_discord` (ADR 0025): `outbox.discord_at`, la marca de lo que ya salió por Discord, y su índice parcial `outbox_discord_ix`.

Dinero en `bigint` de unidad menor (COP exponente 0, USD exponente 2), porcentajes en puntos básicos e instantes en `timestamptz` UTC.

## Flujos clave
1. **Ciclo** (`python -m discountz run`, spec §1.3):
   1. Arranque: `now`, configuración validada, logs con redacción.
   2. Conexión a la BD (3 intentos) y verificación de `SCHEMA_VERSION`.
   3. Lease con TTL de 16 min; si está tomado, `skipped_locked`.
   4. Registro del `run` y recuperación del outbox atascado.
   5. Bandeja de entrada de Telegram (comandos idempotentes; nunca HTTP a tiendas).
   6. Plan puro por fuente: breaker, presupuestos, prioridades y modo caliente.
   7. Recolección por turnos rotativos: fetch → histórico → `evaluate()` → transacción corta.
   8. Confirmación por fuente (tormenta, ruta independiente o persistencia) y creación de alertas.
   9. Composición al outbox, segunda pasada de la bandeja y entrega (≤ 15 mensajes); después, si hay webhook, el pase de Discord manda lo vigente sin `outbox.discord_at`, esté como esté en Telegram (`app/discord.py`, ADR 0025) y copia cada oferta al canal de su tema y, si se leyó de un canal de Telegram, al de Telegram (ADR 0026).
   10. Mantenimiento diario, resumen de las 08:00, contadores, cierre y liberación del lease.

   Cada tienda tiene uno o dos productos canario que se leen una vez al día y cuando vence su breaker: un precio fuera de rango o una lectura fallida la marca rota; agotado o retirado (`stale`) no, porque la tienda respondió bien. Una tienda sin canario solo entra al plan mientras se recupera de un bloqueo, y de una fuente con el breaker abierto no se pide nada a la base (ADR 0024). La salud sale de una consulta por fuente (`db.source_health`) y avisa solo cuando una fuente cae o se cura.
2. **Comando `/seguir`**: crea un `watch` pendiente sin HTTP → el plan lo resuelve → la primera lectura crea el `listing` y encola la respuesta.
3. **Rastreo** (`python -m discountz crawl --source <tienda>`, un job por tienda cada hora):
   1. Breaker abierto ⇒ `blocked`; tienda apagada (o Éxito, Alkosto, eBay y Jumbo con la BD en ≥ 480 MB; ADR 0021) ⇒ `disabled`; lease por tienda. El tope de la corrida se multiplica por `crawl_pace_bp`, que el mantenimiento ajusta al presupuesto de egress del mes (75 % del plan desde el día 28; en 0 el rastreo no pide nada, ADR 0022).
   2. Capa caliente (≤ 25 % del presupuesto): `fetch_changed` en Best Buy, relectura de lo que cambió hace poco en VTEX (sin los temas `off` del perfil, ADR 0013).
   3. Barrido desde el cursor: particiones por categoría raíz y, si pasan de 2.500 productos, bandas de precio partidas a demanda. Se saltan las particiones de temas `off` del perfil (`domain/topics.py`, ADR 0013). Mercado Libre (`EanCatalogSource`, ADR 0018) no tiene capa caliente ni barrido: relee lo que sigue y no pidió en 6 h (`checked_at`), y con lo que sobra busca en su catálogo los EAN de los temas `card` de las demás tiendas (del más caro al más barato, sin los ya buscados en 30 días); cada producto hallado entra con el EAN y el tema de la semilla. Las semillas se leen por ventanas de 200 filas de `catalog_item_seed_ix` desde la marca del cursor, hasta 25 por corrida; la marca avanza solo con la ventana terminada y, al acabarse el catálogo, vuelve a NULL (ADR 0019).
   4. De cada página se guarda solo lo que algún día puede ir en tarjeta (un tema `card` o un interés; en eBay, solo un interés) y la base devuelve solo lo que pide trabajo: lo nuevo, lo que cambió de precio, lo que está por fijar su «antes», lo que se compara con su modelo y, una vez al día, lo que hay que marcar como visto (`db.load_catalog_page`, ADR 0024). Eso va a `domain/catalog.py` (puro); en eBay también se compara con la mediana de las publicaciones del mismo modelo (`model_candidate`, ADR 0008); un error de precio pide 14 días de historia y bajar del mínimo visto, y la misma rebaja no vuelve en 30 días (ADR 0023); una bajada real contra el «antes» estable se confirma en la ficha (±1 %, stock, vendedor) y se descarta si otra tienda alertó el mismo EAN.
   5. Solo se confirma lo de un tema `card` del perfil o lo que coincide con un interés, que se detecta sin los mínimos de precio y de ahorro (ADR 0013, `domain/interests.py`); en eBay, solo con un interés y desde US$50. `app/held.py` decide si sale en tarjeta: 50 por tienda al día y 3 por interés (con ese tope lleno, lo que también saldría sin el interés usa el de la tienda); lo demás va al resumen de las 21:00. La alerta entra a `outbox` con su tema y su tarjeta; el ciclo la entrega como foto (`sendPhoto`), en ese tema si `[telegram] forum_topics` está encendido. Tres páginas ilegibles seguidas pasan a la partición siguiente.
4. **Feed de Slickdeals**: una tarea `feed` baja el RSS una vez para todas las búsquedas activas de `source='slickdeals'`, vencidas o no, y las deja para la misma hora (~48 lecturas al día) → cada lead que coincide y apunta a una tienda activa (sin red: `href`, `u2=` o `data-aps-asin`) encola en memoria una lectura de ficha en esa tienda, antes que sus demás tareas → `evaluate(origin="lead")` puede dar `COMMUNITY_DEAL`. Los leads no se guardan, pero todo lead que lleva a una ficha crea un seguimiento automático (`aNN`, 30 días sin alerta, tope por tienda).

5. **Canales de Telegram** (`app/channels.py`, dentro del ciclo): cada canal que toca (3 min) baja hasta 3 páginas `t.me/s/<canal>?after=<cursor>` con `sources/telegram_channels.py` → `domain/community.py` descarta duplicados (mismo cupón, o precio a ±10 % y títulos parecidos, 24 h; en 7 días, el mismo título sin bajar de precio) y asigna el tema → `domain/merit.py` descarta con motivo lo que no vale una tarjeta (ADR 0023), salvo que coincida con un interés (ADR 0013): queda visto (`baseline`) y se cuenta en `channel_filtered` → por página, en una transacción: guarda las publicaciones, encola la tarjeta «sin verificar» en `outbox` (o la retiene para el resumen con el tope del día de `app/held.py`, como en el rastreo) y avanza el cursor. La primera lectura solo fija el cursor; si la última buena tiene más de 6 h, se lee la última página, sin `after`. Los feeds de Amazon (`sources/dealnews.py` cada 10 min y `slickdeals_amazon` cada 30) son canales con `ordered_ids=False`: se releen enteros, se saltan los ids ya guardados y su primera lectura marca lo que hay con `baseline` (ADR 0006). Woot (`sources/woot.py`, cada 15 min, ADR 0015) es otro: lee tres feeds de su API con la clave que `run_channels` recibe del ciclo (`credentials`), y su `post_id` son 63 bits del `OfferId`.

## Atributos de calidad
1. **Corrección de alertas**: ninguna alerta por un error de parseo o un descuento inflado (guardas G1-G14, confirmación independiente, tabla U01-U37).
2. **Costo**: $0 (Actions público, Supabase free < 500 MB).
3. **Frescura**: latencia de alerta ~5-8 min (disparo externo, modo caliente).
4. **Seguridad**: repo y logs públicos sin secretos ni datos personales; mínimo privilegio en BD; Telegram solo del dueño.
5. **Robustez**: cada fuente aislada (breaker persistido); outbox y bandeja idempotentes; si el bot no puede escribir en el grupo, la cola espera sin sumar intentos y el ciclo sale en rojo una vez al día.
6. **Mantenibilidad**: dominio puro con TDD; agregar una tienda no toca `domain/` ni `app/`.

## Riesgos y deuda técnica
- Relámpagos más cortos que la cadencia efectiva se pierden · aceptado.
- Producto descubierto durante una inflación sin histórico previo puede dar `GOOD_DEAL` con `short_history` (U05) · aceptado.
- Promociones recurrentes que ocupan > 10 % del tiempo no se avisan, salvo con objetivo (U33) · aceptado.
- `R = mín(…)` da falsos negativos en mercados al alza · modo `recent` en v1.1 si hay > 3 reportes.
- Una tienda sin ruta independiente nunca confirma un patrón 10^k (U12) · aceptado.
- IPs de Azure: cualquier tienda puede volverse inviable sin proxies · breaker + salud lo hacen visible; plan B local.
- Términos de uso de Actions y de las tiendas · ritmo conservador, sin evasión.
- Un mensaje duplicado si el proceso cae entre la API de Telegram y el commit · aceptado (at-least-once).
- Comandos perdidos tras más de 24 h de caída · healthchecks avisa.
- El `ListPrice` de VTEX está inflado en el marketplace: el rastreo nunca lo usa; el descuento se mide contra precios observados · aceptado.
- Las fixtures de la API de Best Buy y de Walmart son sintéticas hasta que David grabe las reales con su clave · pendiente.
- Newegg y las fichas de Best Buy no responden a la nube de desarrollo: sus fixtures son sintéticas y hay que medirlas desde Actions antes de confiar en ellas · Walmart y Best Buy siguen detrás de `/fuente on`.
