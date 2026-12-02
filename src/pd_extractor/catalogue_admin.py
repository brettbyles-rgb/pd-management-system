"""Catalogue lifecycle controls; only active records enter the explorer."""
from .pd_preparation import preparation_status, publication_blockers
from .database import database_object_exists
from .pathways.adjacency import AdjacencyResolver

STATUSES = {'draft': 'Draft', 'awaiting_publication': 'Awaiting publication', 'active': 'Published', 'withdrawn': 'Withdrawn', 'archived': 'Archived'}


def install_catalogue_schema(connection):
    from .archive_references import install_schema
    install_schema(connection)
    connection.executescript('''
    CREATE TABLE IF NOT EXISTS catalogue_status_history (
        id INTEGER PRIMARY KEY,
        pd_id INTEGER NOT NULL REFERENCES position_descriptions(id),
        old_status TEXT, new_status TEXT NOT NULL,
        actor TEXT NOT NULL DEFAULT 'Application',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TRIGGER IF NOT EXISTS catalogue_status_changed
    AFTER UPDATE OF record_status ON position_descriptions
    WHEN OLD.record_status IS NOT NEW.record_status
    BEGIN
      INSERT INTO catalogue_status_history(pd_id,old_status,new_status)
      VALUES(NEW.id,OLD.record_status,NEW.record_status);
    END;
    ''')


