-- 0022_discord: marca de lo que ya salió por Discord, aparte del estado de Telegram (ADR 0025).
-- El índice sirve la consulta de cada ciclo: ofertas y resúmenes sin marca que no han vencido.
SET LOCAL lock_timeout = '5s';
SET LOCAL search_path = discountz;

ALTER TABLE outbox ADD COLUMN discord_at timestamptz;

CREATE INDEX outbox_discord_ix ON outbox (expires_at)
  WHERE discord_at IS NULL AND purpose IN ('alert', 'digest');
