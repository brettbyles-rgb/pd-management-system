"""Durable, resumable Jev requests. Never retry an uncertain paid request."""
import json
import time
import uuid
from pathlib import Path
from contextlib import nullcontext
from .onet_review import ReviewError, digest, encode, now, open_review
from .onet_catalogue import catalogue
from .onet_scoring_pilot import prepare_evidence, build_requests
from .jev_scoring import build_payload, evaluate, validate_result


def role_source(c, pd_id, *, manual=False):
    pd=c.execute('SELECT id,role_id,role_title,position_description_no,record_status FROM position_descriptions WHERE id=?',(pd_id,)).fetchone()
    if not pd or pd['record_status']=='withdrawn' or (not manual and not pd['role_id']):
        raise ReviewError('Active PD not found',404)
    purpose='\n'.join(r['section_text'] for r in c.execute("SELECT section_text FROM pd_sections WHERE position_description_id=? AND LOWER(section_name) IN ('primary_purpose','role purpose','purpose') ORDER BY id",(pd_id,)).fetchall())
    items=[{'source_id':str(r['id']),'text':r['item_text']} for r in c.execute("SELECT id,item_text FROM pd_list_items WHERE position_description_id=? AND section_name='key_accountabilities' ORDER BY sequence,id",(pd_id,)).fetchall()]
    raw={'purpose':purpose,'accountabilities':items}
    if not manual and '\ufffd' in encode(raw): raise ReviewError('Resolve extraction errors in the PD before scoring',409)
    return dict(pd),raw


