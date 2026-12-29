-- 0022_discord (revertir): quita la marca de Discord (el índice cae con la columna).
SET LOCAL lock_timeout = '5s';
SET LOCAL search_path = discountz;

ALTER TABLE outbox DROP COLUMN discord_at;
