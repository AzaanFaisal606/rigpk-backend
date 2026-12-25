-- Pakistan PC Picker — SQLite schema
--
-- Two-table design:
--   parts       — one row per unique product (identity, metadata)
--   price_log   — one row per scrape run per product (price history)
--
-- The `parts` table is keyed on (source, source_id) where source_id is a
-- stable slug derived from the product URL.  This lets the same physical
-- product accumulate price history across many scrape runs.
--
-- When migrating to PostgreSQL, swap INTEGER PRIMARY KEY AUTOINCREMENT for
-- SERIAL and remove the PRAGMA lines — everything else is standard SQL.

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS parts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT    NOT NULL,          -- e.g. "czone.com.pk"
    source_id     TEXT    NOT NULL,          -- stable slug from URL
    name          TEXT    NOT NULL,
    category      TEXT    NOT NULL,          -- gpu | cpu | ram | ssd | hdd | psu | case | motherboard | cooling | monitor
    url           TEXT    NOT NULL,
    thumbnail_url TEXT,                      -- product image URL (may be NULL)
    specs         TEXT    DEFAULT NULL,      -- JSON dict e.g. {"brand":"AMD","socket":"AM5"}
    name_norm     TEXT    DEFAULT NULL,      -- lowercased, tokenised, space-padded name for search
    latest_price  INTEGER DEFAULT NULL,      -- newest price_log price; cache, price_log is truth
    is_active     INTEGER NOT NULL DEFAULT 1, -- 0 = not seen in last successful scrape of its source
    last_seen_at  TEXT    DEFAULT NULL,       -- ISO 8601 UTC of the last scrape that saw this part
    delisted_at   TEXT    DEFAULT NULL,      -- ISO 8601 UTC when the sweep marked it inactive
    held_since    TEXT    DEFAULT NULL,      -- ISO 8601 UTC start of the run that first kept it unseen (STALE chip + hold limit)
    thumb_sm_url  TEXT    DEFAULT NULL,      -- ~180px variant of thumbnail_url for list views (NULL = use thumbnail_url)
    created_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (source, source_id)
);

CREATE TABLE IF NOT EXISTS price_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    part_id    INTEGER NOT NULL REFERENCES parts(id) ON DELETE CASCADE,
    price_pkr  INTEGER,                      -- NULL means out of stock / price hidden
    scraped_at TEXT NOT NULL,               -- ISO 8601 UTC
    UNIQUE (part_id, scraped_at)            -- prevent duplicate runs
);

