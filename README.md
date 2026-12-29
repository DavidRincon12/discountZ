# discountZ

Monitor personal de ofertas: sigue productos y búsquedas en tiendas de Colombia (Éxito, Carulla, Olímpica, Panamericana, Jumbo, Pepe Ganga, Alkosto, Homecenter, Falabella, Mercado Libre) y de EE. UU. (Amazon, Newegg, Walmart, Best Buy, más el feed de Slickdeals), guarda un histórico de precios propio, descarta descuentos inflados y avisa por Telegram. Además rastrea el catálogo completo con stock de las siete tiendas colombianas y de Best Buy, y publica cada bajada real como una tarjeta con foto en un grupo de Telegram con un tema por categoría.

Corre en GitHub Actions con una base de datos Supabase Postgres gratuita: costo operativo $0.

## Puesta en marcha

Se hace una sola vez. Cada paso dice dónde se hace y qué se guarda.

### 1. Bot de Telegram

1. En Telegram, habla con [@BotFather](https://t.me/BotFather): `/newbot`, elige nombre y usuario, y guarda el **token** (`123456:ABC…`). No lo publiques: el usuario del bot tampoco va en el repo.
2. En BotFather, `/setjoingroups` → *Disable*, para que nadie lo meta en grupos.
3. Escríbele cualquier cosa a tu bot y abre en el navegador `https://api.telegram.org/bot<TOKEN>/getUpdates`. En la respuesta, `message.chat.id` es tu **chat_id** y `message.from.id` es tu **owner_id** (en un chat privado suelen coincidir).
4. Para desarrollar en local usa **otro bot**: un `getUpdates` local consumiría los mensajes de producción.

### 2. Base de datos en Supabase

1. Crea un proyecto gratuito en [Supabase](https://supabase.com/) (región `us-east-1`).
2. En *Project Settings → Data API*, **apaga** la Data API: discountZ no la usa.
3. En el editor SQL, crea el esquema y los dos roles (cambia las claves por valores aleatorios de 32+ caracteres, solo letras y números para no tener que codificarlos en la URL):

   ```sql
   CREATE SCHEMA discountz;
   CREATE ROLE discountz_owner LOGIN PASSWORD '<clave-migrador>';   -- dueño del esquema, sin superusuario
   GRANT discountz_owner TO postgres;                    -- para poder cederle el esquema
   ALTER SCHEMA discountz OWNER TO discountz_owner;
   GRANT CREATE ON DATABASE postgres TO discountz_owner;  -- `CREATE SCHEMA IF NOT EXISTS` del migrador lo exige
   CREATE ROLE discountz_app LOGIN PASSWORD '<clave-app>';          -- el ciclo: solo DML
   ALTER ROLE discountz_app SET search_path = discountz;
   ALTER ROLE discountz_app SET timezone = 'UTC';
   ALTER ROLE discountz_app SET statement_timeout = '15s';
   ALTER ROLE discountz_app SET lock_timeout = '5s';
   ALTER ROLE discountz_app SET idle_in_transaction_session_timeout = '60s';
   ALTER ROLE discountz_app SET idle_session_timeout = '20min';
   ```

4. En *Connect*, copia la URL del **pooler en modo sesión** (puerto `5432`, IPv4). Arma dos URLs, una por rol:
   `postgresql://discountz_app.<project_ref>:<clave-app>@aws-0-us-east-1.pooler.supabase.com:5432/postgres?sslmode=require`
   y la misma con `discountz_owner` y su clave.

### 3. Secretos de GitHub

En *Settings → Secrets and variables → Actions* del repo:

| Secreto | Valor |
|---|---|
| `DATABASE_URL` | URL del rol `discountz_app` |
| `TELEGRAM_BOT_TOKEN` | token del paso 1 |
| `TELEGRAM_CHAT_ID` | chat_id del paso 1 |
| `TELEGRAM_OWNER_ID` | owner_id del paso 1 |
| `TELEGRAM_CHANNEL_ID` | opcional: id del canal general de ofertas (paso 12) |
| `HEALTHCHECKS_PING_URL` | opcional: URL de ping de [healthchecks.io](https://healthchecks.io/) (periodo 10 min, gracia 60 min) |

Luego, en *Settings → Environments*, crea el environment **`production-db`** con tu usuario como revisor obligatorio y agrégale el secreto `DATABASE_URL_MIGRATOR` (URL del rol `discountz_owner`).

### 4. Comprobar la configuración

En tu PC, con las mismas variables que usará el ciclo (PowerShell):

```powershell
$env:DISCOUNTZ_DATABASE_URL = "<URL del rol discountz_app>"
$env:DISCOUNTZ_TELEGRAM_BOT_TOKEN = "<token>"
$env:DISCOUNTZ_TELEGRAM_CHAT_ID = "<chat_id>"
$env:DISCOUNTZ_TELEGRAM_OWNER_ID = "<owner_id>"
uv run python -m discountz check-config
```

Debe imprimir `check-config: OK (…)`. Cierra la ventana al terminar para no dejar las claves en la sesión.

### 5. Migración inicial

*Actions → migrate → Run workflow*, con `to = head`. Apruébala cuando GitHub te lo pida (environment `production-db`). Es el único workflow que cambia el esquema; el ciclo nunca migra y se salta con aviso si la versión no coincide.

### 6. Encender el ciclo

El workflow `cycle` se omite mientras no exista el interruptor. Cuando la migración haya terminado, en *Settings → Secrets and variables → Actions → Variables* crea la variable **`DISCOUNTZ_ACTIVO`** con valor `true` y lanza *Actions → cycle → Run workflow* una vez: el run debe quedar en verde y, en el ciclo siguiente, el bot debe responder a `/estado`. Para apagarlo, cambia el valor a `false`.

### 7. Disparo externo cada 5 minutos

El `schedule` de GitHub (cada 30 min, `7,37 * * * *`) es solo el respaldo; el ritmo real lo da [cron-job.org](https://cron-job.org/):

1. En GitHub, *Settings → Developer settings → Fine-grained tokens*: crea un token **solo para este repo**, con permiso **Actions: Read and write** y nada más, que venza en 12 meses.
2. En cron-job.org, crea un trabajo cada 5 minutos:
   - `POST https://api.github.com/repos/DavidRincon12/discountZ/actions/workflows/cycle.yml/dispatches`
   - Cuerpo: `{"ref":"main"}`
   - Cabeceras: `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`
3. En Telegram, dile al bot cuándo vence el token: `/token_vence AAAA-MM-DD`. El resumen diario te avisa 14 días antes.

El workflow `keepalive` reactiva cada lunes los workflows programados para que GitHub no los apague a los 60 días.

### 8. Primer seguimiento

En Telegram: `/seguir https://www.exito.com/<producto>/p`. El bot responde en el siguiente ciclo (10-40 min). `/ayuda` lista todos los comandos.

### 9. Rastreo del catálogo y grupo con temas

Se hace después de fusionar el PR del rastreo. Las alertas pasan del chat privado a un grupo con un tema por categoría.

1. **Migración `0002`.** Justo después de fusionar: *Actions → migrate → Run workflow* con `to = head` y apruébala. Mientras no corra, el ciclo se salta con aviso (la versión del esquema no coincide).
2. **Permitir grupos al bot.** En [@BotFather](https://t.me/BotFather): `/setjoingroups`, elige el bot y luego *Enable*. Al terminar el paso 3 puedes volver a ponerlo en *Disable*.
3. **Crear el grupo.** En Telegram: *Nuevo grupo*, agrega solo a tu bot, ponle nombre (por ejemplo «discountZ») y créalo. En la información del grupo, *Editar → Temas* y actívalos. Luego *Administradores → Agregar administrador*, elige el bot y deja activado **Gestionar temas** (los demás permisos pueden ir apagados).
4. **Id del grupo.** Abre [Telegram Web](https://web.telegram.org/a/), entra al grupo y copia el número de la barra de direcciones después de `#` (empieza por `-100`). Ese es el nuevo **chat_id**.
5. **Secretos.** En *Settings → Secrets and variables → Actions*:
   - Cambia `TELEGRAM_CHAT_ID` por el id del grupo (`-100…`). `TELEGRAM_OWNER_ID` no cambia: solo tú puedes dar comandos, ahora desde el grupo.
   - Crea `BESTBUY_API_KEY` con tu clave de [developer.bestbuy.com](https://developer.bestbuy.com/) (*Get API Key*, gratis).
   - Cuando Walmart apruebe tu acceso a la API de afiliados ([walmart.io](https://walmart.io/)): crea `WALMART_CONSUMER_ID`, `WALMART_KEY_VERSION`, `WALMART_PRIVATE_KEY` (el PEM completo) y `WALMART_PUBLISHER_ID`. Van los cuatro o ninguno.
6. **Temas (opcional).** Vienen apagados: todo llega a un solo chat. Para separar las ofertas por categoría, pon `forum_topics = true` en `[telegram]` de `config/discountz.toml`, fusiona y escribe `/temas` en el grupo. En el ciclo siguiente el bot crea los 14 temas y responde en *General* con la lista. Es idempotente: si borras un tema, vuelve a escribir `/temas`.
7. **Best Buy.** En el grupo: `/fuente on bestbuy_us`.
8. **Encender el rastreo.** En *Settings → Secrets and variables → Actions → Variables* crea **`DISCOUNTZ_RASTREO`** con valor `true` y lanza *Actions → crawl → Run workflow* una vez.
9. **Disparo horario.** En cron-job.org crea un segundo trabajo **cada hora**, igual al del paso 7 pero con la URL
   `POST https://api.github.com/repos/DavidRincon12/discountZ/actions/workflows/crawl.yml/dispatches`
   (mismo token, cuerpo y cabeceras). El `schedule` del workflow (cada 3 h) es el respaldo.

Las primeras vueltas solo aprenden precios: un producto necesita su precio estable de al menos 24 h antes de que una bajada cuente, así que las tarjetas empiezan a llegar después del primer día. El resumen diario de las 08:00 suma una línea con los productos por tienda, la duración de la última vuelta, los cambios del día y las alertas por tema.

### 10. Canales de ofertas de Telegram

El ciclo de 5 minutos lee también los canales públicos [DescuentosTech](https://t.me/s/DescuentosTech), [DescuentosHome](https://t.me/s/DescuentosHome), [Clubgratis](https://t.me/s/Clubgratis), [cajitatech](https://t.me/s/cajitatech) y [OFERTU](https://t.me/s/ofertu), cada uno como mucho cada 3 minutos y sin usar tu cuenta de Telegram.

1. **Migraciones `0003` y `0006`.** Justo después de fusionar: *Actions → migrate → Run workflow* con `to = head` (la `0006` agrega DescuentosHome y OFERTU).
2. **Nada más.** La primera lectura de cada canal solo marca el punto de partida: no reenvía ofertas viejas. Desde la siguiente, cada oferta nueva llega como tarjeta con foto al tema de su categoría, con la etiqueta «📣 Visto en <canal> · sin verificar» y los botones «Ver oferta» y «Ver en el canal».

Los precios de los canales no se comparan con el histórico propio: por eso dicen «sin verificar». Si la misma oferta sale en dos canales en menos de 24 h (mismo cupón, o título parecido con precio a ±10 %), o vuelve en 7 días sin bajar de precio, llega una sola vez. De OFERTU solo llegan los posts con código de descuento: los demás son catálogo de Amazon sin precio anterior. Para apagar un canal: `/fuente off tg_descuentostech` (o `tg_descuentoshome`, `tg_clubgratis`, `tg_cajitatech`, `tg_ofertu`). El resumen diario suma la línea «Canales: N ofertas (M repetidas)».

### 11. Ofertas de Amazon de DealNews y Slickdeals

Amazon bloquea las lecturas desde Actions, así que sus ofertas llegan por otro camino, también «sin verificar»: el ciclo lee el [feed de Amazon de DealNews](https://www.dealnews.com/s313/Amazon/) como mucho cada 10 minutos y la portada de Slickdeals cada 30, de la que solo toma lo que lleva a amazon.com.

1. **Migración `0004`.** Justo después de fusionar: *Actions → migrate → Run workflow* con `to = head`. Mientras no corra, el ciclo se salta con aviso.
2. **Nada más.** La primera lectura de cada feed solo marca lo que hay. Desde la siguiente, cada oferta nueva llega como tarjeta con foto al tema de su categoría, con «📣 Visto en DealNews · sin verificar» (o en Slickdeals) y el cupón cuando lo pide. La de DealNews trae un solo botón, «Ver en DealNews», con su enlace sin cambios, como piden sus términos; la de Slickdeals trae «Ver oferta» (Amazon) y «Ver en Slickdeals» (el hilo).

Las ofertas repetidas con los canales llegan una sola vez y suman en la línea «Canales» del resumen diario. Para apagar un feed: `/fuente off dealnews` o `/fuente off slickdeals_amazon`.

**9to5Toys.** El ciclo también lee el [RSS de 9to5Toys](https://9to5toys.com/feed/) como mucho cada 10 minutos (migración `0013`: corre *migrate* con `to = head` al fusionar). Su precio sale del título; los posts sin un precio claro (noticias, resúmenes «from $X», solo el ahorro «$50 off») no se envían. La tarjeta dice «📣 Visto en 9to5Toys · sin verificar», va siempre por casillero y su botón «Ver en 9to5Toys» abre el artículo. Para apagarlo: `/fuente off ninetofivetoys`.

### 12. Canal general de ofertas

Opcional: un canal de Telegram de solo lectura que recibe una copia de cada oferta, sin importar la categoría. Los temas del grupo siguen igual y los comandos se siguen dando solo en el grupo.

1. **Crear el canal.** En Telegram: *Nuevo canal*, ponle nombre (por ejemplo «discountZ · Todas las ofertas») y elige *Privado* o *Público*. En un canal solo los administradores publican; el resto solo lee.
2. **Hacer admin al bot.** En el canal: *Administradores → Agregar administrador*, busca tu bot y deja activado **Publicar mensajes** (los demás pueden ir apagados).
3. **Id del canal.** Abre [Telegram Web](https://web.telegram.org/a/), entra al canal y copia el número de la barra de direcciones después de `#` (empieza por `-100`).
4. **Secreto.** En *Settings → Secrets and variables → Actions* crea `TELEGRAM_CHANNEL_ID` con ese número. Desde el ciclo siguiente cada oferta llega también al canal.

Al canal solo van las ofertas (no los avisos del sistema ni las respuestas a comandos) y sin los botones «Seguir» y «Silenciar», que solo funcionan en el grupo. Si el bot pierde el permiso de publicar, el grupo sigue recibiendo todo y el log del ciclo dice `channel_off`. Para apagar la copia, borra el secreto.

### 13. Menú de comandos del bot

*Actions → setup-bot → Run workflow*. Al escribir `/` en el grupo, Telegram muestra la lista de comandos con su sintaxis (sin `/temas`). Se corre una vez, y otra si cambian los comandos. También comprueba que el bot pueda escribir en el grupo: si no puede, sale en rojo con la respuesta de Telegram.

### 14. Alkosto

Alkosto se lee por el índice de Algolia que usa su propia web para buscar, con la clave pública de solo búsqueda que publica su portada: no hay secretos nuevos. Sus términos («Usos NO permitidos») prohíben los programas que monitorean el sitio; se sumó igual por decisión tuya (ADR 0009). Si Alkosto bloquea o reclama, se apaga con `/fuente off alkosto`.

1. **Migración `0007`.** Justo después de fusionar: *Actions → migrate → Run workflow* con `to = head` y apruébala.
2. Nada más: el job `crawl` ya trae `alkosto` en su matriz y lee el catálogo entero (~14 mil productos, ~20 peticiones) en cada corrida horaria. Como en las demás tiendas, las tarjetas llegan cuando un producto lleva 24 h con precio estable.

### 15. Jumbo y Pepe Ganga

Las dos están en VTEX, como Éxito y Olímpica, y se leen igual (sin secretos nuevos). Sus términos no dicen nada de robots y su robots.txt no bloquea la API; si alguna bloquea o reclama, se apaga con `/fuente off jumbo` o `/fuente off pepeganga`.

1. **Migración `0008`.** Justo después de fusionar: *Actions → migrate → Run workflow* con `to = head` y apruébala.
2. Nada más: el job `crawl` ya trae las dos en su matriz. Jumbo (~45 mil productos con stock, 38 % de supermercado) da unas 6 vueltas al día y Pepe Ganga (~13 mil) una por hora. Las tarjetas llegan cuando un producto lleva 24 h con precio estable.

### 16. Calidad de las ofertas

Desde el 22 de octubre de 2026 llegan menos ofertas y mejores (ADR 0012):

- **Rastreo de tiendas y eBay.** El «antes» cuesta al menos 100.000 COP o US$10 y el ahorro es de al menos 30.000 COP o US$5. Mercado no alerta. El precio debe ser menor que los ya vistos en 90 días; un «error de precio» necesita además 14 días de historia y que lo venda la tienda, no el marketplace. La misma rebaja no se repite en 30 días, salvo que baje 3 % más.
- **Casillero.** «🇺🇸 Compra por casillero» sale siempre en eBay, Slickdeals, DealNews, 9to5Toys y Woot, y en los canales de Telegram solo si la publicación lo dice: lo de Amazon en esos canales suele enviar directo a Colombia. El filtro de lo que llega por canales está en el paso 23.
- **Tope diario.** Cada fuente manda en tarjeta sus primeras 50 ofertas del día (hora de Bogotá); los errores de precio no cuentan. En las tiendas, las demás tallas o colores de una misma promoción (mismo tema y descuento a ±0,5 % en 24 h) tampoco salen en tarjeta. Lo demás llega a las 21:00 en el «Resumen de la noche», una línea por oferta, por fuente y de mayor a menor ahorro.

1. **Migración `0010`.** Justo después de fusionar: *Actions → migrate → Run workflow* con `to = head` y apruébala. Mientras no corra, el ciclo y el rastreo se saltan con aviso.
2. Los valores se ajustan en `config/discountz.toml`: `min_price_*` y `catalog_min_saving_*` en `[pricing]`, y `daily_per_source` en `[cards]`.

### 17. Perfil de temas

Desde el 22 de octubre de 2026 cada tema tiene un modo (ADR 0013), en `mode` de `config/topics.toml`:

- **En tarjeta** (`card`): Tecnología, Electrodomésticos, Hogar y muebles, Deportes, Ferretería y autos, Moda y calzado, Libros y papelería y Otros. Llegan como antes, igual que las alertas de Comunidad EE. UU. (Slickdeals).
- **Solo por interés** (`interest`): ninguno por ahora (Hogar y muebles, Deportes y Otros pasaron a tarjeta el 23 de octubre). Un tema en este modo se rastrea, pero solo llega lo que coincida con un interés (paso 18).
- **Apagados** (`off`): Belleza y cuidado, Mercado, Bebés y juguetes, y Mascotas. Sus categorías no se rastrean en las tiendas ni en eBay, y sus ofertas de canales y feeds quedan vistas sin enviarse. Un error de precio sigue el modo del tema del producto: el de un producto de belleza tampoco llega.

1. **Nada que correr.** No hay migración. El perfil rige desde el primer ciclo después de fusionar; en el rastreo, desde la siguiente vuelta de cada tienda (la que va en curso termina con sus categorías).
2. **Cambiar el perfil.** Edita `mode` en `config/topics.toml` y también `test_load_topics_reads_profile_modes` en `tests/unit/test_config.py`, que fija el perfil (sin ese cambio el CI queda en rojo); luego fusiona. `/seguir` y `/buscar` no pasan por el perfil.

### 18. Intereses

Un interés es una lista de frases, en español y en inglés. Si una aparece en el título de una oferta (palabras seguidas, sin importar mayúsculas, tildes ni plural) antes de «para», «con», «sin», «for», «with» o «compatible» («Mochila para portátil» es un morral, no un portátil), la oferta llega en tarjeta con la línea «🎯 nombre del interés» aunque su tema esté en «solo por interés», aunque la fuente ya haya enviado sus 50 tarjetas del día y sin los mínimos de precio y de ahorro. Sigue exigiendo un descuento real contra el histórico. Llegan hasta 3 tarjetas por interés al día; después, lo que igual llegaría sin el interés usa el cupo de la fuente y lo demás va al resumen de las 21:00.

1. **Al fusionar.** *Actions → migrate → Run workflow* con `to = head` (esquema 12) y luego *Actions → setup-bot*, para ver `/interes` en el menú. Mientras no migres, el ciclo avisa que hay una migración pendiente y no procesa.
2. **La lista base.** 55 intereses de tecnología, herramientas, papelería, ropa, hogar y deportes en `config/interests.toml`. Se cambian con un PR; `check-config` revisa el archivo.
3. **Ver la lista.** `/interes` la muestra por tema y con número; 🌱 marca los de la lista base.
4. **Agregar uno tuyo.** `/interes rtx 5070, rtx5070 #tecnologia`: la primera frase es el nombre y todas las frases separadas por coma cuentan. Sin `#tema`, el tema sale de las palabras, como en los canales. Hasta 100 intereses tuyos, 10 frases por interés y 40 caracteres por frase; una frase de una sola palabra necesita al menos 3 letras.
5. **Quitar uno tuyo.** `/interes quitar 57`, con el número de la lista. Los números no se corren al quitar otro interés.

### 19. Woot

Woot (de Amazon) vende con descuento por pocos días. El ciclo lee sus categorías Computers, Electronics y Tools por su [API oficial](https://developer.woot.com/) como mucho cada 15 minutos (unas 288 peticiones al día de las 1.000 que permite).

1. **Clave.** El secreto `WOOT_API_KEY` ya está en *Settings → Secrets and variables → Actions*; el ciclo lo pasa como `DISCOUNTZ_WOOT_API_KEY`. Sin él, Woot queda no disponible y su breaker lo pausa.
2. **Migración `0014`.** Justo después de fusionar: *Actions → migrate → Run workflow* con `to = head`. Mientras no corra, el ciclo se salta con aviso.
3. **Nada más.** La primera lectura solo marca lo que hay. Desde la siguiente, cada oferta nueva llega como tarjeta «📣 Visto en Woot · sin verificar» con «🇺🇸 Compra por casillero» y el botón «Ver en Woot». Solo pasan las nuevas que se pueden comprar en la web (sin agotadas, reacondicionadas ni las de la app) y, como todo lo de casillero, desde US$10. Para apagarlo: `/fuente off woot`.

### 20. Homecenter

Homecenter se lee por el JSON que trae cada página de categoría de su web (sin secretos nuevos), solo en 13 categorías de herramientas, computadores y sillas, y solo lo que vende la tienda. Sus términos limitan el contenido a «revisión, compra y consulta» y no mencionan lectores automáticos; se sumó igual por decisión tuya (ADR 0016). Si bloquea o reclama, se apaga con `/fuente off homecenter`.

1. **Migración `0015`.** Justo después de fusionar: *Actions → migrate → Run workflow* con `to = head` y apruébala.
2. Nada más: el job `crawl` ya trae `homecenter` en su matriz (~370 páginas por vuelta, 800 peticiones al día). No tiene `/buscar`: su `robots.txt` cierra el buscador.

### 21. Falabella

Falabella se lee por el JSON que trae cada listado de su web (sin secretos nuevos), solo en 14 categorías de tecnología, electrohogar, moda, relojes y papelería, y solo lo que vende la propia tienda («Vendido por FALABELLA»). Sus términos no mencionan lectores automáticos y su `robots.txt` solo cierra la cesta y la cuenta; se sumó por decisión tuya (ADR 0017). Si bloquea o reclama, se apaga con `/fuente off falabella`.

1. **Migración `0016`.** Justo después de fusionar: *Actions → migrate → Run workflow* con `to = head` y apruébala.
2. Nada más: el job `crawl` ya trae `falabella` en su matriz (~215 páginas por vuelta, 700 peticiones al día). No tiene `/buscar`.

### 22. Mercado Libre

Mercado Libre se lee por su API oficial, con la app de solo lectura que creaste (ADR 0018). Su búsqueda general está cerrada, así que el rastreo no recorre categorías: busca en Mercado Libre el EAN de lo que las tiendas colombianas venden en los temas en tarjeta (desde 100.000 COP, del más caro al más barato) y relee cada 6 h o más los productos que encuentra, hasta 12 mil. El precio es el del vendedor elegible más barato: tienda oficial, o MercadoLíder Platinum o Gold con reputación verde, con producto nuevo y sin envío internacional; en tecnología solo alertan las tiendas oficiales. La tarjeta va al tema que le dio la tienda colombiana y abre `mercadolibre.com.co/p/MCO…`.

1. **Secretos.** `MELI_CLIENT_ID` y `MELI_CLIENT_SECRET` ya están en *Settings → Secrets and variables → Actions*; `crawl` y `cycle` los pasan como `DISCOUNTZ_MELI_CLIENT_ID` y `DISCOUNTZ_MELI_CLIENT_SECRET`. Sin ellos, el job `crawl` de `mercadolibre` termina en verde con «sin credenciales; se omite».
2. **Migración `0017`.** Justo después de fusionar y antes del primer rastreo de `mercadolibre`: *Actions → migrate → Run workflow* con `to = head` y apruébala.
3. Nada más: el job `crawl` ya trae `mercadolibre` en su matriz (hasta 2.000 peticiones por corrida y 20 mil al día, la mayor parte para releer). Un producto recién hallado necesita 3 días de historia antes de su primera tarjeta. No tiene `/buscar`; `/seguir` acepta los enlaces de producto (`…/p/MCO…`), no los de `articulo.mercadolibre.com.co`. Si suspenden la app o la API bloquea, se apaga con `/fuente off mercadolibre`.

### 23. Menos basura

Desde diciembre de 2026 una oferta de canal o de feed pasa por una regla de mérito antes de llegar (ADR 0023). Se queda por fuera, en este orden:

1. Lo que no se puede comprar desde Colombia: suscripciones de Amazon, cuentas o tiendas escogidas, tarjetas regalo, celulares atados a un operador.
2. Lo de un tema apagado o solo por interés (paso 17).
3. Lo barato: menos de US$10 o $40.000 en tecnología y libros, y menos de US$15 o $60.000 en lo demás.
4. Lo de niños y bebés, la ropa íntima, las fiestas y las licencias de reventa.
5. Lo que no es de una marca conocida, salvo que lo venda una tienda de Colombia en pesos.
6. La cuarta oferta del día de la misma marca y tema.

Un interés (paso 18) salta todo menos lo primero. Lo que se queda por fuera no va al resumen de la noche. En las tiendas y eBay, eBay solo llega con un interés y desde US$50.

1. **Nada que correr.** No hay migración.
2. **Ajustarlo.** Marcas, pisos y exclusiones están en `[merit]` de `config/topics.toml`; eBay, en `[ebay]` de `config/discountz.toml`. Si `tests/unit/test_merit_labels.py` falla, su mensaje trae los títulos que se pierden o se cuelan.
3. **Ver qué quita.** *Actions → cycle*: cada línea `channel_filtered source= code= count=` dice cuántas ofertas quitó cada motivo (`unusable`, `topic_off`, `cheap`, `excluded`, `no_brand`, `brand_cap`).

El grupo tampoco recibe ya los «Siguiendo p…» de los seguimientos automáticos, y una fuente avisa cuando se cae o se recupera, no cada vez que cambia de falla.

### 24. Ofertas también por Discord

Opcional: un canal de Discord que recibe cada oferta y el resumen de la noche con su tarjeta y sus enlaces, aunque Telegram no deje escribir al bot. No tiene comandos ni botones, y los avisos del sistema siguen solo en Telegram.

1. **Webhook.** En Discord, en el canal de texto donde quieres las ofertas (no de foro): *Editar canal → Integraciones → Webhooks → Nuevo webhook* y *Copiar URL de webhook*. Trátala como una contraseña: quien la tenga puede publicar en el canal.
2. **Secreto.** En *Settings → Secrets and variables → Actions* crea `DISCORD_WEBHOOK_URL` con esa URL.
3. **Migración `0022`.** Justo después de fusionar: *Actions → migrate → Run workflow* con `to = head`. Mientras no corra, el ciclo se salta con aviso.

La primera vez llegan también las ofertas vigentes de las últimas 12 horas, 15 por ciclo. Si el log del ciclo dice `discord_off`, el webhook se borró o la URL está mal copiada: crea otro y actualiza el secreto. Con `discord_failed` se reintenta solo en el ciclo siguiente. Para apagarlo, borra el secreto.

### 25. Discord por categorías

Opcional: además del canal general, una copia de cada oferta en el canal de su tema, y lo leído de los canales de Telegram también en uno propio. Las copias llegan sin sonido, para que cada oferta suene una sola vez.

1. **Canales.** Crea los que quieras con estos nombres, cada uno con su webhook: `tecnologia`, `electro`, `hogar`, `moda`, `deportes`, `libros`, `otros`, `errores` (posibles errores de precio) y `telegram`. Un tema sin canal va a `otros`.
2. **Secreto.** En *Settings → Secrets and variables → Actions* crea `DISCORD_WEBHOOKS`, con una línea por canal: su nombre, un espacio y la URL de su webhook.

```
tecnologia https://discord.com/api/webhooks/…
hogar https://discord.com/api/webhooks/…
```

Los resúmenes de varios temas salen solo en el general. Una copia que falla no se repite (la oferta ya está en el general). Si el log del ciclo dice `discord_off code=bad_route`, hay líneas mal escritas (`count=` dice cuántas); con `ref=<canal>`, el webhook de ese canal ya no existe. Para volver a un solo canal, borra el secreto.

### Si algo falla

- Sin resumen diario de las 08:00: revisa *Actions → cycle* (workflows desactivados, secreto caducado o Supabase pausado).
- *Actions → cycle* en rojo con `telegram_forbidden`: el bot no puede escribir en el grupo. Sale en rojo una vez al día mientras dure, y cada oferta espera en la cola hasta 12 horas. *Actions → setup-bot* dice qué pasa: en verde, ya volvió; con `forbidden`, vuelve a agregarlo al grupo como administrador; con `unauthorized`, actualiza el secreto `TELEGRAM_BOT_TOKEN`; con `PEER_ID_INVALID`, busca en Telegram el chat verificado «Abuse Notifications», que avisa de los bloqueos y dice cómo apelar.
- Con los temas encendidos, una alerta llegó a *General* con el aviso «falta su tema»: escribe `/temas` en el grupo.
- Una tienda dejó de vigilarse: `canary status=stale` en los logs de *cycle* dice que el producto de prueba de `config/canaries.toml` se agotó. La tienda sigue funcionando; cambia el producto por uno que siempre haya.
- Un canal o un feed aparece como roto en `/estado`: cambió el HTML de `t.me/s` o el RSS de DealNews o Slickdeals, y su circuit breaker lo pausa solo; las demás fuentes siguen.
- Un job de *Actions → crawl* en rojo con código 4: la tienda bloqueó el rastreo y su circuit breaker la pausa sola; `/estado` muestra cuándo reintenta. Si ya sabes que volvió, `/fuente on <codigo>` cierra el breaker de una vez.
- Código 3: la base de datos no respondió ni tras reconectar; la corrida siguiente sigue desde donde iba.
- Para rotar un secreto: BotFather `/revoke`, `ALTER ROLE … PASSWORD` o regenerar el check de healthchecks, y actualiza el secreto en GitHub.
- Logs y artefactos de Actions se guardan 7 días y nunca contienen URLs, títulos, precios ni secretos.

## Desarrollo

### Requisitos

- Python 3.13
- [uv](https://docs.astral.sh/uv/) (versión fijada en `pyproject.toml`)
- PostgreSQL 17 para las pruebas de integración

### Comandos

```bash
uv sync                                   # instala dependencias
uv run pytest -q                          # pruebas unitarias
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run lint-imports
uv run python -m discountz --help         # CLI
```

Pruebas de integración:

```bash
DISCOUNTZ_TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgres \
  uv run pytest -q -m integration
```

## Documentación

- Arquitectura: `docs/architecture.md`
- Decisiones: `docs/decisions/`
- Diseño de la v1: `docs/superpowers/specs/2026-10-13-discountz-v1-design.md`
- Diseño del rastreo de catálogo: `docs/superpowers/specs/2026-10-14-rastreo-catalogo-design.md`