def prepare(c, pd, raw, version, actor):
    if not raw['purpose'].strip():
        raise ReviewError('This PD has no extracted role purpose. Add or restore its purpose in PD validation before generating suggestions. No scoring requests have been sent.',409)
    root=Path(__file__).resolve().parents[2]
    rules=json.loads((root/'docs/onet-boilerplate-exclusions-v1.json').read_text(encoding='utf-8'))
    evidence=prepare_evidence(raw['purpose'],raw['accountabilities'],rules)
    source={'title':pd['role_title'],'purpose':raw['purpose'],
            'accountabilities':[{'id':a['source_id'],'text':a['text']} for a in evidence['included'][1:]],
            'exclusions':evidence['excluded'],'exclusion_version':rules['version'],
            'live_source_hash':digest(raw),'pd_number':pd['position_description_no']}
    source_hash=digest(source)
    source_id=str(uuid.uuid5(uuid.NAMESPACE_URL,pd['role_id']+source_hash))
    c.execute('INSERT INTO onet_sources VALUES(?,?,?,?,?,?) ON CONFLICT(role_id,source_sha256) DO NOTHING',
              (source_id,pd['role_id'],pd['id'],source_hash,encode(source),now()))
    source_id=c.execute('SELECT source_id FROM onet_sources WHERE role_id=? AND source_sha256=?',(pd['role_id'],source_hash)).fetchone()['source_id']
    words=catalogue(c,version)
    if not words or any(not a.get('iwa_id') or not a.get('gwa_id') for a in words):
        raise ReviewError('A complete activity catalogue is required',409)
    spec=(root/'docs/onet-dwa-scoring-prompt-draft.md').read_text(encoding='utf-8')
    prompt='### Task\n'+spec.split('### Task\n',1)[1].split('\n---\n',1)[0]
    requests=build_requests(words,evidence,prompt,digest(raw))
    batches=[]
    for request in requests:
        payload=build_payload(request); questions=list(payload['questions'].items())
        for start in range(0,len(questions),35):
            batches.append((request['batch']+'-'+str(start//35),{**payload,'questions':dict(questions[start:start+35])}))
    fingerprint=digest([source_id,version,batches])
    existing=c.execute('SELECT job_id FROM onet_jev_jobs WHERE fingerprint=?',(fingerprint,)).fetchone()
    if existing:return status(c,existing['job_id'])
    job_id=str(uuid.uuid5(uuid.NAMESPACE_URL,'jev:'+fingerprint))
    c.execute('INSERT INTO onet_jev_jobs VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(fingerprint) DO NOTHING',
              (job_id,source_id,version,fingerprint,digest(raw),encode(evidence),actor,now()))
    # Send immutable batch inserts in one network exchange on PostgreSQL.
    pipeline=c._connection.pipeline() if hasattr(c,'_connection') else nullcontext()
    with pipeline:
        for bid,payload in batches:
            c.execute('INSERT INTO onet_jev_batches(job_id,batch_id,request_json) VALUES(?,?,?) ON CONFLICT(job_id,batch_id) DO NOTHING',
                      (job_id,bid,encode(payload)))
    return status(c,job_id)


def status(c,job_id):
    job=c.execute('SELECT * FROM onet_jev_jobs WHERE job_id=?',(job_id,)).fetchone()
    if not job: raise ReviewError('Scoring job not found',404)
    # Do not repeatedly transfer all 875 model answers just to display progress.
    if getattr(c,'backend','')=='postgresql':
        batches=c.execute("SELECT batch_id,state,started_at,error,COALESCE((response_json::jsonb->'usage'->>'input_tokens')::bigint,0) AS tokens FROM onet_jev_batches WHERE job_id=? ORDER BY batch_id",(job_id,)).fetchall()
        tokens=sum(b['tokens'] for b in batches)
    else:
        batches=c.execute('SELECT batch_id,state,started_at,error,response_json FROM onet_jev_batches WHERE job_id=? ORDER BY batch_id',(job_id,)).fetchall()
        tokens=sum(json.loads(b['response_json']).get('usage',{}).get('input_tokens',0) for b in batches if b['response_json'])
    counts={s:sum(b['state']==s for b in batches) for s in ('pending','running','complete','failed')}
    return {'job_id':job_id,'source_id':job['source_id'],'version':job['version'],'counts':counts,
            'total':len(batches),'state':'ready' if counts['complete']==len(batches) else 'incomplete',
            'estimated_cost_usd':tokens*.042/1e6,
            'errors':[{'batch':b['batch_id'],'message':b['error']} for b in batches if b['error']],
            'running_since':[b['started_at'] for b in batches if b['state']=='running']}


def step(connect,job_id,key):
    if not key: raise ReviewError('Jev API access is not configured',503)
    c=connect()
    try:
        # Lock the job to serialise claims, including across replicas/tabs.
        if getattr(c,'backend','')=='postgresql':
            # Jobs are deliberately immutable: SELECT FOR UPDATE would require
            # UPDATE permission that the restricted account does not have.
            c.execute('SELECT pg_advisory_xact_lock(hashtext(?))',('jev-dispatch:'+job_id,))
        job=c.execute('SELECT * FROM onet_jev_jobs WHERE job_id=?',(job_id,)).fetchone()
        if not job: raise ReviewError('Scoring job not found',404)
        batch=c.execute("SELECT * FROM onet_jev_batches WHERE job_id=? AND state='pending' ORDER BY batch_id LIMIT 1",(job_id,)).fetchone()
        if not batch: return status(c,job_id)
        c.execute("UPDATE onet_jev_batches SET state='running',started_at=? WHERE job_id=? AND batch_id=?",(now(),job_id,batch['batch_id']))
        c.commit()  # Reserve durably before contacting provider; never auto-repeat running tasks.
        # Keep the connection, but no transaction or lock, while calling Jev.
        start=time.perf_counter(); response=None; rows=None; error=None
        try:
            payload=json.loads(batch['request_json']); response=evaluate(key,payload)
            rows=validate_result(payload,response,allow_choice_mismatch=True)
        except Exception as e:
            error=str(e) if isinstance(e,(ValueError,RuntimeError)) else 'Scoring request failed; no automatic retry'
        c.execute('UPDATE onet_jev_batches SET state=?,finished_at=?,response_json=?,rows_json=?,error=?,elapsed_seconds=? WHERE job_id=? AND batch_id=?',
            ('failed' if error else 'complete',now(),encode(response) if response else None,encode(rows) if rows is not None else None,error,time.perf_counter()-start,job_id,batch['batch_id']))
        c.commit();return status(c,job_id)
    finally: c.close()



def open_job(c,job_id,actor):
    summary=status(c,job_id)
    if summary['state']!='ready': raise ReviewError('Finish scoring before reviewing suggestions',409)
    job=c.execute('SELECT * FROM onet_jev_jobs WHERE job_id=?',(job_id,)).fetchone()
    words={a['activity_id']:a for a in catalogue(c,job['version'])}
    scored=[]
    for batch in c.execute('SELECT rows_json FROM onet_jev_batches WHERE job_id=?',(job_id,)).fetchall():
        for row in json.loads(batch['rows_json']):
            if row['activity_id'] not in words:continue
            warnings=row.get('validation_warnings',[])
            scored.append({**words[row['activity_id']],**row,'evidence':[],
                           'needs_human_review':bool(warnings),'review_reason':' '.join(warnings)})
    scored.sort(key=lambda r:(-(r['score'] or 0),r['activity_id']))
    candidates=[{**r,'rank':i+1} for i,r in enumerate(r for r in scored if (r['score'] or 0)>=4)]
    result=open_review(c,job['source_id'],job['version'],actor,scored_candidates=candidates,model_version='jev-job:'+job_id)
    evidence=json.loads(job['evidence_json'])
    result.update(assessments=scored,exclusions=evidence['excluded'],source_warnings=[],scoring=summary)
    result['source']['accountabilities']=[{'id':a['source_id'],'text':a['text']} for a in evidence['included']]
    return result


def assert_fresh(c,live,source_id):
    source=c.execute('SELECT * FROM onet_sources WHERE source_id=?',(source_id,)).fetchone()
    if not source: raise ReviewError('Source not found',404)
    expected=json.loads(source['source_json']).get('live_source_hash')
    if expected:
        _,raw=role_source(live,source['pd_id'])
        if digest(raw)!=expected: raise ReviewError('The PD purpose or accountabilities changed. Generate fresh suggestions before saving this review.',409)
