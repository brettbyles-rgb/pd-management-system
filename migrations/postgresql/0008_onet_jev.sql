-- Durable Jev execution; separate from legacy assignments and scoring formats.
CREATE TABLE onet_jev_jobs (
 job_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES onet_sources(source_id),
 version TEXT NOT NULL REFERENCES onet_releases(version), fingerprint TEXT NOT NULL UNIQUE,
 source_hash TEXT NOT NULL, evidence_json TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE onet_jev_batches (
 job_id TEXT NOT NULL REFERENCES onet_jev_jobs(job_id), batch_id TEXT NOT NULL,
 request_json TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending'
 CHECK(state IN ('pending','running','complete','failed')),
 started_at TEXT, finished_at TEXT, response_json TEXT, rows_json TEXT,
 error TEXT, elapsed_seconds DOUBLE PRECISION,
 PRIMARY KEY(job_id,batch_id)
);
GRANT SELECT,INSERT ON onet_jev_jobs,onet_jev_batches TO pd_activity_reviewer;
GRANT UPDATE(state,started_at,finished_at,response_json,rows_json,error,elapsed_seconds) ON onet_jev_batches TO pd_activity_reviewer;
GRANT INSERT ON onet_sources TO pd_activity_reviewer;
CREATE POLICY onet_source_snapshot_insert ON onet_sources FOR INSERT TO pd_activity_reviewer WITH CHECK(true);
ALTER TABLE onet_jev_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE onet_jev_batches ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON onet_jev_jobs,onet_jev_batches FROM PUBLIC,anon,authenticated;
CREATE POLICY jev_jobs_read ON onet_jev_jobs FOR SELECT TO pd_activity_reviewer USING(true);
CREATE POLICY jev_jobs_insert ON onet_jev_jobs FOR INSERT TO pd_activity_reviewer WITH CHECK(true);
CREATE POLICY jev_batches_read ON onet_jev_batches FOR SELECT TO pd_activity_reviewer USING(true);
CREATE POLICY jev_batches_insert ON onet_jev_batches FOR INSERT TO pd_activity_reviewer WITH CHECK(true);
CREATE POLICY jev_batches_update ON onet_jev_batches FOR UPDATE TO pd_activity_reviewer USING(true) WITH CHECK(true);