def catalogue_rows(connection, params):
    rows = [dict(r) for r in connection.execute('''SELECT p.id,p.role_id,prep.mapping_reviewed,prep.activities_reviewed,COUNT(*) OVER (PARTITION BY UPPER(TRIM(p.position_description_no))) AS number_count,p.position_description_no AS pd_number,
      p.role_title AS title, p.source_filename, p.classification_grade_band AS grade, p.record_status AS status,
      v.validation_status AS validation, cr.abbreviation AS grade_short,
      NOT EXISTS(SELECT 1 FROM pd_pathway_preparation prep WHERE prep.position_description_id=p.id) AS existing_catalogue,
      COALESCE(
        (SELECT MAX(created_at) FROM catalogue_status_history h WHERE h.pd_id=p.id),
        v.updated_at, '') AS updated
      FROM position_descriptions p LEFT JOIN pd_pathway_preparation prep ON prep.position_description_id=p.id LEFT JOIN validation_records v ON v.position_description_id=p.id
      LEFT JOIN classification_references cr ON cr.raw_label=p.classification_grade_band''')]
    mappings = {}
    framework = {r['code']: dict(r) for r in connection.execute('SELECT code,name,parent_code,level FROM active_job_family_entries')}
    for r in connection.execute('SELECT position_description_id,mapping_rank,mapping_code,mapping_name,mapping_level FROM active_pd_job_family_mappings ORDER BY mapping_rank'):
        mappings.setdefault(r['position_description_id'], []).append(dict(r))
    from .archive_references import states
    references=states(connection)
    q = params.get('q', '').casefold().strip()
    mapping_q = params.get('mapping', '').casefold().strip()
    def matches_mapping(items):
        for item in items:
            code = item['mapping_code']; seen = set()
            while code and code not in seen:
                seen.add(code); node = framework.get(code, {})
                if params.get('mapping_code') and code == params['mapping_code']: return True
                if not params.get('mapping_code') and mapping_q in (code+' '+node.get('name', item['mapping_name'])).casefold(): return True
                code = node.get('parent_code')
        return False
    filtered = []
    counts = {key: 0 for key in STATUSES}
    for row in rows:
        row['mappings'] = mappings.get(row['id'], [])
        reference=references.get(row['id'],{'enabled':1,'reason':''})
        row['reference_enabled']=bool(reference['enabled'])
        row['reference_reason']=reference['reason']
        if params.get('reference') in {'enabled','disabled'} and row['reference_enabled']!=(params['reference']=='enabled'): continue
        if q and q not in (str(row['pd_number'] or '')+' '+str(row['title'] or '')+' '+str(row['source_filename'] or '')).casefold(): continue
        if params.get('grade') and row['grade'] != params['grade']: continue
        if params.get('validation') and row['validation'] != params['validation']: continue
        if (mapping_q or params.get('mapping_code')) and not matches_mapping(row['mappings']): continue
        counts[row['status']] = counts.get(row['status'], 0) + 1
        if not params.get('status') and row['status']=='archived': continue
        if params.get('status') and row['status'] != params['status']: continue
        filtered.append(row)
    sort = params.get('sort', 'title')
    if sort not in {'pd_number','title','grade','status','validation','updated'}: sort = 'title'
    filtered.sort(key=lambda r: (str(r[sort] or '').casefold(), r['id']), reverse=params.get('direction')=='desc')
    page = max(1, int(params.get('page', 1))); size = 25
    page = min(page, max(1, (len(filtered)+size-1)//size))
    result = filtered[(page-1)*size:page*size]
    resolver = AdjacencyResolver(framework,{})
    views_ready = all(database_object_exists(connection,n) for n in ('role_activities','job_family_nodes','role_capabilities'))
    valid_activities = set()
    if result and database_object_exists(connection,'activity_definitions'):
        ids = [r['id'] for r in result]
        placeholders=','.join('?' for _ in ids)
        valid_activities={r['position_description_id'] for r in connection.execute(
            f'''SELECT a.position_description_id FROM position_description_activities a
            LEFT JOIN activity_definitions d ON d.id=a.activity_id WHERE a.position_description_id IN ({placeholders})
            GROUP BY a.position_description_id HAVING COUNT(*)=COUNT(d.cluster_id)''',ids)}
    for row in result:
        primary=row['mappings'][0]['mapping_code'] if row['mappings'] else ''
        row['blockers']=publication_blockers(row['pd_number'] and row['number_count']>1,row['validation'],
            row['mapping_reviewed'] and resolver.path(primary)[0],row['activities_reviewed'] and row['id'] in valid_activities,row['role_id'],views_ready)
    return {'rows':result,'total':len(filtered),'page':page,'page_size':size,'status_counts':counts,
            'mapping_options': sorted(({'code':code,'name':node['name']} for code,node in framework.items()), key=lambda item:(item['name'] or '',item['code'])),
            'grades':sorted({r['grade'] for r in rows if r['grade']}),
            'validations':sorted({r['validation'] for r in rows if r['validation']})}


def change_status(connection, pd_id, payload, actor):
    desired = payload.get('status')
    if desired not in STATUSES: raise ValueError('Choose a valid catalogue status.')
    with connection:
        if getattr(connection,'backend','sqlite') == 'sqlite':
            connection.execute('BEGIN IMMEDIATE')
        row = connection.execute('SELECT record_status FROM position_descriptions WHERE id=?',(pd_id,)).fetchone()
        if row is None: raise KeyError(pd_id)
        if row['record_status'] != payload.get('expected_status'):
            raise ValueError('This role changed since you loaded it. Refresh the catalogue before saving.')
        if desired == row['record_status']: return {'ok':True}
        if desired in {'active','awaiting_publication'}:
            blockers = preparation_status(connection,pd_id)['blockers']
            if blockers: raise ValueError(('Cannot publish: ' if desired=='active' else 'Cannot submit for publication: ')+' '.join(blockers))
        connection.execute('UPDATE position_descriptions SET record_status=? WHERE id=?',(desired,pd_id))
        connection.execute('UPDATE catalogue_status_history SET actor=? WHERE id=(SELECT MAX(id) FROM catalogue_status_history WHERE pd_id=?)',(actor,pd_id))
    return {'ok':True}


def history(connection,pd_id):
    events=[dict(r) for r in connection.execute('SELECT old_status,new_status,actor,created_at FROM catalogue_status_history WHERE pd_id=? ORDER BY id DESC',(pd_id,))]
    for r in connection.execute('SELECT enabled,reason,actor,created_at FROM mapping_reference_history WHERE pd_id=? ORDER BY id DESC',(pd_id,)):
        events.append({'old_status':'Mapping reference','new_status':('Enabled' if r['enabled'] else 'Disabled')+' — '+r['reason'],'actor':r['actor'],'created_at':r['created_at']})
    return sorted(events,key=lambda r:r['created_at'],reverse=True)
