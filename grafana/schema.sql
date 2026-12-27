-- Design 018: the score dashboard's tables. scripts/round-scores.py applies this
-- before every load, so it must stay idempotent: a later column arrives as
-- ALTER TABLE ... ADD COLUMN IF NOT EXISTS, never as an edit of a CREATE.

CREATE TABLE IF NOT EXISTS rounds (
    run_id          text        NOT NULL,  -- the session, e.g. 20261028_004906_acct1
    mission_index   integer     NOT NULL,  -- the mission's index, or the reading's order in a log
    started_at      timestamptz,           -- NULL for a round from a log
    ended_at        timestamptz NOT NULL,  -- the time axis
    score           integer,               -- NULL: the panel was not read
    kills           integer,
    deaths          integer,
    assists         integer,
    wingman_version text,
    tags            jsonb       NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (run_id, mission_index)
);
CREATE INDEX IF NOT EXISTS rounds_ended_at ON rounds (ended_at);
CREATE INDEX IF NOT EXISTS rounds_tags ON rounds USING gin (tags);
-- 2026-10-29 (operator): a round with a manual takeover is kept, with its count,
-- and charted apart from wingman's own rounds.
ALTER TABLE rounds ADD COLUMN IF NOT EXISTS manual_takeovers integer NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS changes (         -- loaded from grafana/changes.yaml
    at    timestamptz NOT NULL,               -- the start of the first session that flew it
    label text        NOT NULL,
    ref   text,                               -- the ADR or document behind it
    PRIMARY KEY (at, label)
);

CREATE TABLE IF NOT EXISTS squadron_rankings (  -- Phase 3, ADR 166
    run_id  text        NOT NULL,                -- the session that read it
    read_at timestamptz NOT NULL,
    rank    integer     NOT NULL,                -- the squadron's place on the leaderboard
    tags    jsonb       NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (run_id, read_at)
);
-- 2026-10-31 (operator): the squadron's trophy count, read on the same row.
ALTER TABLE squadron_rankings ADD COLUMN IF NOT EXISTS trophies bigint;

-- 2026-11-15 (operator): the resource trail on the dashboard (Performance 008).
-- One row per `RESOURCE elapsed=…` line of a session log (wingman/resource_monitor.py),
-- keyed by the session's start (its log's first line) and the sample's elapsed
-- seconds, so a log read again while its session runs adds only the new lines.
CREATE TABLE IF NOT EXISTS resource_samples (
    session_start timestamptz NOT NULL,
    elapsed_s     integer     NOT NULL,
    at            timestamptz NOT NULL,  -- the time axis
    rss_mb        integer,               -- wingman's own VmRSS; NULL: the line said n/a
    anon_mb       integer,
    mi_use_mb     integer,               -- malloc live
    mi_free_mb    integer,               -- freed but retained in glibc's arena
    shmem_mb      integer,
    peak_rss_mb   integer,
    swap_mb       integer,
    threads       integer,
    fds           integer,
    ocr_med       real,                  -- seconds, over the interval since the last sample
    ocr_p95       real,
    n_ocr         integer,
    pool_depth    integer,
    game_rss_mb   integer,               -- summed over the game's processes: a trend, not a footprint
    game_swap_mb  integer,
    sys_swap_mb   integer,
    load1         real,
    load5         real,
    load15        real,
    PRIMARY KEY (session_start, elapsed_s)
);
CREATE INDEX IF NOT EXISTS resource_samples_at ON resource_samples (at);
-- 2026-12-19 (operator): the machine's memory in use (MemTotal - MemAvailable)
-- and VS Code's anonymous memory, 0 while it was closed (ADR 244). NULL before
-- the sampler logged them.
ALTER TABLE resource_samples ADD COLUMN IF NOT EXISTS sys_used_mb integer;
ALTER TABLE resource_samples ADD COLUMN IF NOT EXISTS vscode_anon_mb integer;

CREATE TABLE IF NOT EXISTS resource_sessions (
    session_start    timestamptz PRIMARY KEY,
    run_id           text,                 -- from the log's run-file line; NULL: none yet
    verdict          text,                 -- the RESOURCE SUMMARY's VERDICT line
    trim_released_mb integer,              -- STANDBY's malloc_trim
    complete         boolean NOT NULL DEFAULT false,  -- the log can grow no more
    tags             jsonb   NOT NULL DEFAULT '{}'::jsonb
);

