# El bot sin acceso al grupo Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Mientras Telegram no deje escribir al bot en el grupo, la cola se conserva y David recibe un correo al día.

**Architecture:** Si Telegram rechaza un mensaje, la entrega prueba el grupo con «escribiendo…» para distinguir «el bot no puede escribir en el grupo» de «este mensaje está mal armado»; en el primer caso devuelve la cola intacta y el ciclo sale en rojo una vez al día UTC.

**Tech Stack:** Python 3.13, psycopg 3, pytest.

**Spec:** `docs/superpowers/specs/2026-12-29-bot-bloqueado-design.md`

## Global Constraints

- Sin migración y sin dependencias nuevas. Ejecución Native en la rama de la sesión.
- `str(exc)` y los logs llevan códigos cortos, nunca la descripción de Telegram.
- Prueba que falla primero en cada tarea.

## Review Focus

- El acceso vuelve a mitad de una cola con mensajes vencidos: salen solo los vigentes.
- Un 400 por mensaje mal armado sigue probando en texto plano y gastando su intento.
- El canal general sin permiso no detiene la entrega al grupo.
- Dos ciclos el mismo día con el bot fuera: el segundo no manda correo.
- Un ciclo en rojo por otra causa (`bug`) no tapa el aviso.

### Task 1: Distingue la falta de acceso en el cliente

**Files:** Modify `src/discountz/infra/telegram.py`, `src/discountz/domain/errors.py`. Test `tests/unit/test_telegram.py`.

**Interfaces:** Produces `TelegramForbidden` con `str(exc)` en `forbidden` o `unauthorized`; `TelegramClient.send_typing(chat_id: int) -> None`; `TelegramError.detail: str`, que solo imprime `setup-bot`.

- [x] **Step 1:** prueba parametrizada `test_lost_access_maps_to_forbidden_with_its_code`: 403 → `forbidden`; 401 «Unauthorized» → `unauthorized`.
- [x] **Step 2:** correrla. Expected: FAIL en el código nuevo.
- [x] **Step 3:** ampliar `_error`.
- [x] **Step 4:** correr `tests/unit/test_telegram.py`. Expected: PASS.
- [x] **Step 5:** commit, push y `setup-bot` desde la rama. Se esperaba «chat not found» y contestó `bad_request`, así que `setup-bot` pasó a probar el grupo con `sendChatAction` e imprimir el texto de Telegram: `Bad Request: PEER_ID_INVALID`. Por eso la Task 2 prueba el grupo en vez de reconocer el texto.

### Task 2: La entrega devuelve la cola intacta

**Files:** Modify `src/discountz/app/deliver.py`, `src/discountz/infra/db.py` (sale `mark_failed`, sin otro uso). Test `tests/integration/test_deliver.py`.

**Interfaces:** Consumes Task 1. Produces `DeliveryResult.forbidden` igual que hoy.

- [x] **Step 1:** prueba `test_lost_access_keeps_the_whole_queue_until_it_returns` con 400 en todo, 403 y 401: dos mensajes y Telegram sin acceso → no intenta el segundo, los dos `pending` con `attempts = 0`; con acceso de nuevo, los dos `sent`. Prueba `test_malformed_message_does_not_hold_the_queue`: rechaza el primero y acepta «escribiendo…» (o contesta 429) → el primero `pending` con un intento y el segundo `sent`.
- [x] **Step 2:** correrlas. Expected: FAIL en los tres primeros casos.
- [x] **Step 3:** si el texto plano también falla, `_no_access` prueba el grupo; `release_outbox` con `rows[i:]` y `code=` en el evento; borrar `mark_failed`.
- [x] **Step 4:** correr el archivo. Expected: PASS. Commit.

### Task 3: Un ciclo en rojo al día

**Files:** Modify `src/discountz/app/cycle.py`, `src/discountz/infra/db.py`. Test `tests/e2e/test_cycle.py`.

**Interfaces:** Produces `db.run_error_since(conn: psycopg.Connection, error_code: str, since: datetime) -> bool`.

- [x] **Step 1:** prueba `test_lost_access_turns_the_cycle_red_once_a_day`: tres ciclos con el bot fuera (T, T + 2 min, T + 1 día) → `exit_code` 1, 0, 1; al volver, 0.
- [x] **Step 2:** correrla. Expected: FAIL, el segundo da 1.
- [x] **Step 3:** implementar `run_error_since` y usarla antes de `finish_run`.
- [x] **Step 4:** correr el archivo. Expected: PASS. Commit.

### Task 4: Sigue una numeración nueva de los mensajes

**Files:** Modify `src/discountz/app/inbox.py`, `src/discountz/infra/db.py`. Test `tests/integration/test_inbox.py`.

**Interfaces:** Produces `db.restart_offset(conn: psycopg.Connection, update_id: int) -> None`; `RESTART_GAP = 10` en `app/inbox.py`.

- [x] **Step 1:** prueba `test_restarted_numbering_is_followed`: con el offset en 900 llegan los ids 100 y 101 → el `/seguir` crea su seguimiento, la lectura siguiente pide desde 102 y el offset queda en 101.
- [x] **Step 2:** correrla. Expected: FAIL, ningún seguimiento.
- [x] **Step 3:** si el primer id del lote queda más de `RESTART_GAP` por debajo del pedido, `restart_offset` y aviso `offset_restarted`.
- [x] **Step 4:** correr el archivo. Expected: PASS, también `test_redelivered_update_creates_one_watch`. Commit.

### Task 5: Documentación y verificación completa

**Files:** Modify `CLAUDE.md`, `README.md`, `docs/estado.md`.

- [ ] **Step 1:** gotcha en `CLAUDE.md`, qué hacer si el bot pierde el acceso en `README.md` y `docs/estado.md` reescrito.
- [ ] **Step 2:** verificación completa e integración. Expected: todo en verde. Commit, push y PR.
