"""Per-PD preparation and explicit publication to the local career explorer."""
from __future__ import annotations

import json
import uuid
from .database import database_object_exists, assign_job_family_mappings, job_family_mappings_for_pd
from .pathways.adjacency import AdjacencyResolver
from .constellation_service import GRADE_RUNGS, grade_key


def install_preparation_schema(connection):
    columns = {r['name'] for r in connection.execute('PRAGMA table_info(position_descriptions)')}
    if 'role_id' not in columns:
        connection.execute('ALTER TABLE position_descriptions ADD COLUMN role_id TEXT')
    if 'record_status' not in columns:
        connection.execute("ALTER TABLE position_descriptions ADD COLUMN record_status TEXT NOT NULL DEFAULT 'active'")
    connection.execute('''CREATE TABLE IF NOT EXISTS pd_pathway_preparation (
        position_description_id INTEGER PRIMARY KEY REFERENCES position_descriptions(id),
        activities_reviewed INTEGER NOT NULL DEFAULT 0,
        mapping_reviewed INTEGER NOT NULL DEFAULT 0)''')
    connection.commit()
    from .catalogue_admin import install_catalogue_schema
    install_catalogue_schema(connection)


def stage_upload(connection, pd_id, extracted):
    with connection:
        connection.execute("UPDATE position_descriptions SET role_id=COALESCE(NULLIF(role_id,''), ?), record_status='draft' WHERE id=?", (str(uuid.uuid4()), pd_id))
        connection.execute('INSERT INTO pd_pathway_preparation(position_description_id) VALUES (?) ON CONFLICT(position_description_id) DO NOTHING', (pd_id,))
        connection.execute('UPDATE pd_pathway_preparation SET activities_reviewed=0,mapping_reviewed=0 WHERE position_description_id=?', (pd_id,))
        connection.execute("UPDATE validation_records SET validation_status='Not validated', draft_json=?, section_statuses_json='{}', edited_paths_json='[]', validated_at=NULL WHERE position_description_id=?", (json.dumps(extracted), pd_id))


def invalidate_preparation(connection, pd_id):
    if database_object_exists(connection, 'pd_pathway_preparation'):
        connection.execute("UPDATE position_descriptions SET record_status='draft' WHERE id=? AND EXISTS(SELECT 1 FROM pd_pathway_preparation WHERE position_description_id=?)", (pd_id, pd_id))
        connection.execute("DELETE FROM embeddings WHERE source_type='pd' AND source_id=? AND EXISTS(SELECT 1 FROM pd_pathway_preparation WHERE position_description_id=?)", (str(pd_id),pd_id))
        connection.execute('UPDATE pd_pathway_preparation SET activities_reviewed=0,mapping_reviewed=0 WHERE position_description_id=?', (pd_id,))


def publication_blockers(duplicate,validation,mapping_ready,activity_ready,role_id,views_ready):
    blockers=[]
    if duplicate:
        blockers.append('This PD number is shared by multiple existing records. Resolve the identity conflict before publishing.')
    if validation!='Validated': blockers.append('Validate the extracted PD.')
    if not mapping_ready: blockers.append('Confirm a valid primary job-family mapping.')
    if not activity_ready: blockers.append('Review and save activity assignments.')
    if not role_id: blockers.append('This PD has no stable role identity. Re-upload it through the upload screen.')
    if not views_ready: blockers.append('The explorer reference dataset is not installed in this database.')
    return blockers


