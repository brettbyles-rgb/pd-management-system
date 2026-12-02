-- Separate review generation: the original onet_* pilot remains unchanged.
CREATE TABLE work_item_catalogues (
    version TEXT PRIMARY KEY, catalogue_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE work_item_reviews (
    review_id TEXT PRIMARY KEY, pd_id BIGINT NOT NULL,
    version TEXT NOT NULL REFERENCES work_item_catalogues(version),
    source_hash TEXT NOT NULL, source_json TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'draft' CHECK(state IN ('draft','complete')),
    selections_json TEXT NOT NULL DEFAULT '[]',
    checked_json TEXT NOT NULL DEFAULT '[]', links_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL, UNIQUE(pd_id,version,source_hash)
);
CREATE TABLE work_item_calls (
    call_id TEXT PRIMARY KEY, review_id TEXT NOT NULL REFERENCES work_item_reviews(review_id),
    phase TEXT NOT NULL CHECK(phase IN ('tasks','activities','restored','links')),
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','running','complete','failed')),
    request_json TEXT NOT NULL, response_json TEXT, results_json TEXT, error TEXT,
    started_at TEXT, finished_at TEXT
);
CREATE TABLE work_item_events (
    request_id TEXT PRIMARY KEY, review_id TEXT NOT NULL REFERENCES work_item_reviews(review_id),
    revision INTEGER NOT NULL, actor TEXT NOT NULL, payload_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL, result_json TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE(review_id,revision)
);
CREATE TABLE work_item_catalogue_events (
    event_id TEXT PRIMARY KEY, version TEXT NOT NULL REFERENCES work_item_catalogues(version),
    revision INTEGER NOT NULL, actor TEXT NOT NULL, payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL, UNIQUE(version,revision)
);
GRANT SELECT, INSERT ON work_item_catalogue_events TO pd_activity_reviewer;
GRANT SELECT ON work_item_catalogues,work_item_reviews,work_item_calls,work_item_events TO pd_activity_reviewer;
GRANT INSERT ON work_item_reviews,work_item_calls,work_item_events TO pd_activity_reviewer;
GRANT UPDATE ON work_item_reviews,work_item_calls TO pd_activity_reviewer;
DO $$ DECLARE t TEXT; BEGIN
    FOREACH t IN ARRAY ARRAY['work_item_catalogues','work_item_reviews','work_item_calls','work_item_events','work_item_catalogue_events'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
        EXECUTE format('REVOKE ALL ON %I FROM PUBLIC,anon,authenticated',t);
        EXECUTE format('CREATE POLICY work_item_read ON %I FOR SELECT TO pd_activity_reviewer USING (true)',t);
    END LOOP;
    FOREACH t IN ARRAY ARRAY['work_item_reviews','work_item_calls','work_item_events','work_item_catalogue_events'] LOOP
        EXECUTE format('CREATE POLICY work_item_insert ON %I FOR INSERT TO pd_activity_reviewer WITH CHECK (true)',t);
    END LOOP;
    FOREACH t IN ARRAY ARRAY['work_item_reviews','work_item_calls'] LOOP
        EXECUTE format('CREATE POLICY work_item_update ON %I FOR UPDATE TO pd_activity_reviewer USING (true) WITH CHECK (true)',t);
    END LOOP;
END $$;
