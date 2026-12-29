# Canales de Discord por categoría Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cada oferta sale en el general y se copia al canal de su tema y, si viene de Telegram, al de Telegram.

**Architecture:** `infra/discord.py` lee el secreto y `app/discord.py` decide los canales y copia después de marcar el envío al general.

**Tech Stack:** Python 3.13, pytest. Sin dependencias ni migración.

**Spec:** `docs/superpowers/specs/2026-12-29-discord-categorias-design.md`

## Global Constraints

- Las URL nunca van en logs, `repr` ni errores. Ejecución Native; prueba que falla primero.

## Review Focus

- Líneas del secreto con mayúsculas, `#`, `=`, `:` o espacios de más: se entienden.
- Un canal mal escrito no apaga los demás.
- Tema apagado que entra por un interés: va a `otros`.
- Webhook de una categoría borrado: el general sigue.
- Resumen de la noche: solo en el general.

### Task 1: Lee los webhooks del secreto

**Files:** Modify `src/discountz/infra/discord.py`, `src/discountz/config.py`, `src/discountz/__main__.py`, `.github/workflows/cycle.yml`. Test `tests/unit/test_discord.py`, `tests/unit/test_config.py`.

**Interfaces:** Produces `parse_routes(text: str, allowed: Collection[str]) -> tuple[dict[str, SecretStr], int]` (canales y líneas que no se entendieron); `Settings.discord_webhooks: SecretStr | None`.

- [x] **Step 1:** pruebas. Expected: FAIL.
- [x] **Step 2:** implementarlo. Expected: PASS. Commit.

### Task 2: Reparte cada oferta

**Files:** Modify `src/discountz/app/discord.py`, `src/discountz/app/cycle.py`, `src/discountz/infra/db.py`. Test `tests/integration/test_discord_delivery.py`.

**Interfaces:** Consumes `parse_routes`. Produces `ROUTES: frozenset[str]`; `deliver_discord(..., routes: Mapping[str, DiscordWebhook])`; `CycleDeps.discord_routes`; `DiscordRow.topic` y `.dedup_key`.

- [x] **Step 1:** pruebas de reparto, silencio y canal caído. Expected: FAIL.
- [x] **Step 2:** implementarlo. Expected: PASS. Commit.

### Task 3: Documentación y cierre

- [x] **Step 1:** README, `CLAUDE.md`, `docs/architecture.md`, `docs/estado.md`; verificación completa; revisión; PR.