-- 2026-11-08 (operator): one name per jet on the jet panels. The lobby's label is
-- read by OCR (ADR 167), which spells one jet more than one way (A-6 INTRUDER and
-- A-6-INTRUDER, F-106 and F106 DELTA DART) and can cut a name short (J-20 MI), so
-- each spelling on record maps to a jet here: spellings with the same letters and
-- digits are one jet, as in wingman.jet_name.same_jet, and a spelling whose
-- letters and digits start a more common jet's, and only that jet's, is that jet
-- cut short. A jet shows its most common spelling. The panels join this view on
-- tags->>'jet'; the rows keep the spelling that was read.
CREATE OR REPLACE VIEW jet_names AS
WITH spellings AS (
    SELECT tags->>'jet' AS spelling,
           regexp_replace(upper(tags->>'jet'), '[^A-Z0-9]', '', 'g') AS letters,
           count(*) AS rounds
    FROM rounds
    WHERE tags->>'jet' IS NOT NULL
    GROUP BY 1
), jets AS (
    SELECT letters, sum(rounds) AS rounds FROM spellings GROUP BY 1
), cut_from AS (
    SELECT short.letters AS short, short.rounds AS short_rounds,
           long.letters AS long, long.rounds
    FROM jets short
    JOIN jets long ON long.letters <> short.letters
                  AND starts_with(long.letters, short.letters)
), likeliest AS (
    SELECT DISTINCT ON (short) short, short_rounds, long, rounds
    FROM cut_from
    ORDER BY short, rounds DESC, long
), cut_short AS (
    SELECT l.short, l.long
    FROM likeliest l
    JOIN cut_from c USING (short)
    WHERE l.rounds > l.short_rounds
    GROUP BY l.short, l.long
    HAVING bool_and(starts_with(l.long, c.long) OR starts_with(c.long, l.long))
), names AS (
    SELECT DISTINCT ON (letters) letters, spelling AS name
    FROM spellings
    ORDER BY letters, rounds DESC, spelling
)
SELECT s.spelling, n.name AS jet
FROM spellings s
LEFT JOIN cut_short c ON c.short = s.letters
JOIN names n ON n.letters = coalesce(c.long, s.letters);

-- 2026-11-16 (operator): the runtime trend HTML's figures on the dashboard
-- (tests/runtime_performance_tracking.py). One row per session and figure of
-- PerformanceTracker's run file (docs/performance/{current,release}/run_*.json):
-- each crop's OCR read time, and `reaction`, the missile warning to flares.
CREATE TABLE IF NOT EXISTS run_timings (
    run_id          text        NOT NULL,  -- the session, e.g. 20261115_210159_acct2
    figure          text        NOT NULL,  -- a crop (incoming, health, …) or reaction
    started_at      timestamptz NOT NULL,  -- the time axis
    ended_at        timestamptz,
    wingman_version text,
    n               integer     NOT NULL,  -- samples; the weight of the mean
    mean            real,                  -- seconds
    p50             real,
    p95             real,
    p99             real,
    tags            jsonb       NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (run_id, figure)
);
CREATE INDEX IF NOT EXISTS run_timings_started_at ON run_timings (started_at);

-- Design 023 (2026-12-22): every row names the host that flew it, and every key holds
-- it. VEDA and its peers fly the same account prefixes, so two hosts' sessions can share
-- a run_id or a start second. Every row loaded before the fleet is VEDA's, which the
-- default says. Each key is replaced once, when it does not hold `host` yet.
ALTER TABLE rounds ADD COLUMN IF NOT EXISTS host text NOT NULL DEFAULT 'veda';
ALTER TABLE squadron_rankings ADD COLUMN IF NOT EXISTS host text NOT NULL DEFAULT 'veda';
ALTER TABLE resource_samples ADD COLUMN IF NOT EXISTS host text NOT NULL DEFAULT 'veda';
ALTER TABLE resource_sessions ADD COLUMN IF NOT EXISTS host text NOT NULL DEFAULT 'veda';
ALTER TABLE run_timings ADD COLUMN IF NOT EXISTS host text NOT NULL DEFAULT 'veda';
DO $$
DECLARE
    t        record;
    pk       name;
    has_host boolean;
