-- EVE Phase 5: freshness layer and atoms (backend/plans/eve-visual-engine).
-- Additive and idempotent; safe before the code deploys. The code reads these
-- only while EVE_FRESHNESS_ENABLED / EVE_ATOMS_ENABLED are on.

-- Topics whose facts are kept fresh. atoms_pilot marks the pilot topic(s)
-- that may have atoms generated (README Phase 5: one pilot topic first).
CREATE TABLE IF NOT EXISTS eve_topics (
    topic_key   text PRIMARY KEY,
    title       text NOT NULL,
    enabled     boolean NOT NULL DEFAULT true,
    atoms_pilot boolean NOT NULL DEFAULT false,
    created_at  timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE eve_topics ENABLE ROW LEVEL SECURITY;

-- Where a topic's facts come from. content_hash is the hash of the last
-- content that was read; an unchanged hash means nothing is written.
CREATE TABLE IF NOT EXISTS topic_sources (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    topic_key       text NOT NULL REFERENCES eve_topics(topic_key) ON DELETE CASCADE,
    kind            text NOT NULL CHECK (kind IN ('wikipedia', 'rss')),
    ref             text NOT NULL,
    enabled         boolean NOT NULL DEFAULT true,
    content_hash    text,
    last_changed_at timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (topic_key, kind, ref)
);
ALTER TABLE topic_sources ENABLE ROW LEVEL SECURITY;

-- Current value of each fact. epoch goes up by one each time the value changes.
CREATE TABLE IF NOT EXISTS freshness_facts (
    topic_key  text NOT NULL REFERENCES eve_topics(topic_key) ON DELETE CASCADE,
    fact_key   text NOT NULL,
    statement  text NOT NULL,
    value      text NOT NULL,
    terms      text[] NOT NULL DEFAULT '{}',
    source_id  uuid REFERENCES topic_sources(id) ON DELETE SET NULL,
    epoch      integer NOT NULL DEFAULT 1,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (topic_key, fact_key)
);
ALTER TABLE freshness_facts ENABLE ROW LEVEL SECURITY;

-- The daily freshness doc per topic: a snapshot of every fact, written only on
-- a day something changed.
CREATE TABLE IF NOT EXISTS freshness_docs (
    topic_key    text NOT NULL REFERENCES eve_topics(topic_key) ON DELETE CASCADE,
    doc_date     date NOT NULL,
    epoch        integer NOT NULL,
    facts        jsonb NOT NULL,
    content_hash text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (topic_key, doc_date)
);
ALTER TABLE freshness_docs ENABLE ROW LEVEL SECURITY;

-- Which visuals show which fact. A changed fact invalidates only these.
CREATE TABLE IF NOT EXISTS fact_deps (
    topic_key  text NOT NULL,
    fact_key   text NOT NULL,
    vlo_id     uuid NOT NULL REFERENCES visual_learning_objects(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (topic_key, fact_key, vlo_id),
    FOREIGN KEY (topic_key, fact_key) REFERENCES freshness_facts(topic_key, fact_key) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_fact_deps_vlo ON fact_deps (vlo_id);
ALTER TABLE fact_deps ENABLE ROW LEVEL SECURITY;

-- Cost and outcome per topic per day (the "cost per topic per day" report).
-- Only written when a model was called or something changed.
CREATE TABLE IF NOT EXISTS eve_freshness_runs (
    topic_key        text NOT NULL,
    run_date         date NOT NULL,
    sources_checked  integer NOT NULL DEFAULT 0,
    sources_changed  integer NOT NULL DEFAULT 0,
    facts_changed    integer NOT NULL DEFAULT 0,
    facts_added      integer NOT NULL DEFAULT 0,
    vlos_invalidated integer NOT NULL DEFAULT 0,
    atoms_generated  integer NOT NULL DEFAULT 0,
    cost_cents       numeric(12, 4) NOT NULL DEFAULT 0,
    PRIMARY KEY (topic_key, run_date)
);
ALTER TABLE eve_freshness_runs ENABLE ROW LEVEL SECURITY;

-- Atoms: analogies, misconceptions and a question pool per concept, keyed
-- concept#level#lang#epoch (blueprint). A new fact epoch makes a new key.
CREATE TABLE IF NOT EXISTS concept_atoms (
    atom_key    text PRIMARY KEY,
    topic_key   text NOT NULL REFERENCES eve_topics(topic_key) ON DELETE CASCADE,
    concept_key text NOT NULL,
    level       text NOT NULL,
    lang        text NOT NULL,
    epoch       integer NOT NULL,
    payload     jsonb NOT NULL,
    model       text,
    cost_cents  numeric(12, 4) NOT NULL DEFAULT 0,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_concept_atoms_topic ON concept_atoms (topic_key, concept_key);
ALTER TABLE concept_atoms ENABLE ROW LEVEL SECURITY;

INSERT INTO eve_budget_config (key, value, description) VALUES
    ('freshness_max_sources_per_run', 50,  'Sources read per nightly freshness run (oldest change first)'),
    ('atoms_est_cents_per_concept',   0.5, 'Blueprint estimate of atom cost per concept, compared with the measured cost')
ON CONFLICT (key) DO NOTHING;
