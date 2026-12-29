# Ofertas también por Discord — diseño

- Fecha: 2026-12-29
- Pedido de David: «¿se puede por Discord?» y «hazlo».
- Tamaño: cambio pequeño, con una migración (`0022`).

## 1. Problema

Desde el bloqueo del bot no llega ninguna oferta. La cola espera 12 h y lo que no sale se pierde.
Hace falta una segunda salida que no dependa de Telegram.

## 2. Metas

- Cada oferta (`alert`) y cada resumen de ofertas (`digest`) sale en un canal de Discord con la misma
  tarjeta, el mismo texto y sus enlaces, esté o no Telegram disponible.
- Al volver Telegram, Discord queda como copia: ninguna salida depende de la otra.
- Sin el secreto no cambia nada.

**No son metas:** comandos ni botones en Discord, avisos del sistema, varios canales por tema.

## 3. Enfoques

1. **Pase propio con su marca en `outbox`** (elegido): columna `discord_at`; cada ciclo manda lo vigente
   sin marca. Cuesta una migración, y a cambio no repite ni pierde nada aunque Telegram falle.
2. Copiar justo después de enviar a Telegram, como el canal general: sin migración, pero con el bot
   bloqueado no saldría nada, que es el caso que importa.
3. Un bot de Discord: daría comandos, pero pide un proceso siempre conectado o un servidor público, y
   Actions no es ninguno de los dos.

## 4. Diseño

- **Entrada:** `DISCOUNTZ_DISCORD_WEBHOOK_URL` (secreto `DISCORD_WEBHOOK_URL`, solo en `cycle.yml`). La URL
  es la llave: `SecretStr`, solo `https://discord.com/api/webhooks/<id>/<token>`, nunca en logs ni errores.
  Una URL inválida apaga Discord con `discord_off code=bad_url`; el ciclo sigue.
- **Qué sale:** filas `alert` y `digest` con `discord_at` vacío, `not_before` cumplido y sin vencer, por
  prioridad, 15 por ciclo y 1,1 s entre mensajes. El estado de Telegram de la fila no importa. Va después
  de la entrega a Telegram, para no demorar las respuestas a comandos. La primera vez salen también las
  ofertas vigentes de las últimas 12 h.
- **Formato:** el HTML del mensaje pasa a Markdown de Discord (escapando sus caracteres) en `content`, para
  que la notificación del celular muestre la oferta; la tarjeta va como imagen adjunta y los botones de
  enlace, como una línea de enlaces. Más de 2.000 caracteres se parte por líneas en varios mensajes. Sin
  menciones (`allowed_mentions` vacío), sin vistas previas, y lo silencioso llega sin sonido.
- **Fallos:**

| Respuesta | Qué hace |
|---|---|
| 400 o 413 (mensaje) | marca la fila y sigue: `discord_rejected` |
| 401, 403 o 404 (webhook borrado) | para hasta el próximo ciclo: `discord_off`, en ERROR |
| 429, 5xx o red | para hasta el próximo ciclo: `discord_failed` |
| Foto pasajera (`PhotoPending`) | la fila espera; a los 9 min de creada sale con el cuadro gris |

- Ninguno cambia el estado de Telegram ni el código de salida del ciclo.
- Se marca al salir el primer mensaje de la fila: una caída en medio repite como mucho ese (como en
  Telegram), y un resumen partido que falla a la mitad pierde el resto en vez de repetir el comienzo.
- Una tarjeta que no se puede dibujar sale solo con el texto (`render_bug`).

## 5. Pruebas

Conversión de HTML y partición (unitarias), cliente con transporte falso (carga, errores, URL oculta) y
el pase contra Postgres: con Telegram bloqueado, sin repetir, vencidas, respuestas fuera, cada fallo.
