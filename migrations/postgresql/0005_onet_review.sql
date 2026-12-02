-- Isolated O*NET pilot: no changes to the existing activity catalogue or mappings.
CREATE TABLE onet_releases (
    version TEXT PRIMARY KEY, attribution TEXT NOT NULL, source_sha256 TEXT NOT NULL
);
CREATE TABLE onet_vocabulary (
    version TEXT NOT NULL REFERENCES onet_releases(version),
    activity_id TEXT NOT NULL, wording TEXT NOT NULL, group_label TEXT NOT NULL,
    PRIMARY KEY(version, activity_id)
);
CREATE TABLE onet_sources (
    source_id TEXT PRIMARY KEY, role_id TEXT NOT NULL,
    pd_id BIGINT NOT NULL REFERENCES position_descriptions(id),
    source_sha256 TEXT NOT NULL, source_json TEXT NOT NULL,
    created_at TEXT NOT NULL, UNIQUE(role_id, source_sha256)
);
CREATE TABLE onet_reviews (
    source_id TEXT NOT NULL REFERENCES onet_sources(source_id),
    version TEXT NOT NULL REFERENCES onet_releases(version),
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
    state TEXT NOT NULL DEFAULT 'draft' CHECK(state IN ('draft','complete')),
    decisions_json TEXT NOT NULL DEFAULT '[]', notes TEXT NOT NULL DEFAULT '',
    reviewer TEXT, updated_at TEXT,
    PRIMARY KEY(source_id, version)
);
CREATE TABLE onet_runs (
    run_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES onet_sources(source_id),
    version TEXT NOT NULL REFERENCES onet_releases(version),
    model_version TEXT NOT NULL, candidates_json TEXT NOT NULL,
    reviewer TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE onet_events (
    request_id TEXT PRIMARY KEY, source_id TEXT NOT NULL,
    version TEXT NOT NULL, revision INTEGER NOT NULL,
    run_id TEXT NOT NULL REFERENCES onet_runs(run_id),
    reviewer TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
    payload_json TEXT NOT NULL, created_at TEXT NOT NULL,
    FOREIGN KEY(source_id, version) REFERENCES onet_reviews(source_id, version),
    UNIQUE(source_id, version, revision)
);
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='pd_activity_reviewer') THEN
        CREATE ROLE pd_activity_reviewer NOLOGIN NOSUPERUSER NOCREATEDB
            NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
    END IF;
END $$;
GRANT USAGE ON SCHEMA public TO pd_activity_reviewer;
GRANT SELECT ON onet_releases, onet_vocabulary, onet_sources,
    onet_reviews, onet_runs, onet_events TO pd_activity_reviewer;
GRANT INSERT ON onet_reviews, onet_runs, onet_events TO pd_activity_reviewer;
GRANT UPDATE ON onet_reviews TO pd_activity_reviewer;
DO $$ DECLARE t TEXT; BEGIN
    FOREACH t IN ARRAY ARRAY['onet_releases','onet_vocabulary','onet_sources',
                            'onet_reviews','onet_runs','onet_events'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('REVOKE ALL ON %I FROM PUBLIC, anon, authenticated', t);
        EXECUTE format('CREATE POLICY onet_read ON %I FOR SELECT TO pd_activity_reviewer USING (true)', t);
    END LOOP;
    FOREACH t IN ARRAY ARRAY['onet_reviews','onet_runs','onet_events'] LOOP
        EXECUTE format('CREATE POLICY onet_insert ON %I FOR INSERT TO pd_activity_reviewer WITH CHECK (true)', t);
    END LOOP;
END $$;
CREATE POLICY onet_update ON onet_reviews FOR UPDATE TO pd_activity_reviewer
    USING (true) WITH CHECK (true);
