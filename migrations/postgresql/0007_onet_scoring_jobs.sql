CREATE TABLE onet_scoring_jobs (
    job_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES onet_sources(source_id),
    version TEXT NOT NULL REFERENCES onet_releases(version),
    request_sha256 TEXT NOT NULL, prompt_sha256 TEXT NOT NULL,
    catalogue_sha256 TEXT NOT NULL, evidence_json TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('prepared','partial','ready')),
    synthetic INTEGER NOT NULL CHECK(synthetic IN (0,1)),
    actor TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE onet_scoring_batches (
    job_id TEXT NOT NULL REFERENCES onet_scoring_jobs(job_id),
    batch_id TEXT NOT NULL, request_json TEXT NOT NULL,
    PRIMARY KEY(job_id,batch_id)
);
CREATE TABLE onet_scoring_attempts (
    attempt_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL, batch_id TEXT NOT NULL,
    attempt_number INTEGER NOT NULL CHECK(attempt_number BETWEEN 1 AND 3),
    payload_sha256 TEXT NOT NULL, response_json TEXT NOT NULL,
    errors_json TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
    actor TEXT NOT NULL, created_at TEXT NOT NULL,
    FOREIGN KEY(job_id,batch_id) REFERENCES onet_scoring_batches(job_id,batch_id),
    UNIQUE(job_id,batch_id,attempt_number)
);
GRANT SELECT,INSERT ON onet_scoring_jobs,onet_scoring_batches,onet_scoring_attempts TO pd_activity_reviewer;
GRANT UPDATE(state) ON onet_scoring_jobs TO pd_activity_reviewer;
ALTER TABLE onet_scoring_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE onet_scoring_batches ENABLE ROW LEVEL SECURITY;
ALTER TABLE onet_scoring_attempts ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON onet_scoring_jobs,onet_scoring_batches,onet_scoring_attempts FROM PUBLIC,anon,authenticated;
CREATE POLICY scoring_jobs_read ON onet_scoring_jobs FOR SELECT TO pd_activity_reviewer USING(true);
CREATE POLICY scoring_jobs_insert ON onet_scoring_jobs FOR INSERT TO pd_activity_reviewer WITH CHECK(true);
CREATE POLICY scoring_jobs_update ON onet_scoring_jobs FOR UPDATE TO pd_activity_reviewer USING(true) WITH CHECK(true);
CREATE POLICY scoring_batches_read ON onet_scoring_batches FOR SELECT TO pd_activity_reviewer USING(true);
CREATE POLICY scoring_batches_insert ON onet_scoring_batches FOR INSERT TO pd_activity_reviewer WITH CHECK(true);
CREATE POLICY scoring_attempts_read ON onet_scoring_attempts FOR SELECT TO pd_activity_reviewer USING(true);
CREATE POLICY scoring_attempts_insert ON onet_scoring_attempts FOR INSERT TO pd_activity_reviewer WITH CHECK(true);
