-- =================================================================
-- schema_experiment.sql
-- Dota 2 Latency Experiment — PostgreSQL schema
-- =================================================================


-- =================================================================
-- 1. SESSION  (one row per experiment / CSV file pair)
-- =================================================================

CREATE TABLE IF NOT EXISTS exp_session (
    session_id          SERIAL PRIMARY KEY,
    session_date        DATE            NOT NULL,
    combatlog_file      TEXT            NOT NULL,
    tcp_log_file        TEXT,
    mode                TEXT,                       -- 'shuffle'
    num_cycles          INTEGER,
    latency_sequence    INTEGER[],                  -- {20,40,60,80,100}
    team_a_ips          INET[],
    team_b_ips          INET[],
    notes               TEXT,
    created_at          TIMESTAMPTZ     NOT NULL DEFAULT now()
);


-- =================================================================
-- 2. LATENCY INTERVALS  (5-min windows — the core experiment unit)
-- =================================================================

CREATE TABLE IF NOT EXISTS exp_latency_interval (
    interval_id         SERIAL PRIMARY KEY,
    session_id          INTEGER         NOT NULL REFERENCES exp_session(session_id) ON DELETE CASCADE,
    team                TEXT            NOT NULL,   -- 'A' | 'B'
    latency_ms          INTEGER         NOT NULL,
    start_time          TIMESTAMPTZ     NOT NULL,
    end_time            TIMESTAMPTZ,
    duration_sec        NUMERIC,
    status              TEXT,                       -- 'completed' | 'interrupted'
    mode                TEXT,
    cycle               INTEGER
);

CREATE INDEX IF NOT EXISTS idx_interval_session
    ON exp_latency_interval(session_id);
CREATE INDEX IF NOT EXISTS idx_interval_team_latency
    ON exp_latency_interval(session_id, team, latency_ms);
CREATE INDEX IF NOT EXISTS idx_interval_time_range
    ON exp_latency_interval(start_time, end_time);


-- =================================================================
-- 3. LATENCY TIMELINE  (step-level start/end events from TCP client)
-- =================================================================

CREATE TABLE IF NOT EXISTS exp_latency_timeline (
    timeline_id         SERIAL PRIMARY KEY,
    session_id          INTEGER         NOT NULL REFERENCES exp_session(session_id) ON DELETE CASCADE,
    ts                  TIMESTAMPTZ,
    event_type          TEXT,                       -- 'latency_step_start' | 'latency_step_end'
    mode                TEXT,
    cycle               INTEGER,
    team                TEXT,
    latency_ms          INTEGER,
    duration_sec        NUMERIC,
    status              TEXT,
    latency_values      INTEGER[],
    teams               TEXT[],
    message             TEXT
);

CREATE INDEX IF NOT EXISTS idx_timeline_session
    ON exp_latency_timeline(session_id);


-- =================================================================
-- 4. SERVER ACTIONS  (SET_LATENCY / STOP commands per player IP)
-- =================================================================

CREATE TABLE IF NOT EXISTS exp_server_action (
    action_id           SERIAL PRIMARY KEY,
    session_id          INTEGER         NOT NULL REFERENCES exp_session(session_id) ON DELETE CASCADE,
    ts                  TIMESTAMPTZ     NOT NULL,
    event_type          TEXT            NOT NULL,   -- 'server_set_latency' | 'server_stop_inactive'
    server_ip           INET            NOT NULL,
    server_port         INTEGER,
    team                TEXT,
    command             TEXT,                       -- 'SET_LATENCY' | 'STOP'
    latency_ms          INTEGER,
    response            TEXT,
    message             TEXT
);

CREATE INDEX IF NOT EXISTS idx_server_action_session
    ON exp_server_action(session_id);
CREATE INDEX IF NOT EXISTS idx_server_action_ip
    ON exp_server_action(server_ip);


-- =================================================================
-- 5. SESSION EVENTS  (TCP client lifecycle / experiment log)
-- =================================================================

