-- Isolated highlight experiments; existing reviews and the shared catalogue are unchanged.
CREATE TABLE component_reviews (
    review_id TEXT PRIMARY KEY, pd_id BIGINT NOT NULL,
    version TEXT NOT NULL REFERENCES work_item_catalogues(version),
    source_hash TEXT NOT NULL, source_json TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'draft' CHECK(state IN ('draft','complete')),
    selections_json TEXT NOT NULL DEFAULT '[]',
    checked_json TEXT NOT NULL DEFAULT '[]', links_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL, UNIQUE(pd_id,version,source_hash)
);

CREATE TABLE component_calls (
    call_id TEXT PRIMARY KEY, review_id TEXT NOT NULL REFERENCES component_reviews(review_id),
    phase TEXT NOT NULL CHECK(phase IN ('tasks','activities','restored','links')),
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','running','complete','failed')),
    request_json TEXT NOT NULL, response_json TEXT, results_json TEXT, error TEXT,
    started_at TEXT, finished_at TEXT
);

CREATE TABLE component_events (
    request_id TEXT PRIMARY KEY, review_id TEXT NOT NULL REFERENCES component_reviews(review_id),
    revision INTEGER NOT NULL, actor TEXT NOT NULL, payload_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL, result_json TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE(review_id,revision)
);

CREATE TABLE component_experiments (
 experiment_id TEXT PRIMARY KEY, pd_id BIGINT NOT NULL,
 version TEXT NOT NULL REFERENCES work_item_catalogues(version),
 source_hash TEXT NOT NULL, source_json TEXT NOT NULL, components_json TEXT NOT NULL,
 actor TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX component_experiment_pd ON component_experiments(pd_id,version,created_at);
GRANT SELECT, INSERT ON component_experiments,component_reviews,component_calls,component_events TO pd_activity_reviewer;
GRANT UPDATE ON component_reviews,component_calls TO pd_activity_reviewer;
DO $$ DECLARE t TEXT; BEGIN
 FOREACH t IN ARRAY ARRAY['component_experiments','component_reviews','component_calls','component_events'] LOOP
  EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('REVOKE ALL ON %I FROM PUBLIC,anon,authenticated',t);
  EXECUTE format('CREATE POLICY component_read ON %I FOR SELECT TO pd_activity_reviewer USING (true)',t);
  EXECUTE format('CREATE POLICY component_insert ON %I FOR INSERT TO pd_activity_reviewer WITH CHECK (true)',t);
 END LOOP;
 FOREACH t IN ARRAY ARRAY['component_reviews','component_calls'] LOOP
  EXECUTE format('CREATE POLICY component_update ON %I FOR UPDATE TO pd_activity_reviewer USING (true)',t);
 END LOOP;
END $$;
