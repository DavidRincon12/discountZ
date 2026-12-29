# Estado de discountZ

## Estado actual
- v1 en producción desde el 2026-10-14 (Supabase, `DISCOUNTZ_ACTIVO=true`); cron-job.org dispara el ciclo cada ~2 min y el rastreo cada hora. El 2026-12-28: BD en 336 MB y rastreo al 31 % de su ritmo por el presupuesto de egress (ADR 0022, ciclo del 28 al 28).
- Rastreo de catálogo (ADR 0004): Éxito, Panamericana, Jumbo y Pepe Ganga (VTEX), Alkosto (ADR 0009), Homecenter (ADR 0016), eBay (ADR 0008, `MODEL_LOW`) y Mercado Libre (ADR 0018, sin responder a Actions desde finales de noviembre: 429 y 403). Falabella apagada (bloquea a Actions, ADR 0017); Carulla y Olímpica, apagadas y sin catálogo.
- Canales de Telegram (ADR 0005: DescuentosTech, DescuentosHome, Clubgratis, cajitatech, OFERTU), Amazon de Slickdeals (ADR 0006), 9to5Toys (ADR 0014) y Woot (ADR 0015). DealNews apagado (406 desde Actions). Best Buy y Walmart fuera; Amazon da CAPTCHA.
- Filtro (ADR 0023): regla de mérito para lo que llega de canales y feeds, y en el rastreo menos errores de precio falsos y eBay solo con un interés. Antes ~235 tarjetas al día; al repetir publicaciones reales, ~82 más lo que sumen las fuentes revividas.
- Perfil de temas e intereses (ADR 0013): Belleza, Mercado, Bebés, Mascotas y Ferretería apagados; el resto en tarjeta. Intereses de `config/interests.toml` y `/interes`, con «🎯» y hasta 3 por interés al día.
- Dos chats: el grupo (todo, sin Temas: `[telegram] forum_topics = false`) y el canal general (`TELEGRAM_CHANNEL_ID`, solo ofertas y resúmenes de ofertas).

## Último cambio
- Rama `claude/project-thread-itgz6z` ([spec](superpowers/specs/2026-12-28-menos-basura-design.md), [plan](superpowers/plans/2026-12-28-menos-basura.md)): menos basura y tres fuentes revividas. Estaban calladas por fallas propias: DescuentosTech desde el 13-nov (precios `COP$` que el parser no leía), Homecenter desde el 8-dic (cursor en la página 207 de una categoría de 37) y Éxito desde el 16-dic (canario agotado). Sin migración.

## Siguiente paso
- Al fusionar, mirar una semana: tarjetas por día (`offer_log`), `channel_filtered` en *Actions → cycle*, y que Éxito, Homecenter y DescuentosTech publiquen. Si salen menos de 60 o más de 150 al día, ajustar `[merit]` en `config/topics.toml`.
- PR de rendimiento (spec §7, migración `0022`, plan aparte): el rastreo devuelve cada página entera aunque el 95 % de los precios no cambie; una sola sentencia que devuelva solo lo nuevo o lo que cambió debe subir el ritmo del rastreo. Con índice parcial de `run`, `load_hour_stats` sumado en SQL y otro conteo del catálogo.
- Woot: `bad_key` desde el 2026-11-20. David renueva el secreto `WOOT_API_KEY` o escribe `/fuente off woot`.
- Ideas sin hacer: botón 👎 que silencia marca o categoría. G10 en `/buscar`: `check_batch` (`domain/guards.py`) no se llama.

## Decisiones vigentes
- Python 3.13 síncrono en GitHub Actions, Supabase y Telegram por getUpdates (ADR 0001); histórico por segmentos (0002); disparo externo y modo caliente (0003); rastreo completo (0004); canales y feeds «sin verificar» (0005-0007); eBay por la Browse API (0008); Alkosto por Algolia (0009); sin carril por descuento en VTEX (0010); enlace sin referido vía `joylink.io` (0011); tope diario y resumen de la noche (0012); perfil de temas e intereses (0013); 9to5Toys (0014); Woot (0015); Homecenter (0016); Falabella solo lo de la tienda (0017); Mercado Libre por su catálogo sembrado con EAN (0018, 0019); egress medido, BD autorregulada y presupuesto mensual (0020-0022); regla de mérito con motivo (0023).
- Sin costo puesto ni TRM. Descuento solo contra precios observados (nunca `ListPrice` ni `original_price`); la alerta exige «antes» estable 24 h y 2 lecturas, confirmación en la ficha y que otra tienda no haya alertado el mismo EAN en 6 h.
- «Equilibrado» (David, 2026-12-28): ~105 ofertas al día. Una marca desconocida, también en tecnología, solo sale si toca un interés.
- No se sortea ningún CAPTCHA ni detección de bots. eBay, Slickdeals y Mercado Libre siguen pese al riesgo de sus términos: decisiones de David.

## Pendientes y gotchas
- Supabase: `statement_timeout = '15s'` en `discountz_app` y 250 IOPS en Nano; ninguna consulta del rastreo puede leer el catálogo entero. Escalones de la BD (ADR 0021): 300 MB aviso, 400 MB poda y catálogo no visto a los 14 d, 480 MB pausa de búsquedas, rastreo de las tiendas grandes y semillas. Mercado Libre con 12 mil seguidos puede pasar el límite en la relectura y el conteo: `db_reconnect source=mercadolibre error=QueryCanceled` fuera de las semillas pide un índice propio.
- El mantenimiento no borra el catálogo de una tienda apagada; borrar filas no baja `pg_database_size` sin `VACUUM FULL` (fuera de una transacción); los índices se reconstruyen con `REINDEX` en una migración.
- Una tienda que rastrea de noche puede gastar sus 50 tarjetas en la madrugada (sin sonido); el resto del día va al resumen.
- BD: el rastreo reconecta hasta 2 veces (`db_reconnect`); el ciclo no. El migrador necesita `GRANT CREATE ON DATABASE postgres TO discountz_owner`. Postgres en la nube: `service postgresql start` y `ALTER USER postgres PASSWORD 'postgres'`. Resumen diario (13:00Z): `catalog_daily_stats` a veces pasa el límite de tiempo y se reintenta.
- Desde la nube de la sesión: Newegg, Best Buy, Amazon, `*.vtexassets.com`, Jumbo, Pepe Ganga y la API de Mercado Libre bloqueados (no desde Actions); sus fixtures se graban con un workflow temporal. `record-fixture` no sigue redirecciones.
- Oferta con el tema equivocado: término en `channel_rules` y oferta en `tests/fixtures/topics/ofertas-etiquetadas.jsonl` (≥ 95 %). Oferta buena que no llegó o basura que sí: lista en `[merit]` y oferta en `ofertas-merito.jsonl`.
- Menores: un MercadoLíder más barato tapa a la tienda oficial en tecnología. Falta `pg_terminate_backend` tras 3 `skipped_locked`, reloj fijo por corrida, y parámetros de eBay leídos al importar. Hot Sale 2027 sin fecha publicada.