def preparation_status(connection, pd_id, model_name=None):
    from .embeddings import DEFAULT_MODEL_NAME
    from .intelligence_prepare import pending_framework_embeddings
    model_name = model_name or DEFAULT_MODEL_NAME
    row=connection.execute('''SELECT p.*, v.validation_status FROM position_descriptions p
        LEFT JOIN validation_records v ON v.position_description_id=p.id WHERE p.id=?''', (pd_id,)).fetchone()
    if row is None:
        raise KeyError(pd_id)
    prep=connection.execute('SELECT * FROM pd_pathway_preparation WHERE position_description_id=?', (pd_id,)).fetchone()
    mappings=job_family_mappings_for_pd(connection,pd_id)
    framework=[dict(r) for r in connection.execute('SELECT code,name,level,parent_code FROM active_job_family_entries ORDER BY sequence,code')]
    resolver=AdjacencyResolver({r['code']:r for r in framework},{})
    mapping_ok=bool(mappings and resolver.path(mappings[0]['mapping_code'])[0])
    activities=[]
    selected=[]
    if database_object_exists(connection,'activity_definitions'):
        activities=[dict(r) for r in connection.execute("SELECT id,plain_label,match_label,cluster_id FROM activity_definitions WHERE cluster_id IS NOT NULL ORDER BY plain_label,id")]
        selected=[str(r['activity_id']) for r in connection.execute('SELECT activity_id FROM position_description_activities WHERE position_description_id=? ORDER BY activity_rank', (pd_id,))]
    known={r['id'] for r in activities}
    reviewed=bool(prep and prep['activities_reviewed'])
    mapping_reviewed=bool(prep and prep['mapping_reviewed'])
    duplicate = row['position_description_no'] and connection.execute(
        'SELECT COUNT(*) AS count FROM position_descriptions WHERE UPPER(TRIM(position_description_no))=UPPER(TRIM(?))',
        (row['position_description_no'],),
    ).fetchone()['count'] > 1
    views_ready = all(database_object_exists(connection,n) for n in ('role_activities','job_family_nodes','role_capabilities'))
    blockers=publication_blockers(duplicate,row['validation_status'],mapping_ok and mapping_reviewed,
        selected and set(selected)<=known and reviewed,row['role_id'],views_ready)
    grade_mapped=grade_key(row['classification_grade_band'] or '') in {grade_key(g) for labels in GRADE_RUNGS for g in labels}
    return {'pd_id':pd_id,'role_id':row['role_id'],'title':row['role_title'], 'grade':row['classification_grade_band'],
        'grade_mapped':grade_mapped,'validation_status':row['validation_status'],
        'similarity_ready': bool(connection.execute("SELECT 1 FROM embeddings WHERE source_type='pd' AND source_id=? AND model_name=?", (str(pd_id),model_name)).fetchone()) and not pending_framework_embeddings(connection,model_name),
        'awaiting_publication':row['record_status']=='awaiting_publication',
        'published':row['record_status']=='active' and not blockers,'blockers':blockers,
        'mappings':mappings,'framework':framework,'activities':activities,'selected_activity_ids':selected,
        'activities_reviewed':reviewed,'mapping_reviewed':mapping_reviewed,
        'evidence':[dict(r) for r in connection.execute("SELECT section_name,item_text FROM pd_list_items WHERE position_description_id=? AND section_name IN ('key_accountabilities','key_knowledge_and_experience') ORDER BY section_name,sequence",(pd_id,))]}


def save_preparation(connection,pd_id,payload):
    current=preparation_status(connection,pd_id)
    if current['validation_status']!='Validated':
        raise ValueError('Validate the PD before reviewing mappings and activities.')
    action=payload.get('action')
    if action=='mapping':
        code=str(payload.get('mapping_code') or '')
        resolver=AdjacencyResolver({r['code']:r for r in current['framework']},{})
        if not resolver.path(code)[0]: raise ValueError('Select a framework node with a valid job-family parent.')
        # Preserve supplementary mappings when changing the primary here.
        codes=[code]+[r['mapping_code'] for r in current['mappings'] if r['mapping_rank']>1 and r['mapping_code']!=code]
        assign_job_family_mappings(connection,pd_id,codes[:3],validation_notes='Confirmed in PD preparation')
        with connection:
            connection.execute('INSERT INTO pd_pathway_preparation(position_description_id) VALUES (?) ON CONFLICT(position_description_id) DO NOTHING',(pd_id,))
            connection.execute('UPDATE pd_pathway_preparation SET mapping_reviewed=1 WHERE position_description_id=?',(pd_id,))
            connection.execute("UPDATE position_descriptions SET record_status='draft' WHERE id=?",(pd_id,))
    elif action=='activities':
        ids=payload.get('activity_ids')
        if not isinstance(ids,list) or not 1<=len(ids)<=14 or len(set(map(str,ids)))!=len(ids):
            raise ValueError('Select between 1 and 14 distinct activities.')
        ids=list(map(str,ids))
        if not set(ids)<={r['id'] for r in current['activities']}: raise ValueError('An activity is not in the current clustered vocabulary.')
        with connection:
            connection.execute('DELETE FROM position_description_activities WHERE position_description_id=?',(pd_id,))
            connection.executemany("INSERT INTO position_description_activities(position_description_id,activity_id,activity_rank,source) VALUES (?,?,?,'human_review')",[(pd_id,aid,i) for i,aid in enumerate(ids,1)])
            connection.execute('INSERT INTO pd_pathway_preparation(position_description_id) VALUES (?) ON CONFLICT(position_description_id) DO NOTHING',(pd_id,))
            connection.execute('UPDATE pd_pathway_preparation SET activities_reviewed=1 WHERE position_description_id=?',(pd_id,))
            connection.execute("UPDATE position_descriptions SET record_status='draft' WHERE id=?",(pd_id,))
    elif action in {'submit','publish'}:  # Older open pages also submit, never publish directly.
        if current['blockers']: raise ValueError(' '.join(current['blockers']))
        with connection:
            connection.execute("UPDATE position_descriptions SET record_status='awaiting_publication' WHERE id=?",(pd_id,))
            connection.execute("INSERT INTO validation_events(position_description_id,event_type,event_details) VALUES (?,'Submitted for publication review',?)",(pd_id,json.dumps({'activity_ids':current['selected_activity_ids'],'mapping_code':current['mappings'][0]['mapping_code']})))
    else: raise ValueError('Unknown preparation action.')
    return preparation_status(connection,pd_id)
