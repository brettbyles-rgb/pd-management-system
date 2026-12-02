-- Additive catalogue metadata. Original vocabulary rows and decisions are preserved.
CREATE TABLE onet_activity_details (
    version TEXT NOT NULL,
    activity_id TEXT NOT NULL,
    gwa_id TEXT NOT NULL, gwa_name TEXT NOT NULL,
    iwa_id TEXT NOT NULL, iwa_name TEXT NOT NULL,
    original_dwa_id TEXT, original_wording TEXT,
    variant_suffix TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL CHECK(kind IN ('onet','variant','custom')),
    definition TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(version,activity_id),
    FOREIGN KEY(version,activity_id) REFERENCES onet_vocabulary(version,activity_id),
    UNIQUE(version,original_dwa_id,variant_suffix),
    CHECK ((kind='custom' AND original_dwa_id IS NULL AND original_wording IS NULL AND variant_suffix='')
        OR (kind='onet' AND original_dwa_id IS NOT NULL AND original_wording IS NOT NULL AND variant_suffix='')
        OR (kind='variant' AND original_dwa_id IS NOT NULL AND original_wording IS NOT NULL AND variant_suffix<>''))
);
CREATE TABLE onet_catalogue_events (
    request_id TEXT PRIMARY KEY,
    version TEXT NOT NULL, activity_id TEXT NOT NULL,
    actor TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
    payload_json TEXT NOT NULL, created_at TEXT NOT NULL,
    FOREIGN KEY(version,activity_id) REFERENCES onet_vocabulary(version,activity_id)
);
GRANT SELECT,INSERT ON onet_activity_details,onet_catalogue_events TO pd_activity_reviewer;
GRANT INSERT ON onet_vocabulary TO pd_activity_reviewer;
ALTER TABLE onet_activity_details ENABLE ROW LEVEL SECURITY;
ALTER TABLE onet_catalogue_events ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON onet_activity_details,onet_catalogue_events FROM PUBLIC,anon,authenticated;
CREATE POLICY onet_details_read ON onet_activity_details FOR SELECT TO pd_activity_reviewer USING(true);
CREATE POLICY onet_details_insert ON onet_activity_details FOR INSERT TO pd_activity_reviewer WITH CHECK(true);
CREATE POLICY onet_catalogue_events_read ON onet_catalogue_events FOR SELECT TO pd_activity_reviewer USING(true);
CREATE POLICY onet_catalogue_events_insert ON onet_catalogue_events FOR INSERT TO pd_activity_reviewer WITH CHECK(true);
CREATE POLICY onet_vocabulary_insert ON onet_vocabulary FOR INSERT TO pd_activity_reviewer WITH CHECK(true);
