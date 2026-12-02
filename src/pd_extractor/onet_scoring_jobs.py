"""Persisted provider-neutral requests. No provider calls or automatic assignments."""
import json
import uuid
from pathlib import Path

from .onet_catalogue import catalogue
from .onet_review import ReviewError, digest, encode, load_source, now, open_review
from .onet_scoring_pilot import build_requests, prepare_evidence, validate_response


def identifier(value):
    try:return str(uuid.UUID(value))
    except (ValueError,TypeError,AttributeError):raise ReviewError('Expected a UUID') from None


def create_job(c, source_id, version, actor, payload):
    job_id=identifier(payload.get('request_id'))
    synthetic=payload.get('synthetic',False)
    if type(synthetic) is not bool:raise ReviewError('synthetic must be boolean')
    previous=c.execute('SELECT * FROM onet_scoring_jobs WHERE job_id=?',(job_id,)).fetchone()
    signature=digest([source_id,version,actor,payload])
    if previous:
        if previous['request_sha256']!=signature:raise ReviewError('Job request ID already used',409)
        return job_status(c,job_id)
    source=load_source(c,source_id)
    if source.get('source_warnings'):
        raise ReviewError('Resolve the flagged source issues and import a new snapshot before scoring',409)
    if synthetic and not source.get('synthetic',False):
        raise ReviewError('Synthetic scoring requires an explicitly synthetic source snapshot')
    words=catalogue(c,version)
    if not words or any(not w['iwa_id'] or not w['gwa_id'] for w in words):
        raise ReviewError('Import a complete GWA/IWA catalogue before preparing scoring',409)
    root=Path(__file__).resolve().parents[2]
    rules=json.loads((root/'docs/onet-boilerplate-exclusions-v1.json').read_text(encoding='utf-8'))
    spec=(root/'docs/onet-dwa-scoring-prompt-draft.md').read_text(encoding='utf-8')
    prompt='### Task\n'+spec.split('### Task\n',1)[1].split('\n---\n',1)[0]
    try:evidence=prepare_evidence(source.get('purpose',''),[{'source_id':a['id'],'text':a['text']} for a in source['accountabilities']],rules)
    except ValueError as e:raise ReviewError(str(e)) from None
    if any(a['source_id']=='PURPOSE' for a in evidence['included'][1:]):
        raise ReviewError('Source accountability ID conflicts with PURPOSE')
    evidence['exclusion_version']=rules['version']
    evidence['excluded']=source.get('exclusions',[])+evidence['excluded']
    evidence['source_warnings']=['Replacement characters in extracted text'] if '\ufffd' in encode(source) else []
    activities=[{**w,'dwa_name':w['wording']} for w in words]
    requests=build_requests(activities,evidence,prompt,digest(source))
    c.execute('INSERT INTO onet_scoring_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?)',
              (job_id,source_id,version,signature,digest(prompt),digest(words),encode(evidence),'prepared',int(synthetic),actor,now()))
    for request in requests:
        c.execute('INSERT INTO onet_scoring_batches VALUES(?,?,?)',(job_id,request['batch'],encode(request)))
    return job_status(c,job_id)


def job_status(c,job_id):
    row=c.execute('SELECT * FROM onet_scoring_jobs WHERE job_id=?',(job_id,)).fetchone()
    if not row:raise ReviewError('Scoring job not found',404)
    result=dict(row)
    result['evidence']=json.loads(result.pop('evidence_json'))
    result['batches']=[]
    for b in c.execute('SELECT * FROM onet_scoring_batches WHERE job_id=? ORDER BY batch_id',(job_id,)).fetchall():
        attempts=[dict(a) for a in c.execute('SELECT attempt_id,attempt_number,errors_json,provider,model FROM onet_scoring_attempts WHERE job_id=? AND batch_id=? ORDER BY attempt_number',(job_id,b['batch_id'])).fetchall()]
        valid=any(a['errors_json']=='[]' for a in attempts)
        result['batches'].append({'batch_id':b['batch_id'],'state':'valid' if valid else ('invalid' if attempts else 'pending'),'attempts':attempts,'request':json.loads(b['request_json'])})
    return result


