-- Additive prototype storage. Existing role and activity-review data are unchanged.
CREATE TABLE development_settings(version INTEGER PRIMARY KEY,payload TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE development_runs(id TEXT PRIMARY KEY,payload TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE development_calls(run_id TEXT NOT NULL REFERENCES development_runs(id),step INTEGER NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(run_id,step));
CREATE TABLE development_selections(selection_id TEXT PRIMARY KEY,run_id TEXT NOT NULL REFERENCES development_runs(id),candidate_id TEXT NOT NULL);
GRANT SELECT,INSERT ON development_settings TO pd_activity_reviewer;
GRANT SELECT,INSERT,UPDATE ON development_runs,development_calls,development_selections TO pd_activity_reviewer;
ALTER TABLE development_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE development_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE development_calls ENABLE ROW LEVEL SECURITY;
ALTER TABLE development_selections ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON development_settings,development_runs,development_calls,development_selections FROM PUBLIC,anon,authenticated;
CREATE POLICY development_settings_read ON development_settings FOR SELECT TO pd_activity_reviewer USING(true);
CREATE POLICY development_settings_insert ON development_settings FOR INSERT TO pd_activity_reviewer WITH CHECK(true);
CREATE POLICY development_runs_access ON development_runs FOR ALL TO pd_activity_reviewer USING(true) WITH CHECK(true);
CREATE POLICY development_calls_access ON development_calls FOR ALL TO pd_activity_reviewer USING(true) WITH CHECK(true);
CREATE POLICY development_selections_access ON development_selections FOR ALL TO pd_activity_reviewer USING(true) WITH CHECK(true);
