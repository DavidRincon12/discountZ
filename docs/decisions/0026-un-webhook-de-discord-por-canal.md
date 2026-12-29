# 0026. Repartir las ofertas en Discord con un webhook por canal y copias sin reintento

- Fecha: 2026-12-29
- Estado: Aceptada

## Contexto

David quiere un canal por categoría, uno con lo leído de Telegram y el general. Un webhook solo publica en
su canal (ADR 0025).

## Decisión

El general manda: la oferta se marca al salir ahí y luego se copia, sin sonido, al canal de su tema y, si
viene de un canal de Telegram, también a `telegram`. Las URL van en un solo secreto, `DISCORD_WEBHOOKS`, una
línea por canal. Una copia que falla no se repite.

## Alternativas consideradas

- Marca por canal en la base: reintenta cada copia · migración y más escrituras · costo de revertir medio.
- Bot con un token: una sola llave · aplicación que autorizar y permisos en todo el servidor · costo medio.

## Consecuencias

Sin migración y sin costo en la base. Si el general falla, no sale nada hasta el ciclo siguiente. Un canal
nuevo pide un webhook y una línea en el secreto.

## Cuándo revisar

- Se sostiene con (hoy): 10 canales y ~100 ofertas al día, hasta 3 mensajes cada una.
- Revisar si: aparece `discord_failed ref=<canal>` a diario.