def submit_result(c,job_id,batch_id,actor,payload):
    attempt_id=identifier(payload.get('request_id'))
    signature=digest([job_id,batch_id,actor,payload])
    previous=c.execute('SELECT * FROM onet_scoring_attempts WHERE attempt_id=?',(attempt_id,)).fetchone()
    if previous:
        if previous['payload_sha256']!=signature:raise ReviewError('Attempt ID already used',409)
        return {'saved':True,'replayed':True,'errors':json.loads(previous['errors_json'])}
    lock=' FOR UPDATE' if getattr(c,'backend','')=='postgresql' else ''
    job=c.execute('SELECT * FROM onet_scoring_jobs WHERE job_id=?'+lock,(job_id,)).fetchone()
    if not job:raise ReviewError('Job not found',404)
    batch=c.execute('SELECT * FROM onet_scoring_batches WHERE job_id=? AND batch_id=?',(job_id,batch_id)).fetchone()
    if not batch:raise ReviewError('Batch not found',404)
    attempts=c.execute('SELECT * FROM onet_scoring_attempts WHERE job_id=? AND batch_id=?',(job_id,batch_id)).fetchall()
    if len(attempts)>=3 or any(a['errors_json']=='[]' for a in attempts):
        raise ReviewError('Batch closed; valid results are immutable and failed attempts are limited to three',409)
    for key in ('provider','model'):
        if not isinstance(payload.get(key),str) or not 1<=len(payload[key].strip())<=200:raise ReviewError('Provider and model identifiers required')
    response=payload.get('response')
    errors=validate_response(json.loads(batch['request_json']),response)
    c.execute('INSERT INTO onet_scoring_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?)',
              (attempt_id,job_id,batch_id,len(attempts)+1,signature,encode(response),encode(errors),payload['provider'],payload['model'],actor,now()))
    status=job_status(c,job_id)
    state='ready' if all(b['state']=='valid' for b in status['batches']) else 'partial'
    c.execute('UPDATE onet_scoring_jobs SET state=? WHERE job_id=?',(state,job_id))
    return {'saved':True,'replayed':False,'errors':errors,'state':state}


def open_scored_review(c,job_id,actor):
    job=job_status(c,job_id)
    if job['synthetic']:raise ReviewError('Synthetic jobs are test-only and cannot open a real review',409)
    if job['state']!='ready':raise ReviewError('All batches must pass validation before review',409)
    words={a['activity_id']:a for a in catalogue(c,job['version'])}
    scored=[]
    for attempt in c.execute("SELECT response_json FROM onet_scoring_attempts WHERE job_id=? AND errors_json='[]'",(job_id,)).fetchall():
        for row in json.loads(attempt['response_json'])['results']:
            if row['activity_id'] not in words:continue
            scored.append({**words[row['activity_id']],**row,'evidence':[{'accountability_id':e['source_id'],'quote':e['quote']} for e in row['evidence']]})
    scored.sort(key=lambda r:(-(r['score'] or 0),r['activity_id']))
    # Pilot threshold is explicit, provisional and does not hide lower scores from search.
    candidates=[{**r,'rank':i+1} for i,r in enumerate(scored) if r['score'] is None or r['score']>=3]
    model_version='scoring-job:'+job_id
    result=open_review(c,job['source_id'],job['version'],actor,scored_candidates=candidates,model_version=model_version)
    included=job['evidence']['included']
    result['source']['accountabilities']=[{'id':a['source_id'],'text':a['text']} for a in included]
    result.update(assessments=scored,exclusions=job['evidence']['excluded'],source_warnings=job['evidence']['source_warnings'])
    return result