CREATE TABLE IF NOT EXISTS exp_session_event (
    event_id            SERIAL PRIMARY KEY,
    session_id          INTEGER         NOT NULL REFERENCES exp_session(session_id) ON DELETE CASCADE,
    ts                  TIMESTAMPTZ,
    logger              TEXT,
    category            TEXT,                       -- 'session'|'experiment'|'command'|'other'
    event_type          TEXT,
    command_text        TEXT,
    mode                TEXT,
    cycle               INTEGER,
    team                TEXT,
    server_ip           INET,
    server_port         INTEGER,
    latency_ms          INTEGER,
    duration_sec        NUMERIC,
    status              TEXT,
    response            TEXT,
    message             TEXT
);

CREATE INDEX IF NOT EXISTS idx_session_event_session
    ON exp_session_event(session_id, category);


-- =================================================================
-- 6. COMBAT EVENTS  (hits, kills, heals — 31k rows, highest value)
-- =================================================================

CREATE TABLE IF NOT EXISTS exp_combat_event (
    combat_id           SERIAL PRIMARY KEY,
    session_id          INTEGER         NOT NULL REFERENCES exp_session(session_id) ON DELETE CASCADE,
    interval_id         INTEGER         REFERENCES exp_latency_interval(interval_id) ON DELETE SET NULL,
    -- timing
    game_timestamp      TEXT,                       -- '00:04:54.500' (game clock, relative)
    event_wallclock     TIMESTAMPTZ,                -- real wall-clock time
    -- event
    event_type          TEXT            NOT NULL,   -- 'hit' | 'kill' | 'heal'
    source              TEXT,                       -- ability/item name e.g. 'dota_unknown'
    value               INTEGER,
    unit                TEXT,                       -- 'damage' | 'health'
    hp_before           INTEGER,
    hp_after            INTEGER,
    -- actor
    actor               TEXT,
    actor_team          TEXT,
    actor_latency_ms    INTEGER,
    actor_steamid       BIGINT,
    actor_steam_name    TEXT,
    actor_ip            INET,
    actor_is_bot        BOOLEAN,
    -- target
    target              TEXT,
    target_team         TEXT,
    target_latency_ms   INTEGER,
    target_steamid      BIGINT,
    target_steam_name   TEXT,
    target_ip           INET,
    target_is_bot       BOOLEAN
);

CREATE INDEX IF NOT EXISTS idx_combat_session_type
    ON exp_combat_event(session_id, event_type);
CREATE INDEX IF NOT EXISTS idx_combat_interval
    ON exp_combat_event(interval_id);
CREATE INDEX IF NOT EXISTS idx_combat_wallclock
    ON exp_combat_event(event_wallclock);
CREATE INDEX IF NOT EXISTS idx_combat_actor_steam
    ON exp_combat_event(actor_steamid);
CREATE INDEX IF NOT EXISTS idx_combat_target_steam
    ON exp_combat_event(target_steamid);
CREATE INDEX IF NOT EXISTS idx_combat_actor_ip
    ON exp_combat_event(actor_ip);


-- =================================================================
-- 7. ABILITY EVENTS  (casts, modifier gains/losses, game states)
-- =================================================================

CREATE TABLE IF NOT EXISTS exp_ability_event (
    ability_event_id    SERIAL PRIMARY KEY,
    session_id          INTEGER         NOT NULL REFERENCES exp_session(session_id) ON DELETE CASCADE,
    interval_id         INTEGER         REFERENCES exp_latency_interval(interval_id) ON DELETE SET NULL,
    game_timestamp      TEXT,
    event_type          TEXT,           -- 'cast_ability'|'modifier_gain'|'modifier_loss'|'game_state'
    actor               TEXT,
    target              TEXT,
    ability             TEXT,
    modifier            TEXT,
    source              TEXT,
    value               NUMERIC,
    unit                TEXT,
    state               INTEGER,
    state_name          TEXT
);

CREATE INDEX IF NOT EXISTS idx_ability_session
    ON exp_ability_event(session_id, event_type);
CREATE INDEX IF NOT EXISTS idx_ability_interval
    ON exp_ability_event(interval_id);
