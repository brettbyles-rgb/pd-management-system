CREATE TABLE work_item_passage_calls (
    call_id TEXT PRIMARY KEY,
    review_id TEXT NOT NULL REFERENCES work_item_reviews(review_id),
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','running','complete','failed')),
    request_json TEXT NOT NULL,
    ids_json TEXT NOT NULL,
    matches_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX work_item_passage_review ON work_item_passage_calls(review_id);
GRANT SELECT, INSERT, UPDATE ON work_item_passage_calls TO pd_activity_reviewer;
ALTER TABLE work_item_passage_calls ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON work_item_passage_calls FROM PUBLIC, anon, authenticated;
CREATE POLICY passage_reviewer ON work_item_passage_calls TO pd_activity_reviewer USING (true) WITH CHECK (true);

