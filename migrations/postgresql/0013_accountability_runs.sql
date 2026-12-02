-- Additive scoring storage only. Existing catalogue and review tables unchanged.
CREATE TABLE accountability_runs (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
 budget DOUBLE PRECISION NOT NULL, state TEXT NOT NULL, created DOUBLE PRECISION NOT NULL
);
CREATE TABLE accountability_jobs (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES accountability_runs(id),
 model TEXT NOT NULL, request TEXT NOT NULL, meta TEXT NOT NULL, state TEXT NOT NULL,
 reserved DOUBLE PRECISION NOT NULL, cost DOUBLE PRECISION NOT NULL DEFAULT 0,
 usage TEXT, result TEXT, error TEXT, started DOUBLE PRECISION, elapsed DOUBLE PRECISION,
 ordinal BIGSERIAL UNIQUE
);
CREATE INDEX accountability_jobs_run ON accountability_jobs(run_id,ordinal);
GRANT SELECT,INSERT,UPDATE ON accountability_runs,accountability_jobs TO pd_activity_reviewer;
GRANT USAGE,SELECT ON SEQUENCE accountability_jobs_ordinal_seq TO pd_activity_reviewer;
DO $$ DECLARE t TEXT; BEGIN
 FOREACH t IN ARRAY ARRAY['accountability_runs','accountability_jobs'] LOOP
  EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('REVOKE ALL ON %I FROM PUBLIC,anon,authenticated',t);
  EXECUTE format('CREATE POLICY accountability_read ON %I FOR SELECT TO pd_activity_reviewer USING (true)',t);
  EXECUTE format('CREATE POLICY accountability_insert ON %I FOR INSERT TO pd_activity_reviewer WITH CHECK (true)',t);
  EXECUTE format('CREATE POLICY accountability_update ON %I FOR UPDATE TO pd_activity_reviewer USING (true) WITH CHECK (true)',t);
 END LOOP;
END $$;
