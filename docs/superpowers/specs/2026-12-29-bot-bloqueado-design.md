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
| Enviar al grupo y `setMyCommands` del grupo | 400 (`outbox.last_error_code = 'bad_request'`) |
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

**No son metas:** otra vía de salida, otro bot, alargar el plazo de las ofertas (a las 12 h el precio
pudo cambiar) ni cambiar qué canales se leen (David lo dejó igual).

## 3. Enfoques

1. **Distinguir el error en el cliente** (elegido): «chat not found» (400), 401 y 403 son lo mismo
   para quien entrega, «el bot no puede entrar al grupo». Un solo lugar y ninguna petición más.
2. Preguntar `getChat` antes de cada entrega: no depende del texto del error, pero son 720
   peticiones al día para algo que casi nunca pasa.
3. Un interruptor de pausa en la BD: más estado que cuidar, y alguien tiene que acordarse de quitarlo.

## 4. Diseño

- `infra/telegram.py::_error`: 401 → `TelegramForbidden("unauthorized")`; 400 con «chat not found» →
  `TelegramForbidden("chat_not_found")`; 403 igual que hoy. La descripción de Telegram nunca sale
  del cliente.
- `app/deliver.py`: con `TelegramForbidden` devuelve a la cola **todo** lo reclamado, también el
  mensaje que falló, y termina. El log lleva el código: `telegram_forbidden code=…`.
- `app/cycle.py`: `exit=1` solo si es el primer ciclo del día UTC que termina así
  (`db.run_error_since`); los demás guardan `run.error_code` y terminan en 0.
- `setup-bot` ya imprime el código: sirve para saber desde Actions si el bot volvió.

## 5. Pruebas

Cliente: los tres códigos. Entrega: la cola queda intacta y se entrega al volver el acceso. Ciclo:
rojo una vez al día. En producción: `setup-bot` desde la rama confirma qué responde Telegram.
