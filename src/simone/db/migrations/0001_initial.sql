-- Feature 1 subset of the target schema (docs/specs/2026-11-24-simone-design.md, "Schema Changes").
-- Later features add their own tables, columns and widened CHECKs in later numbered migrations.

CREATE TYPE brief_status AS ENUM ('running','complete','insufficient','error');
CREATE TYPE topic_type   AS ENUM ('evergreen','current');
CREATE TYPE brief_origin AS ENUM ('api','experiment');

CREATE TABLE briefs (
  id                TEXT PRIMARY KEY,              -- "b_<ulid>"
  topic             TEXT NOT NULL CHECK (char_length(topic) BETWEEN 1 AND 200),  -- trimmed
  origin            brief_origin NOT NULL,         -- R7: experiments never block, never reach the scriptwriter
  topic_type        topic_type,                    -- null until planned
  status            brief_status NOT NULL,
  passed            BOOLEAN,                       -- only when status = 'complete'
  error_detail      TEXT,                          -- reason for 'insufficient' / 'error'
  brief             JSONB,                         -- the selected, validated brief (complete only)
  schema_version    INTEGER NOT NULL,
  rulebook_version  INTEGER,                       -- set at validation
  pins              JSONB,                         -- R8: model + provider per step, embedding model, Exa settings
  langfuse_trace_id TEXT,
  heartbeat_at      TIMESTAMPTZ,                   -- R5: liveness; null unless running
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),   -- researched_at
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK ((status = 'complete') = (passed IS NOT NULL)),
  CHECK ((status = 'complete') = (brief IS NOT NULL)),
  CHECK (status <> 'running' OR heartbeat_at IS NOT NULL)
);

CREATE TABLE verdicts (
  id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  brief_id         TEXT NOT NULL REFERENCES briefs(id) ON DELETE CASCADE,
  criterion        TEXT NOT NULL CHECK (criterion IN ('M1','M3')),
  source           TEXT NOT NULL CHECK (source IN ('code')),
  claim_id         TEXT,                           -- per-claim criteria (M3, M4); NULL otherwise
  verdict          TEXT CHECK (verdict IN ('pass','fail')),
  reason           TEXT,
  rulebook_version INTEGER NOT NULL,
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE brief_events (
  id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  brief_id    TEXT NOT NULL REFERENCES briefs(id) ON DELETE CASCADE,
  kind        TEXT NOT NULL CHECK (kind IN ('created','status_changed')),
  detail      JSONB,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS schema_migrations (
  version     TEXT PRIMARY KEY,
  applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_briefs_status     ON briefs (origin, status, passed);
CREATE INDEX idx_briefs_updated_at ON briefs (updated_at);
CREATE INDEX idx_verdicts_brief    ON verdicts (brief_id, criterion, source, claim_id, created_at);
CREATE INDEX idx_events_brief      ON brief_events (brief_id, created_at);