BEGIN
    FOR t IN SELECT * FROM (VALUES
        ('rounds',            'run_id, mission_index, host'),
        ('squadron_rankings', 'run_id, read_at, host'),
        ('resource_samples',  'session_start, elapsed_s, host'),
        ('resource_sessions', 'session_start, host'),
        ('run_timings',       'run_id, figure, host')) AS v(tbl, cols)
    LOOP
        SELECT c.conname, bool_or(a.attname = 'host') INTO pk, has_host
        FROM pg_constraint c
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
        WHERE c.conrelid = t.tbl::regclass AND c.contype = 'p'
        GROUP BY c.conname;
        IF pk IS NULL OR NOT has_host THEN
            IF pk IS NOT NULL THEN
                EXECUTE format('ALTER TABLE %I DROP CONSTRAINT %I', t.tbl, pk);
            END IF;
            EXECUTE format('ALTER TABLE %I ADD PRIMARY KEY (%s)', t.tbl, t.cols);
        END IF;
    END LOOP;
END
$$;

-- Design 023: the CPU package temperature and mean frequency at each sample, so the
-- dashboard can show a machine throttling. NULL before the sampler logged them.
ALTER TABLE resource_samples ADD COLUMN IF NOT EXISTS cpu_temp_c real;
ALTER TABLE resource_samples ADD COLUMN IF NOT EXISTS cpu_mhz integer;

-- Design 023: each run file's machine card (its `host` block: the machine, its power,
-- the code's tree, the config's hash and the data that flew) and the main loop's tick
-- summary. One row per session; the Fleet panels compare hosts with it.
CREATE TABLE IF NOT EXISTS session_cards (
    run_id          text        NOT NULL,
    host            text        NOT NULL,
    started_at      timestamptz NOT NULL,  -- the time axis
    ended_at        timestamptz,
    wingman_version text,
    card            jsonb       NOT NULL DEFAULT '{}'::jsonb,
    tick            jsonb,                 -- NULL before the run file kept it
    PRIMARY KEY (run_id, host)
);
CREATE INDEX IF NOT EXISTS session_cards_started_at ON session_cards (started_at);

-- acct4's pilot is Dan, not mobius4 (operator, 2026-12-26). The ingest renames what it still
-- has a stats file for; this renames the rounds rebuilt from logs that are gone.
UPDATE rounds SET tags = jsonb_set(tags, '{account}', '"dan"') WHERE tags->>'account' = 'mobius4';
UPDATE squadron_rankings SET tags = jsonb_set(tags, '{account}', '"dan"')
    WHERE tags->>'account' = 'mobius4';
UPDATE resource_sessions SET tags = jsonb_set(tags, '{account}', '"dan"')
    WHERE tags->>'account' = 'mobius4';
UPDATE run_timings SET tags = jsonb_set(tags, '{account}', '"dan"')
    WHERE tags->>'account' = 'mobius4';

-- ADR 255: each round's score against its airframe (the account and the jet), in points
-- of VEDA's average airframe, so hosts compare whatever jets they drew. VEDA's rounds set
-- every expectation: an airframe's mean is pulled toward its jet's with the weight of 16
-- rounds and a jet's toward VEDA's mean with the weight of 5, so an airframe or jet VEDA
-- never flew takes the level above it. Wingman's own read rounds with a jet only.
CREATE OR REPLACE VIEW jet_adjusted_rounds AS
WITH flown AS (
    SELECT r.host, r.run_id, r.mission_index, r.ended_at, r.tags, r.score,
           coalesce(r.tags->>'account', '') AS account, j.jet
    FROM rounds r
    JOIN jet_names j ON j.spelling = r.tags->>'jet'
    WHERE r.manual_takeovers = 0 AND r.score IS NOT NULL
), veda_mean AS (
    SELECT avg(score) AS mean FROM flown WHERE host = 'veda'
), jet_expected AS (
    SELECT jet, (sum(score) + 5 * (SELECT mean FROM veda_mean)) / (count(*) + 5) AS expected
    FROM flown WHERE host = 'veda'
    GROUP BY jet
), airframe_expected AS (
    SELECT f.account, f.jet,
           (coalesce(sum(f.score) FILTER (WHERE f.host = 'veda'), 0)
              + 16 * coalesce(max(je.expected), (SELECT mean FROM veda_mean)))
             / (count(*) FILTER (WHERE f.host = 'veda') + 16) AS expected
    FROM flown f
    LEFT JOIN jet_expected je USING (jet)
    GROUP BY f.account, f.jet
)
SELECT f.host, f.run_id, f.mission_index, f.ended_at, f.account, f.jet, f.tags, f.score,
       a.expected,
       f.score * (SELECT mean FROM veda_mean) / nullif(a.expected, 0) AS adjusted