CREATE INDEX IF NOT EXISTS idx_ability_actor
    ON exp_ability_event(session_id, actor);


-- =================================================================
-- 8. ECONOMY EVENTS  (gold/xp gains, item buys and uses)
-- =================================================================

CREATE TABLE IF NOT EXISTS exp_economy_event (
    economy_id          SERIAL PRIMARY KEY,
    session_id          INTEGER         NOT NULL REFERENCES exp_session(session_id) ON DELETE CASCADE,
    interval_id         INTEGER         REFERENCES exp_latency_interval(interval_id) ON DELETE SET NULL,
    game_timestamp      TEXT,
    event_wallclock     TIMESTAMPTZ,
    event_type          TEXT,           -- 'gold_gain'|'xp_gain'|'buy_item'|'use_item'
    actor               TEXT,
    actor_team          TEXT,
    actor_latency_ms    INTEGER,
    actor_steamid       BIGINT,
    actor_steam_name    TEXT,
    actor_ip            INET,
    actor_is_bot        BOOLEAN,
    item                TEXT,
    value               NUMERIC,
    unit                TEXT            -- 'gold' | 'xp'
);

CREATE INDEX IF NOT EXISTS idx_economy_session_type
    ON exp_economy_event(session_id, event_type);
CREATE INDEX IF NOT EXISTS idx_economy_interval
    ON exp_economy_event(interval_id);
CREATE INDEX IF NOT EXISTS idx_economy_actor_steam
    ON exp_economy_event(actor_steamid);


-- =================================================================
-- 9. BLOCK EVENTS  (first blood, killstreaks, player stats, etc.)
-- =================================================================

CREATE TABLE IF NOT EXISTS exp_block_event (
    block_event_id      SERIAL PRIMARY KEY,
    session_id          INTEGER         NOT NULL REFERENCES exp_session(session_id) ON DELETE CASCADE,
    interval_id         INTEGER         REFERENCES exp_latency_interval(interval_id) ON DELETE SET NULL,
    block_type          TEXT            NOT NULL,
    source_block_id     INTEGER,
    declared_type       TEXT,
    timestamp_sec       NUMERIC,
    attacker_name       TEXT,
    target_name         TEXT,
    source_name         TEXT,
    value               NUMERIC,
    health              INTEGER,
    ability_level       INTEGER,
    gold_reason         TEXT,
    xp_reason           TEXT,
    modifier_type       TEXT,
    modifier_duration   NUMERIC,
    modifier_elapsed    NUMERIC,
    stack_count         INTEGER,
    slow_duration       NUMERIC,
    attacker_team       TEXT,
    target_team         TEXT,
    is_attacker_hero    BOOLEAN,
    is_target_hero      BOOLEAN,
    is_attacker_illusion BOOLEAN,
    is_target_illusion  BOOLEAN,
    is_visible_radiant  BOOLEAN,
    is_visible_dire     BOOLEAN,
    assist_players      TEXT
);

CREATE INDEX IF NOT EXISTS idx_block_session_type
    ON exp_block_event(session_id, block_type);
CREATE INDEX IF NOT EXISTS idx_block_interval
    ON exp_block_event(interval_id);


-- =================================================================
-- 10. RAW EVENTS  (JSONB landing zone for the large events file)
-- =================================================================

CREATE TABLE IF NOT EXISTS exp_raw_event (
    raw_id              SERIAL PRIMARY KEY,
    session_id          INTEGER         NOT NULL REFERENCES exp_session(session_id) ON DELETE CASCADE,
    ts                  TIMESTAMPTZ,
    logger              TEXT,
    category            TEXT,
    event_type          TEXT,
    payload             JSONB           NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_raw_event_session
    ON exp_raw_event(session_id);
CREATE INDEX IF NOT EXISTS idx_raw_event_type
    ON exp_raw_event(session_id, event_type);
CREATE INDEX IF NOT EXISTS idx_raw_event_payload
    ON exp_raw_event USING GIN(payload);


-- =================================================================
-- GRANTS
-- =================================================================

GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO dota;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO dota;