CREATE TABLE IF NOT EXISTS part_details (
    part_id        INTEGER PRIMARY KEY REFERENCES parts(id) ON DELETE CASCADE,
    raw            TEXT    NOT NULL,   -- JSON of details_raw; never read by the API
    raw_hash       TEXT    NOT NULL,   -- sha256 of canonical JSON of raw
    overview       TEXT,
    highlights     TEXT    NOT NULL,   -- JSON list
    specs          TEXT    NOT NULL,   -- JSON list of [group, label, value]
    parser_version INTEGER NOT NULL,
    updated_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Fast lookups used by the future web backend
CREATE INDEX IF NOT EXISTS idx_parts_category ON parts(category);
CREATE INDEX IF NOT EXISTS idx_parts_source   ON parts(source);
-- Search matches `name_norm LIKE '% token%'`, which cannot use an index for the
-- leading wildcard, but category-scoped searches still narrow the scan first.
CREATE INDEX IF NOT EXISTS idx_parts_category_active ON parts(category, is_active);
-- idx_parts_cat_active_price (category, is_active, latest_price) — covers the
-- market page's list_parts() query, filter + ORDER BY in one index — is
-- created in _migrate() instead of here, on purpose: it's not safe in this
-- executescript(), which runs before _migrate()'s ALTERs add latest_price
-- and is_active to a database created before this file's CREATE TABLE
-- carried those columns.
CREATE INDEX IF NOT EXISTS idx_price_log_part ON price_log(part_id);
CREATE INDEX IF NOT EXISTS idx_price_log_time ON price_log(scraped_at);
-- Serves the "latest price per part" correlated subquery in list_parts():
-- SELECT id FROM price_log WHERE part_id = ? ORDER BY scraped_at DESC LIMIT 1.
-- Covering, so the subquery resolves from the index alone.
CREATE INDEX IF NOT EXISTS idx_price_log_latest ON price_log(part_id, scraped_at DESC, id);

-- Small key/value store for counters that are expensive to compute but cheap
-- to remember. Exists because of Turso's row-read billing: a live
-- `SELECT COUNT(*) FROM price_log` reads every one of the ~68k rows, and
-- /api/stats served that on every request. The count is written once per
-- scrape by refresh_price_log_count() and read back as a single row.
CREATE TABLE IF NOT EXISTS app_meta (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS shared_builds (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  code       TEXT NOT NULL UNIQUE,
  build_json TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_shared_builds_code ON shared_builds(code);

-- Prebuilt PCs scraped from retailers (separate from individual parts)
-- components is a JSON object: {"cpu": "...", "gpu": "...", "ram": "...", ...}
CREATE TABLE IF NOT EXISTS prebuilts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT    NOT NULL,          -- e.g. "zestrogaming.com"
    source_id     TEXT    NOT NULL,          -- stable slug from URL
    name          TEXT    NOT NULL,
    url           TEXT    NOT NULL,
    thumbnail_url TEXT,
    price_pkr     INTEGER,                   -- NULL = price hidden / out of stock
    components    TEXT    DEFAULT NULL,      -- JSON: {"cpu":..., "gpu":..., "ram":..., ...}
    name_norm     TEXT    DEFAULT NULL,      -- lowercased, tokenised, space-padded name for search
    scraped_at    TEXT    NOT NULL,
    is_active     INTEGER NOT NULL DEFAULT 1, -- 0 = not seen in last successful scrape of its source
    last_seen_at  TEXT    DEFAULT NULL,       -- ISO 8601 UTC of the last scrape that saw this prebuilt
    delisted_at   TEXT    DEFAULT NULL,      -- ISO 8601 UTC when the sweep marked it inactive
    held_since    TEXT    DEFAULT NULL,      -- as in parts
    thumb_sm_url  TEXT    DEFAULT NULL,      -- as in parts
    created_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (source, source_id)
);

CREATE INDEX IF NOT EXISTS idx_prebuilts_source    ON prebuilts(source);
CREATE INDEX IF NOT EXISTS idx_prebuilts_price     ON prebuilts(price_pkr);

-- Precomputed price trends — one row per (category, group, scrape_date).
-- A "group" is either a model (gpu/cpu, e.g. "RTX 4070") or a spec bucket
-- (e.g. ram "DDR4-3200"); group_type discriminates. Rebuilt after each scrape
-- from price_log via rebuild_price_trends(). Denormalized rollup — no FK to
-- parts, so a trend point survives even after its source listings go OOS.
CREATE TABLE IF NOT EXISTS price_trends (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    category      TEXT    NOT NULL,          -- gpu | cpu | ram | ...
    group_type    TEXT    NOT NULL,          -- 'model' | 'spec'
    group_key     TEXT    NOT NULL,          -- "RTX 4070" | "Ryzen 5 5600X" | "DDR4-3200"
    scrape_date   TEXT    NOT NULL,          -- YYYY-MM-DD (one snapshot bucket)
    sample_count  INTEGER NOT NULL,          -- listings before trim
    used_count    INTEGER NOT NULL,          -- listings the center value used
    center_price  INTEGER NOT NULL,          -- chained matched-basket index, anchored in PKR
    method        TEXT    NOT NULL,          -- 'matched_basket_median' (first date, or first date
                                              -- after a chain break: center_price is a real median)
                                              -- | 'matched_basket_chained' (later date: center_price
                                              -- is the previous level times the matched-basket ratio)
    min_price     INTEGER NOT NULL,          -- band low  (basket p25 at the chained level; n<4 full)
    max_price     INTEGER NOT NULL,          -- band high (basket p75 at the chained level; n<4 full)
    basket_size   INTEGER NOT NULL DEFAULT 0, -- parts priced on this date that were ALSO priced on
                                              -- the previous date in the series; for the FIRST date
                                              -- of a series (no previous date) this is just that
                                              -- date's own listing count, same as sample_count
    median_price  INTEGER DEFAULT NULL,      -- real median of every listing on this date
    low_price     INTEGER DEFAULT NULL,      -- real cheapest listing on this date
    high_price    INTEGER DEFAULT NULL,      -- real priciest listing on this date
    computed_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (category, group_type, group_key, scrape_date)
);

CREATE INDEX IF NOT EXISTS idx_trends_lookup
    ON price_trends(category, group_type, group_key, scrape_date);

-- One row per scraper run per source. Written by the orchestrators whether the
-- run succeeded or not, so "this retailer's data is stale" is a recorded fact
-- rather than something inferred from row counts. The landing page reads the
-- latest row per source to decide whether to show the STALE ribbon.
--
-- ok = 1 means the run is trusted and everything it did not see was swept.
-- ok = 0 means at least one category could not be scraped or was held by the
-- sweep check: its unseen rows stay active with held_since set. The run's
-- healthy categories were still swept.
CREATE TABLE IF NOT EXISTS scrape_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT    NOT NULL,          -- e.g. "amdhouse.pk"
    kind        TEXT    NOT NULL DEFAULT 'parts',   -- 'parts' | 'prebuilt'
    started_at  TEXT    NOT NULL,          -- ISO 8601 UTC
    finished_at TEXT    NOT NULL,          -- ISO 8601 UTC
    products    INTEGER NOT NULL DEFAULT 0,-- items the scraper returned
    ok          INTEGER NOT NULL DEFAULT 0,-- 1 = trusted run, sweep applied
    swept       INTEGER NOT NULL DEFAULT 0,-- rows marked inactive by the sweep, expired holds included
    before_active INTEGER,                   -- active rows for this source before the run
    after_active  INTEGER,                   -- active rows for this source after the run
    error       TEXT                        -- failure summary when ok = 0
);

CREATE INDEX IF NOT EXISTS idx_scrape_runs_source
    ON scrape_runs(source, kind, finished_at);

-- Rows rejected by upsert_products' guards. Not user-facing — this exists so an
-- over-broad blocklist term is discoverable instead of silently eating real
-- products. `rule` names exactly which guard fired.
--
-- Deduped on (source, url) — the same rejected listing shows up again every
-- weekly scrape, so a repeat rejection UPDATEs this row (bumping
-- times_rejected, moving last_seen_at) instead of appending a fresh one
-- forever. url is what the rejected payload always carries at the point the
-- guards fire; source_id isn't derived until a row passes them. The unique
-- index that backs the dedup (and the ON CONFLICT below) is created in
-- _migrate() rather than here, since CREATE TABLE IF NOT EXISTS never runs
-- again on a DB that already has this table pre-dedup.
CREATE TABLE IF NOT EXISTS quarantined_rows (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    source         TEXT NOT NULL,
    name           TEXT NOT NULL,
    category       TEXT NOT NULL,
    price_pkr      INTEGER,
    url            TEXT,
    rule           TEXT NOT NULL,          -- "min_price:gpu:4000" | "blocklist:global:combo" | "blocklist:monitor:keyboard"
    times_rejected INTEGER NOT NULL DEFAULT 1,
    first_seen_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    last_seen_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- idx_quarantine_time (on last_seen_at) and the (source, url) unique index
-- are created in _migrate() instead of here — an existing DB's table
-- predates the last_seen_at column, and this file's CREATE TABLE IF NOT
-- EXISTS never re-runs to add it, so an index on it here would fail on
-- every such DB before _migrate() gets a chance to add the column.

-- ─────────────────────────────────────────────────────────────────────────────
-- Accounts: Better Auth tables (frontend/lib/auth.ts, runs on Vercel).
--
-- Generated by the Better Auth CLI (`npx auth@1.7.29 generate`, better-auth
-- 1.7.29, Kysely + libSQL, google provider + jwt plugin + user.additionalFields
-- displayName, statusLine, avatar) against an empty DB, then made idempotent (IF NOT EXISTS) by
-- hand. Column names are Better Auth's camelCase; regenerate and diff after a
-- Better Auth upgrade. Better Auth never migrates on its own: these tables
-- exist only because this file creates them. A column added later also goes in
-- db/accounts.py ACCOUNT_COLUMNS (existing DBs).
--
-- FK cascades are NOT relied on (no PRAGMA foreign_keys remotely): Better Auth
-- deletes a user's sessions/accounts itself, and its delete-user hook calls
-- FastAPI's DELETE /api/me/data first.
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS "user" (
    "id"            text not null primary key,
    "name"          text not null,
    "email"         text not null unique,
    "emailVerified" integer not null,
    "image"         text,
    "createdAt"     date not null,
    "updatedAt"     date not null,
    "displayName"   text,
    "statusLine"    text,
    "avatar"        text
);

CREATE TABLE IF NOT EXISTS "session" (
    "id"        text not null primary key,
    "expiresAt" date not null,
    "token"     text not null unique,
    "createdAt" date not null,
    "updatedAt" date not null,
    "ipAddress" text,
    "userAgent" text,
    "userId"    text not null references "user" ("id") on delete cascade
);

CREATE TABLE IF NOT EXISTS "account" (
    "id"                    text not null primary key,
    "accountId"             text not null,
    "providerId"            text not null,
    "userId"                text not null references "user" ("id") on delete cascade,
    "accessToken"           text,
    "refreshToken"          text,
    "idToken"               text,
    "accessTokenExpiresAt"  date,
    "refreshTokenExpiresAt" date,
    "scope"                 text,
    "password"              text,
    "createdAt"             date not null,
    "updatedAt"             date not null
);

CREATE TABLE IF NOT EXISTS "verification" (
    "id"         text not null primary key,
    "identifier" text not null,
    "value"      text not null,
    "expiresAt"  date not null,
    "createdAt"  date not null,
    "updatedAt"  date not null
);

-- jwks: signing keys of Better Auth's jwt plugin. FastAPI (backend/auth.py)
-- reads public keys from here instead of fetching /api/auth/jwks.
--   id          text  the JWT header's `kid`
--   publicKey   text  JSON string of a public JWK as jose's exportJWK() writes
--                     it, WITHOUT kid/alg/use: default alg EdDSA gives
--                     {"crv":"Ed25519","x":"<base64url>","kty":"OKP"}
--   privateKey  text  private JWK, encrypted with BETTER_AUTH_SECRET (a JSON
--                     string of the ciphertext). Never read it outside Better Auth.
--   createdAt   date  stored as ISO 8601 UTC text, e.g. 2026-12-01T18:34:16.881Z
--   expiresAt   date  null unless key rotation is configured (it isn't)
--   alg         text  e.g. "EdDSA"; null on rows from older versions = EdDSA
--   crv         text  e.g. "Ed25519"
CREATE TABLE IF NOT EXISTS "jwks" (
    "id"         text not null primary key,
    "publicKey"  text not null,
    "privateKey" text not null,
    "createdAt"  date not null,
    "expiresAt"  date,
    "alg"        text,
    "crv"        text
);

CREATE INDEX IF NOT EXISTS "session_userId_idx" ON "session" ("userId");
CREATE INDEX IF NOT EXISTS "account_userId_idx" ON "account" ("userId");
CREATE INDEX IF NOT EXISTS "verification_identifier_idx" ON "verification" ("identifier");

-- ─────────────────────────────────────────────────────────────────────────────
-- Accounts data (FastAPI /api/me, db/accounts.py). user_id is Better Auth's
-- "user"."id" (text). No FK to "user" or parts: cascades aren't relied on
-- remotely, so DELETE /api/me/data removes these rows explicitly, and parts
-- are never deleted (the sweep only sets is_active = 0).
-- ─────────────────────────────────────────────────────────────────────────────

-- One row per saved build; the parts live in `items` (JSON array, one entry
-- per slot: slot, qty, part_id, source, url, name, category, thumbnail_url,
-- price_at_save, check, optional webx_id). Listing 10 builds reads 10 rows.
CREATE TABLE IF NOT EXISTS saved_builds (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         TEXT    NOT NULL,
    name            TEXT    NOT NULL,
    items           TEXT    NOT NULL DEFAULT '[]',
    created_at      TEXT    NOT NULL,             -- ISO 8601 UTC
    updated_at      TEXT    NOT NULL,             -- ISO 8601 UTC
    last_checked_at TEXT    DEFAULT NULL,         -- ISO 8601 UTC of the last live check
    check_count     INTEGER NOT NULL DEFAULT 0    -- completed live checks
);

CREATE INDEX IF NOT EXISTS idx_saved_builds_user ON saved_builds (user_id, updated_at);

-- A user's bookmarked parts. The PK makes toggling idempotent; no snapshot,
-- the list reads the parts row live.
CREATE TABLE IF NOT EXISTS bookmarks (
    user_id    TEXT    NOT NULL,
    part_id    INTEGER NOT NULL,
    created_at TEXT    NOT NULL,                  -- ISO 8601 UTC
    PRIMARY KEY (user_id, part_id)
);

-- ─────────────────────────────────────────────────────────────────────────────
-- Agent builds (db/agent_builds.py): 12 curated builds, a new row per tier and
-- weekly publish. Older rows stay as history. No FK to parts, as above.
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS agent_builds (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    tier            TEXT    NOT NULL,             -- "1440p-medium" (agent_builds/tiers.py)
    is_current      INTEGER NOT NULL DEFAULT 1,   -- 1 = the build the site shows for this tier
    published_at    TEXT    NOT NULL,             -- ISO 8601 UTC, one value per publish run
    description     TEXT    NOT NULL,
    items           TEXT    NOT NULL,             -- JSON array, same shape as saved_builds.items
    swaps           TEXT    NOT NULL DEFAULT '[]', -- JSON: [{slot, reason, text, from}] against the build before it
    summary         TEXT    NOT NULL DEFAULT '{}', -- JSON: gpu, cpu, their scores, ram_gb, ssd_gb
    total_pkr       INTEGER NOT NULL,             -- total when published
    checked_total   INTEGER NOT NULL,             -- total at the last live check
    alert_total     INTEGER NOT NULL,             -- total the last price alert was measured from
    status          TEXT    NOT NULL DEFAULT 'ok', -- 'ok' | 'sold_out' (a part is, at the last live check)
    last_checked_at TEXT    DEFAULT NULL,         -- ISO 8601 UTC of the last check a store answered
    UNIQUE (tier, published_at)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_builds_current ON agent_builds (tier) WHERE is_current = 1;
