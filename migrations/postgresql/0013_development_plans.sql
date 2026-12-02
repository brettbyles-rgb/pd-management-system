-- Anonymous draft-plan review decisions; no changes to role or activity source data.
CREATE TABLE development_plans(id TEXT PRIMARY KEY,payload TEXT NOT NULL,version INTEGER NOT NULL,updated_at TEXT NOT NULL);
GRANT SELECT,INSERT,UPDATE ON development_plans TO pd_activity_reviewer;
ALTER TABLE development_plans ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON development_plans FROM PUBLIC,anon,authenticated;
CREATE POLICY development_plans_access ON development_plans FOR ALL TO pd_activity_reviewer USING(true) WITH CHECK(true);
