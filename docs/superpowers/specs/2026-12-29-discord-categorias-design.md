# Canales de Discord por categoría — diseño

- Fecha: 2026-12-29
- Pedido de David: «canales que se envíen por categoría, aparte un canal donde solo se envíen las ofertas
  de los grupos traídos de Telegram, y aparte dejar el general».
- Tamaño: cambio pequeño, sin migración.

## 1. Qué recibe cada canal

| Canal | Qué llega |
|---|---|
| `#ofertas` (general) | todo, como hoy: ofertas y resúmenes |
| `#tecnologia`, `#electro`, `#hogar`, `#moda`, `#deportes`, `#libros`, `#otros` | las ofertas de ese tema, vengan de donde vengan |
| `#errores` | los posibles errores de precio |
| `#telegram` | lo leído de los canales de Telegram (`tg_*`), además de su categoría |

Un tema sin canal propio (uno apagado que entró por un interés, o la comunidad de EE. UU.) va a `#otros`.
El resumen de la noche mezcla temas y solo va al general.

## 2. Enfoques

1. **Un webhook por canal y copias desde el general** (elegido): el general sigue siendo el que marca la
   oferta como enviada; al salir ahí, se copia a sus canales. Sin migración. Una copia que falla no se
   repite: la oferta ya está en el general.
2. Una marca por canal en la base: reintenta cada copia · tabla y migración nuevas para un fallo raro.
3. Un bot de Discord con un solo token: una llave en vez de nueve · hay que crear y autorizar una aplicación,
   y su token abre todo el servidor.

## 3. Diseño

- Secreto `DISCORD_WEBHOOKS` (variable `DISCOUNTZ_DISCORD_WEBHOOKS`): una línea `canal url` por canal. El
  nombre es el del canal, igual al código del tema. Una línea que no se entiende se salta y sale
  `discord_off code=bad_route`; las demás siguen.
- `DISCORD_WEBHOOK_URL` sigue siendo el general. Sin `DISCORD_WEBHOOKS`, todo queda como hoy.
- Las copias llegan sin sonido: una oferta suena una sola vez, en el general.
- Un canal cuyo webhook ya no existe se salta el resto del ciclo (`discord_off ref=<canal>`); cualquier otro
  fallo se registra (`discord_failed ref=<canal>`) y sigue.

## 4. Pruebas

Lectura del secreto, a qué canales va cada oferta, que las copias no suenen, y que un canal caído no afecte
al general ni a los demás.