FROM flown f
JOIN airframe_expected a USING (account, jet);

-- ADR 258: the round a team's seats flew together, named after the leader's row
-- (`run_id:mission_index`), the same on every seat's row. NULL: a seat's round is missing. The
-- team, the seat and the party are tags (`team`, `seat`, `party`), which the tags box filters
-- by; `seats` is the team's size when that is more than two (ADR 267).
ALTER TABLE rounds ADD COLUMN IF NOT EXISTS pair text;
CREATE INDEX IF NOT EXISTS rounds_pair ON rounds (pair) WHERE pair IS NOT NULL;

-- ADR 259: one row per round a team's seats flew together, for the team panels and the
-- standings below. `team_score` is every seat's score added up, NULL when one went unread or
-- was taken over by hand. A team of three or more (ADR 267) has its members in one: their
-- mean score, their jets, the tags they share and the smaller baseline; `seats` is its size.
-- A later column goes last: CREATE OR REPLACE VIEW takes a new one nowhere else.
-- `adjusted` is ADR 255's jet-adjusted score with one difference: a round a team flew
-- together sets no expectation, because a jet flown only in a team would be measured against
-- that team's own rounds and its lead would vanish. It is NULL unless VEDA flew every seat's
-- jet for 5 rounds or more outside a team (the baselines).
CREATE OR REPLACE VIEW team_rounds AS
WITH veda AS (
    SELECT a.account, a.jet, a.score
    FROM jet_adjusted_rounds a
    JOIN rounds r USING (host, run_id, mission_index)
    WHERE a.host = 'veda' AND r.pair IS NULL
), veda_mean AS (
    SELECT avg(score) AS mean FROM veda
), jet_expected AS (
    SELECT jet, count(*) AS rounds,
           (sum(score) + 5 * (SELECT mean FROM veda_mean)) / (count(*) + 5) AS expected
    FROM veda
    GROUP BY jet
), airframe AS (
    SELECT account, jet, count(*) AS rounds, sum(score) AS total
    FROM veda
    GROUP BY account, jet
), seats AS (
    SELECT r.pair, r.run_id, r.started_at, r.ended_at, r.tags, n.jet,
           CASE WHEN r.manual_takeovers = 0 THEN r.score END AS score,
           r.kills, r.deaths, r.assists,
           coalesce(j.rounds, 0) AS baseline,
           CASE WHEN r.manual_takeovers = 0 AND j.rounds >= 5 THEN
               r.score * (SELECT mean FROM veda_mean)
                 / nullif((coalesce(a.total, 0) + 16 * j.expected)
                            / (coalesce(a.rounds, 0) + 16), 0)
           END AS adjusted
    FROM rounds r
    LEFT JOIN jet_names n ON n.spelling = r.tags->>'jet'
    LEFT JOIN jet_expected j ON j.jet = n.jet
    LEFT JOIN airframe a ON a.jet = n.jet AND a.account = coalesce(r.tags->>'account', '')
    WHERE r.pair IS NOT NULL
), members AS (
    SELECT pair, count(*) AS flown,
           CASE WHEN count(jet) = count(*)
                THEN string_agg(jet, ' and ' ORDER BY tags->>'account') END AS jet,
           min(baseline) AS baseline,
           CASE WHEN count(score) = count(*) THEN round(avg(score))::integer END AS mean_score,
           CASE WHEN count(score) = count(*) THEN sum(score)::integer END AS score,
           CASE WHEN count(kills) = count(*) THEN sum(kills)::integer END AS kills,
           CASE WHEN count(deaths) = count(*) THEN sum(deaths)::integer END AS deaths,
           CASE WHEN count(assists) = count(*) THEN sum(assists)::integer END AS assists,
           CASE WHEN count(adjusted) = count(*) THEN sum(adjusted) END AS adjusted
    FROM seats
    WHERE tags->>'seat' = 'member'
    GROUP BY pair
), shared_tags AS (
    SELECT pair, jsonb_object_agg(key, value) AS tags
    FROM (SELECT s.pair, t.key, t.value
          FROM seats s
          JOIN members m USING (pair)
          CROSS JOIN LATERAL jsonb_each(s.tags) t
          WHERE s.tags->>'seat' = 'member'
          GROUP BY s.pair, t.key, t.value, m.flown
          HAVING count(*) = m.flown) every_member
    GROUP BY pair
)
SELECT l.pair, l.tags->>'team' AS team, l.run_id AS session, l.started_at, l.ended_at,
       l.tags AS leader_tags, t.tags AS member_tags,
       l.jet AS leader_jet, m.jet AS member_jet,
       l.baseline AS leader_baseline, m.baseline AS member_baseline,
       l.score AS leader_score, m.mean_score AS member_score,
       l.score + m.score AS team_score,
       l.kills + m.kills AS kills, l.deaths + m.deaths AS deaths,
       l.assists + m.assists AS assists,
       l.adjusted + m.adjusted AS adjusted,
       (m.flown + 1)::integer AS seats
