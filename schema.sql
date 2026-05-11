-- =============================================================
-- schema.sql  –  Dota 2 pipeline full schema
-- =============================================================

-- =============================================================
-- ENUMS
-- =============================================================
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_type t
    JOIN pg_namespace n ON n.oid = t.typnamespace
    WHERE t.typname = 'team_side' AND n.nspname = 'public'
  ) THEN
    CREATE TYPE public.team_side AS ENUM ('RADIANT', 'DIRE');
  END IF;
END $$;

-- =============================================================
-- REFERENCE / DIMENSION TABLES
-- =============================================================

CREATE TABLE IF NOT EXISTS patch (
  patch_id      INTEGER PRIMARY KEY,
  name          TEXT NOT NULL,
  release_date  DATE
);

CREATE TABLE IF NOT EXISTS region (
  region_id     INTEGER PRIMARY KEY,
  name          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mode (
  mode_id       INTEGER PRIMARY KEY,
  name          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lobby_type (
  lobby_type_id INTEGER PRIMARY KEY,
  name          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS team (
  team_id       INTEGER PRIMARY KEY,
  name          TEXT NOT NULL,
  tag           TEXT
);

CREATE TABLE IF NOT EXISTS player (
  player_id        BIGSERIAL PRIMARY KEY,
  steam_account_id INTEGER UNIQUE,
  steam_id64       TEXT UNIQUE,
  persona_name     TEXT,
  country_code     TEXT
);

CREATE TABLE IF NOT EXISTS hero (
  hero_id       INTEGER PRIMARY KEY,
  name          TEXT NOT NULL,
  primary_attr  TEXT
);

CREATE TABLE IF NOT EXISTS item (
  item_id          INTEGER PRIMARY KEY,
  name             TEXT NOT NULL,
  is_consumable    BOOLEAN DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS ability (
  ability_id   INTEGER PRIMARY KEY,
  name         TEXT NOT NULL,
  hero_id      INTEGER REFERENCES hero(hero_id) ON DELETE CASCADE
);

-- =============================================================
-- CORE MATCH TABLES
-- =============================================================

CREATE TABLE IF NOT EXISTS matches (
  match_id         BIGINT PRIMARY KEY,
  start_time       TIMESTAMPTZ,
  duration_sec     INTEGER,
  radiant_win      BOOLEAN,
  patch_id         INTEGER REFERENCES patch(patch_id),
  region_id        INTEGER REFERENCES region(region_id),
  mode_id          INTEGER REFERENCES mode(mode_id),
  lobby_type_id    INTEGER REFERENCES lobby_type(lobby_type_id),
  radiant_team_id  INTEGER REFERENCES team(team_id),
  dire_team_id     INTEGER REFERENCES team(team_id),
  dem_build        TEXT,
  parser_version   TEXT
);

CREATE TABLE IF NOT EXISTS match_player (
  match_id     BIGINT REFERENCES matches(match_id) ON DELETE CASCADE,
  slot         INTEGER,
  player_id    BIGINT REFERENCES player(player_id) ON DELETE SET NULL,
  team_side    public.team_side NOT NULL,
  hero_id      INTEGER REFERENCES hero(hero_id) ON DELETE SET NULL,
  kills        INTEGER DEFAULT 0,
  deaths       INTEGER DEFAULT 0,
  assists      INTEGER DEFAULT 0,
  PRIMARY KEY (match_id, slot),
  CONSTRAINT chk_slot_range CHECK (slot BETWEEN 0 AND 9)
);

CREATE TABLE IF NOT EXISTS match_team_summary (
  match_id     BIGINT REFERENCES matches(match_id) ON DELETE CASCADE,
  team_side    public.team_side NOT NULL,
  team_id      INTEGER REFERENCES team(team_id) ON DELETE SET NULL,
  kills        INTEGER DEFAULT 0,
  towers       INTEGER DEFAULT 0,
  roshans      INTEGER DEFAULT 0,
  PRIMARY KEY (match_id, team_side)
);

CREATE TABLE IF NOT EXISTS match_draft_action (
  match_id     BIGINT REFERENCES matches(match_id) ON DELETE CASCADE,
  seq          INTEGER,
  team_side    public.team_side NOT NULL,
  is_pick      BOOLEAN NOT NULL,
  hero_id      INTEGER REFERENCES hero(hero_id) ON DELETE SET NULL,
  player_slot  INTEGER,
  PRIMARY KEY (match_id, seq)
);

CREATE TABLE IF NOT EXISTS match_player_item_snapshot (
  match_id     BIGINT,
  slot         INTEGER,
  item_slot    INTEGER,
  item_id      INTEGER REFERENCES item(item_id) ON DELETE SET NULL,
  time_sec     INTEGER,
  PRIMARY KEY (match_id, slot, item_slot),
  CONSTRAINT fk_mpis_match_player
    FOREIGN KEY (match_id, slot)
    REFERENCES match_player(match_id, slot)
    ON DELETE CASCADE
);

-- =============================================================
-- INGESTION / PROVENANCE
-- =============================================================

CREATE TABLE IF NOT EXISTS ingestion_run (
  run_id         BIGSERIAL PRIMARY KEY,
  started_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  git_commit     TEXT,
  parser_version TEXT,
  notes          TEXT
);

CREATE TABLE IF NOT EXISTS raw_file (
  file_id      BIGSERIAL PRIMARY KEY,
  file_type    TEXT NOT NULL,
  path         TEXT NOT NULL,
  sha256       TEXT,
  bytes        BIGINT,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS match_ingestion (
  match_id           BIGINT PRIMARY KEY REFERENCES matches(match_id) ON DELETE CASCADE,
  run_id             BIGINT REFERENCES ingestion_run(run_id) ON DELETE SET NULL,
  dem_file_id        BIGINT REFERENCES raw_file(file_id) ON DELETE SET NULL,
  combatlog_file_id  BIGINT REFERENCES raw_file(file_id) ON DELETE SET NULL,
  status             TEXT NOT NULL DEFAULT 'OK',
  error_message      TEXT,
  ingested_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- =============================================================
-- EVENT TABLES
-- =============================================================

CREATE TABLE IF NOT EXISTS match_replay_metadata (
  match_id      BIGINT PRIMARY KEY REFERENCES matches(match_id) ON DELETE CASCADE,
  extracted_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  extractor     TEXT,
  payload       JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS event_kill (
  match_id     BIGINT,
  time_ms      INTEGER,
  seq          INTEGER,
  killer_slot  INTEGER,
  victim_slot  INTEGER,
  PRIMARY KEY (match_id, time_ms, seq),
  FOREIGN KEY (match_id) REFERENCES matches(match_id) ON DELETE CASCADE,
  FOREIGN KEY (match_id, killer_slot) REFERENCES match_player(match_id, slot) ON DELETE SET NULL,
  FOREIGN KEY (match_id, victim_slot) REFERENCES match_player(match_id, slot) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS event_damage (
  match_id           BIGINT,
  time_ms            INTEGER,
  seq                INTEGER,
  actor_slot         INTEGER,
  target_slot        INTEGER,
  amount             INTEGER NOT NULL,
  damage_type        TEXT,
  source_ability_id  INTEGER REFERENCES ability(ability_id) ON DELETE SET NULL,
  source_item_id     INTEGER REFERENCES item(item_id) ON DELETE SET NULL,
  PRIMARY KEY (match_id, time_ms, seq),
  FOREIGN KEY (match_id) REFERENCES matches(match_id) ON DELETE CASCADE,
  FOREIGN KEY (match_id, actor_slot)  REFERENCES match_player(match_id, slot) ON DELETE SET NULL,
  FOREIGN KEY (match_id, target_slot) REFERENCES match_player(match_id, slot) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS event_heal (
  match_id           BIGINT,
  time_ms            INTEGER,
  seq                INTEGER,
  healer_slot        INTEGER,
  target_slot        INTEGER,
  amount             INTEGER NOT NULL,
  source_ability_id  INTEGER REFERENCES ability(ability_id) ON DELETE SET NULL,
  source_item_id     INTEGER REFERENCES item(item_id) ON DELETE SET NULL,
  PRIMARY KEY (match_id, time_ms, seq),
  FOREIGN KEY (match_id) REFERENCES matches(match_id) ON DELETE CASCADE,
  FOREIGN KEY (match_id, healer_slot) REFERENCES match_player(match_id, slot) ON DELETE SET NULL,
  FOREIGN KEY (match_id, target_slot) REFERENCES match_player(match_id, slot) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS event_ability_cast (
  match_id     BIGINT,
  time_ms      INTEGER,
  seq          INTEGER,
  caster_slot  INTEGER,
  ability_id   INTEGER REFERENCES ability(ability_id) ON DELETE SET NULL,
  target_slot  INTEGER,
  PRIMARY KEY (match_id, time_ms, seq),
  FOREIGN KEY (match_id) REFERENCES matches(match_id) ON DELETE CASCADE,
  FOREIGN KEY (match_id, caster_slot) REFERENCES match_player(match_id, slot) ON DELETE SET NULL,
  FOREIGN KEY (match_id, target_slot) REFERENCES match_player(match_id, slot) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS event_item_tx (
  match_id     BIGINT,
  time_ms      INTEGER,
  seq          INTEGER,
  actor_slot   INTEGER,
  item_id      INTEGER REFERENCES item(item_id) ON DELETE SET NULL,
  action_type  TEXT NOT NULL,
  PRIMARY KEY (match_id, time_ms, seq),
  FOREIGN KEY (match_id) REFERENCES matches(match_id) ON DELETE CASCADE,
  FOREIGN KEY (match_id, actor_slot) REFERENCES match_player(match_id, slot) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS event_rune (
  match_id     BIGINT,
  time_ms      INTEGER,
  seq          INTEGER,
  picker_slot  INTEGER,
  rune_type    TEXT,
  PRIMARY KEY (match_id, time_ms, seq),
  FOREIGN KEY (match_id) REFERENCES matches(match_id) ON DELETE CASCADE,
  FOREIGN KEY (match_id, picker_slot) REFERENCES match_player(match_id, slot) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS event_ward (
  match_id     BIGINT,
  time_ms      INTEGER,
  seq          INTEGER,
  placer_slot  INTEGER,
  ward_type    TEXT,
  action_type  TEXT,
  PRIMARY KEY (match_id, time_ms, seq),
  FOREIGN KEY (match_id) REFERENCES matches(match_id) ON DELETE CASCADE,
  FOREIGN KEY (match_id, placer_slot) REFERENCES match_player(match_id, slot) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS event_objective (
  match_id        BIGINT,
  time_ms         INTEGER,
  seq             INTEGER,
  team_side       public.team_side NOT NULL,
  objective_type  TEXT,
  objective_id    TEXT,
  PRIMARY KEY (match_id, time_ms, seq),
  FOREIGN KEY (match_id) REFERENCES matches(match_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS event_chat (
  match_id     BIGINT,
  time_ms      INTEGER,
  seq          INTEGER,
  slot         INTEGER,
  channel      TEXT,
  message      TEXT,
  PRIMARY KEY (match_id, time_ms, seq),
  FOREIGN KEY (match_id) REFERENCES matches(match_id) ON DELETE CASCADE,
  FOREIGN KEY (match_id, slot) REFERENCES match_player(match_id, slot) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS match_gsi_snapshot (
  match_id     BIGINT REFERENCES matches(match_id) ON DELETE CASCADE,
  seq          INT NOT NULL,
  observed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  game_time    DOUBLE PRECISION,
  payload      JSONB NOT NULL,
  PRIMARY KEY (match_id, seq)
);

CREATE TABLE IF NOT EXISTS match_event_raw (
  match_id    BIGINT REFERENCES matches(match_id) ON DELETE CASCADE,
  seq         INT NOT NULL,
  time_ms     INT,
  tick        INT,
  event_type  TEXT NOT NULL,
  payload     JSONB NOT NULL,
  PRIMARY KEY (match_id, seq)
);

-- =============================================================
-- INDEXES
-- =============================================================

CREATE INDEX IF NOT EXISTS idx_matches_patch         ON matches(patch_id);
CREATE INDEX IF NOT EXISTS idx_matches_start         ON matches(start_time);
CREATE INDEX IF NOT EXISTS idx_match_player_hero     ON match_player(hero_id);
CREATE INDEX IF NOT EXISTS idx_match_player_pid      ON match_player(player_id);
CREATE INDEX IF NOT EXISTS idx_kill_time             ON event_kill(match_id, time_ms);
CREATE INDEX IF NOT EXISTS idx_dmg_actor_time        ON event_damage(match_id, actor_slot, time_ms);
CREATE INDEX IF NOT EXISTS idx_dmg_target_time       ON event_damage(match_id, target_slot, time_ms);
CREATE INDEX IF NOT EXISTS idx_gsi_match_time        ON match_gsi_snapshot(match_id, observed_at);
CREATE INDEX IF NOT EXISTS idx_gsi_payload_gin       ON match_gsi_snapshot USING GIN (payload);
CREATE INDEX IF NOT EXISTS idx_replay_meta_gin       ON match_replay_metadata USING GIN (payload);
CREATE INDEX IF NOT EXISTS idx_raw_event_type_time   ON match_event_raw(match_id, event_type, time_ms);
CREATE INDEX IF NOT EXISTS idx_raw_event_payload_gin ON match_event_raw USING GIN (payload);
CREATE INDEX IF NOT EXISTS idx_raw_event_time        ON match_event_raw(match_id, time_ms);

-- =============================================================
-- GRANTS
-- =============================================================

GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO dota;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO dota;
GRANT USAGE ON TYPE public.team_side TO dota;
