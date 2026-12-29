# El bot sin acceso al grupo Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Mientras Telegram no deje escribir al bot en el grupo, la cola se conserva y David recibe un correo al día.

**Architecture:** El cliente de Telegram distingue «el bot no puede entrar al grupo» de «este mensaje está mal armado»; la entrega devuelve la cola intacta y el ciclo sale en rojo una vez al día UTC.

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

**Interfaces:** Produces `TelegramForbidden` con `str(exc)` en `forbidden`, `chat_not_found` o `unauthorized`.

- [ ] **Step 1:** prueba parametrizada `test_lost_access_maps_to_forbidden_with_its_code`: 403 → `forbidden`; 400 «Bad Request: chat not found» → `chat_not_found`; 401 «Unauthorized» → `unauthorized`.
- [ ] **Step 2:** correrla. Expected: FAIL en los dos códigos nuevos.
- [ ] **Step 3:** ampliar `_error`.
- [ ] **Step 4:** correr `tests/unit/test_telegram.py`. Expected: PASS.
- [ ] **Step 5:** commit, push y `setup-bot` desde la rama. Expected: «Telegram respondió chat_not_found».

### Task 2: La entrega devuelve la cola intacta

**Files:** Modify `src/discountz/app/deliver.py`, `src/discountz/infra/db.py` (sale `mark_failed`, sin otro uso). Test `tests/integration/test_deliver.py`.

**Interfaces:** Consumes Task 1. Produces `DeliveryResult.forbidden` igual que hoy.

- [ ] **Step 1:** prueba `test_lost_access_keeps_the_whole_queue_until_it_returns`: dos mensajes y Telegram sin acceso → un solo envío intentado, los dos `pending` con `attempts = 0`; con acceso de nuevo, los dos `sent`.
- [ ] **Step 2:** correrla. Expected: FAIL, el primero queda `failed`.
- [ ] **Step 3:** `release_outbox` con `rows[i:]` y `code=` en el evento; borrar `mark_failed`.
- [ ] **Step 4:** correr el archivo. Expected: PASS. Commit.

### Task 3: Un ciclo en rojo al día

**Files:** Modify `src/discountz/app/cycle.py`, `src/discountz/infra/db.py`. Test `tests/e2e/test_cycle.py`.

**Interfaces:** Produces `db.run_error_since(conn: psycopg.Connection, error_code: str, since: datetime) -> bool`.

- [ ] **Step 1:** prueba `test_lost_access_turns_the_cycle_red_once_a_day`: tres ciclos con el bot fuera (T, T + 2 min, T + 1 día) → `exit_code` 1, 0, 1.
- [ ] **Step 2:** correrla. Expected: FAIL, el segundo da 1.
- [ ] **Step 3:** implementar `run_error_since` y usarla antes de `finish_run`.
- [ ] **Step 4:** correr el archivo. Expected: PASS. Commit.

### Task 4: Documentación y verificación completa

**Files:** Modify `CLAUDE.md`, `README.md`, `docs/estado.md`.

- [ ] **Step 1:** gotcha en `CLAUDE.md`, qué hacer si el bot pierde el acceso en `README.md` y `docs/estado.md` reescrito.
- [ ] **Step 2:** verificación completa e integración. Expected: todo en verde. Commit, push y PR.
