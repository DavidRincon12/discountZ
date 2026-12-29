# 0025. Mandar las ofertas también por un webhook de Discord

- Fecha: 2026-12-29
- Estado: Aceptada

## Contexto

Telegram era la única salida y desde el 2026-12-28 no deja escribir al bot. El ciclo no tiene servidor
propio: corre en Actions cada ~2 minutos.

## Decisión

Cada oferta y cada resumen de ofertas de `outbox` sale además por un webhook de Discord, en un pase
independiente (`app/discord.py`) con su propia marca, `outbox.discord_at`. Ninguna salida espera a la otra
ni cambia el estado de la otra. Es opcional: sin `DISCORD_WEBHOOK_URL`, no hace nada.

## Alternativas consideradas

- Copiar tras el envío a Telegram (como el canal general): sin migración · no sirve con el bot bloqueado ·
  costo de revertir nulo.
- Bot de Discord: comandos y botones · pide un proceso conectado o un servidor público · costo medio.
- ntfy o correo: igual de simples · sin historial cómodo de tarjetas con foto · costo de revertir nulo.

## Consecuencias

Las ofertas llegan aunque falle Telegram. Los comandos y los avisos del sistema siguen solo en Telegram. La
foto de cada tarjeta se baja dos veces. La URL del webhook es un secreto: quien la tenga publica en el canal.

## Cuándo revisar

- Se sostiene con (hoy): ~100 ofertas al día y 15 mensajes por ciclo.
- Revisar si: aparece `discord_failed code=rate_limited` a diario, o si se quieren comandos en Discord.