FROM seats l
JOIN members m USING (pair)
JOIN shared_tags t USING (pair)
WHERE l.tags->>'seat' = 'leader';

-- ADR 259: how each team stands over every round on record, worked out by
-- scripts/round-scores.py on each load, because the interval and the verdict are
-- wingman/session_compare.py's (whole sessions resampled) and not SQL's. Replaced on each
-- load. `firm` is false when the interval is only the range of the session means.
CREATE TABLE IF NOT EXISTS team_standings (
    team             text PRIMARY KEY,
    rounds           integer NOT NULL,   -- flown together, read and with no takeover
    left_out         integer NOT NULL,   -- flown together, unread or taken over
    sessions         integer NOT NULL,   -- the leader's sessions those rounds are from
    score            real,               -- every seat's score a round; NULL: no round yet
    score_low        real,               -- NULL: a single session has no interval
    score_high       real,
    score_firm       boolean NOT NULL,
    score_verdict    text    NOT NULL,
    leader           real,
    member           real,               -- a member's, a round
    kills            real,               -- every seat's, a round
    deaths           real,
    assists          real,
    adjusted         real,               -- NULL: no round with a baseline for every jet
    adjusted_low     real,
    adjusted_high    real,
    adjusted_firm    boolean NOT NULL,
    adjusted_verdict text    NOT NULL,
    jets             text    NOT NULL    -- the leader's and the members', most flown first
);
-- ADR 267: the team's size, and its score a round for each seat, which the order and the
-- verdicts go by: a team of three adds up three scores.
ALTER TABLE team_standings ADD COLUMN IF NOT EXISTS seats integer NOT NULL DEFAULT 2;
ALTER TABLE team_standings ADD COLUMN IF NOT EXISTS seat_score real;

-- ADR 265: what went wrong in each round. NULL: not recorded for it, which is not zero.
-- A crash is a death the kill card named nobody for. A slow spell is one under 300 KPH
-- (ADR 264), and slow_s the seconds in them. An arena exit is a confirmed RETURN TO BATTLE.
ALTER TABLE rounds ADD COLUMN IF NOT EXISTS crashes integer;
ALTER TABLE rounds ADD COLUMN IF NOT EXISTS slow_spells integer;
ALTER TABLE rounds ADD COLUMN IF NOT EXISTS slow_s real;
ALTER TABLE rounds ADD COLUMN IF NOT EXISTS arena_exits integer;

-- Operator, 2026-12-27: the match's mean frame rate, the game's own figure (Research 017), for
-- every machine. NULL: it was not read for this round.
ALTER TABLE rounds ADD COLUMN IF NOT EXISTS avg_fps real;

-- ADR 265: each host's last 3 days of rounds against the 14 before, a row a figure, worked
-- out by scripts/round-scores.py on each load as team_standings is, and replaced each time.
CREATE TABLE IF NOT EXISTS regressions (
    host            text    NOT NULL,
    figure          text    NOT NULL,   -- a column of `rounds`
    recent          real,               -- a round, over the last 3 days
    before          real,               -- what the same jets did a round in the 14 before
    change          real,
    low             real,               -- the change's 95% interval
    high            real,
    firm            boolean NOT NULL,   -- false: too few sessions for a 95% interval
    verdict         text    NOT NULL,
    recent_rounds   integer NOT NULL,
    recent_sessions integer NOT NULL,
    before_rounds   integer NOT NULL,
    recent_from     timestamptz,
    PRIMARY KEY (host, figure)
);
