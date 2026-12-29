# El bot sin acceso al grupo: guardar la cola y avisar — diseño

- Fecha: 2026-12-29
- Pedido de David: «me banearon el bot, arregla eso» y «haz todo».
- Tamaño: cambio pequeño, sin migración. La apelación ante Telegram va aparte: esto es lo que el
  código hace mal mientras Telegram no deja escribir al bot.

## 1. Qué pasó

Telegram bloqueó el bot el 2026-12-28 a las 23:32 (Bogotá). Medido en producción después de eso:

| Señal | Valor |
|---|---|
| `getUpdates` | sigue respondiendo: el ciclo no registra `inbox_unavailable` |
| Escribir en el grupo | 400 (`outbox.last_error_code = 'bad_request'`); `setup-bot`: `Bad Request: PEER_ID_INVALID` |
| Ciclo de las 23:46 | una tarjeta en la cola, `sent=0`, `status=ok`, `exit=0` y ni una línea de aviso |

**Causa.** `infra/telegram.py::_error` reduce todo 400 a `bad_request`, que para `app/deliver.py`
significa «este mensaje está mal armado»: prueba en texto plano, le suma un intento y pasa al
siguiente. A los 5 ciclos (10 minutos) cada mensaje queda `failed`, y el ciclo termina en verde.
Con un 403 (bot expulsado) el ciclo sí sale en rojo, pero también da por fallido el primer mensaje
de la cola en cada vuelta.

## 2. Metas

- Lo que no salió porque el bot no puede escribir en el grupo sigue en la cola, sin gastar intentos,
  y sale solo cuando vuelva el acceso. Vence con su plazo de siempre (12 h una oferta).
- David se entera por el correo de GitHub: un ciclo en rojo al día mientras dure, no uno cada 2
  minutos.
- Al volver, los comandos funcionan aunque Telegram haya cambiado la numeración de los mensajes.

**No son metas:** otra vía de salida, otro bot, alargar el plazo de las ofertas (a las 12 h el precio
pudo cambiar) ni cambiar qué canales se leen (David lo dejó igual).

## 3. Enfoques

1. **Probar el grupo cuando rechaza un mensaje** (elegido): si Telegram rechaza un mensaje con formato
   y en texto plano, el bot manda «escribiendo…» (`sendChatAction`). Si también lo rechaza, el
   problema es el grupo; si lo acepta, es ese mensaje. No depende del texto del error y solo gasta
   una petición cuando algo falla.
2. Reconocer el texto del error: el primer intento buscó «chat not found», que es lo que documenta
   Telegram, y producción contestó `PEER_ID_INVALID`. Un texto nuevo volvería a perder mensajes.
3. Probar el grupo antes de cada entrega: 720 peticiones al día para algo que casi nunca pasa.
4. Un interruptor de pausa en la BD: más estado que cuidar, y alguien tiene que acordarse de quitarlo.

## 4. Diseño

- `infra/telegram.py`: `send_typing(chat_id)`; un 401 pasa a `TelegramForbidden("unauthorized")` y el
  403 sigue igual.
- `app/deliver.py`: con `TelegramForbidden`, o si el grupo rechaza también «escribiendo…», devuelve a
  la cola **todo** lo reclamado, también el mensaje que falló, y termina. El log lleva el código:
  `telegram_forbidden code=…`. Un corte de red o un 429 en la prueba no dicen nada del acceso: el
  mensaje gasta su intento, como hoy.
- `app/cycle.py`: `exit=1` solo si es el primer ciclo del día UTC que termina así
  (`db.run_error_since`); los demás guardan `run.error_code` y terminan en 0.
- `setup-bot` prueba el grupo con «escribiendo…» e imprime la respuesta de Telegram: sirve para saber
  desde Actions si el bot volvió. El texto de Telegram solo sale ahí, nunca en los logs del ciclo.

- `app/inbox.py`: `bot_state.telegram_offset` solo avanza, pero Telegram puede volver a numerar tras
  una semana sin mensajes y otro bot trae su propia numeración. Si llegan ids más de 10 por debajo
  del pedido (`RESTART_GAP`, el margen del servidor de Telegram), se sigue la numeración nueva
  (`db.restart_offset`, aviso `offset_restarted` en el log). Sin esto, los comandos se ignoraban para
  siempre y cada ciclo gastaba sus 20 segundos de bandeja releyendo los mismos mensajes.

## 5. Pruebas

Cliente: 401 y 403. Entrega: la cola queda intacta y se entrega al volver el acceso; un mensaje mal
armado solo gasta su propio intento. Bandeja: una numeración menor se aplica y no se relee; una
reentrega del mismo mensaje sigue sin efecto. Ciclo: rojo una vez al día. En producción: `setup-bot`
desde la rama confirma qué responde Telegram.
