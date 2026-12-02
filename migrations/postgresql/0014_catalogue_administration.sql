-- Catalogue lifecycle and review gates for live administration.
CREATE ROLE pd_catalogue_manager LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE;
GRANT pd_management_reader TO pd_catalogue_manager;
CREATE TABLE pd_pathway_preparation(position_description_id bigint PRIMARY KEY REFERENCES position_descriptions(id),activities_reviewed integer NOT NULL DEFAULT 0,mapping_reviewed integer NOT NULL DEFAULT 0);
CREATE TABLE catalogue_status_history(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,pd_id bigint NOT NULL REFERENCES position_descriptions(id),old_status text,new_status text NOT NULL,actor text NOT NULL DEFAULT 'Application',created_at text NOT NULL DEFAULT (CURRENT_TIMESTAMP::text));
CREATE TABLE pd_mapping_reference(pd_id bigint PRIMARY KEY REFERENCES position_descriptions(id),enabled integer NOT NULL CHECK(enabled IN (0,1)),reason text NOT NULL DEFAULT '',titles_json text NOT NULL DEFAULT '{}');
CREATE TABLE mapping_reference_history(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,pd_id bigint NOT NULL REFERENCES position_descriptions(id),enabled integer NOT NULL,reason text NOT NULL,actor text NOT NULL,created_at text NOT NULL DEFAULT (CURRENT_TIMESTAMP::text));
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['pd_pathway_preparation','catalogue_status_history','pd_mapping_reference','mapping_reference_history'] LOOP
  EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('REVOKE ALL ON %I FROM PUBLIC, anon, authenticated',t);
  EXECUTE format('GRANT SELECT ON %I TO pd_management_reader',t);
  EXECUTE format('CREATE POLICY catalogue_read ON %I FOR SELECT TO pd_management_reader USING(true)',t);
 END LOOP;
 FOREACH t IN ARRAY ARRAY['pd_pathway_preparation','pd_mapping_reference','mapping_reference_history','catalogue_status_history','position_description_activities','pd_assigned_job_family_mappings','job_family_import_batches','job_family_entries','pd_job_family_mappings','job_family_adjacency_entries','position_descriptions','validation_events','classification_references'] LOOP
  EXECUTE format('CREATE POLICY catalogue_manage ON %I FOR ALL TO pd_catalogue_manager USING(true) WITH CHECK(true)',t);
 END LOOP;
END $$;
GRANT UPDATE(record_status) ON position_descriptions TO pd_catalogue_manager;
GRANT INSERT,UPDATE ON pd_pathway_preparation,pd_mapping_reference,job_family_import_batches,classification_references TO pd_catalogue_manager;
GRANT INSERT ON mapping_reference_history,validation_events,job_family_entries,job_family_adjacency_entries TO pd_catalogue_manager;
GRANT UPDATE(actor) ON catalogue_status_history TO pd_catalogue_manager;
GRANT INSERT,DELETE ON pd_assigned_job_family_mappings,position_description_activities,pd_job_family_mappings TO pd_catalogue_manager;
GRANT USAGE ON SEQUENCE validation_events_upload_id_seq TO pd_catalogue_manager;
CREATE FUNCTION public.catalogue_status_changed() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
 BEGIN INSERT INTO public.catalogue_status_history(pd_id,old_status,new_status) VALUES(NEW.id,OLD.record_status,NEW.record_status); RETURN NEW; END $$;
REVOKE ALL ON FUNCTION public.catalogue_status_changed() FROM PUBLIC;
CREATE TRIGGER catalogue_status_changed AFTER UPDATE OF record_status ON position_descriptions FOR EACH ROW WHEN (OLD.record_status IS DISTINCT FROM NEW.record_status) EXECUTE FUNCTION public.catalogue_status_changed();
ALTER TABLE position_description_activities ALTER COLUMN created_at SET DEFAULT (CURRENT_TIMESTAMP::text);
CREATE SEQUENCE pd_catalogue_assigned_mapping_seq OWNED BY pd_assigned_job_family_mappings.id;
SELECT setval('pd_catalogue_assigned_mapping_seq',GREATEST(COALESCE(MAX(id),1),1),true) FROM pd_assigned_job_family_mappings;
ALTER TABLE pd_assigned_job_family_mappings ALTER COLUMN id SET DEFAULT nextval('pd_catalogue_assigned_mapping_seq');
GRANT USAGE ON SEQUENCE pd_catalogue_assigned_mapping_seq TO pd_catalogue_manager;
