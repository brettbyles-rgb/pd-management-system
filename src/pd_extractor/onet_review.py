"""Versioned human review storage. Callers own the transaction and authentication.

No writes to legacy activities. Scores are lexical retrieval scores, not confidence.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
import statistics
from datetime import datetime, timezone


MODEL_VERSION = 'lexical-tfidf-v1'


class ReviewError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(encode(value).encode('utf-8')).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def tokens(text):
    stop = {'a','an','and','or','the','to','of','in','for','with','by','on','is','as'}
    return set(re.findall(r'[a-z0-9]+', text.lower())) - stop


def shortlist(source, vocabulary, limit=20):
    """Transparent initial baseline; rank per accountability, retain evidence.

    Purpose contributes context at a lower weight. No embedding model is claimed.
    """
    docs = [tokens(v['wording']) for v in vocabulary]
    counts = {}
    for doc in docs:
        for word in doc:
            counts[word] = counts.get(word, 0) + 1
    weights = {word: math.log((len(docs)+1)/(n+1))+1 for word,n in counts.items()}
    def cosine(left, right):
        numerator = sum(weights.get(w, 1)**2 for w in left & right)
        denominator = math.sqrt(sum(weights.get(w, 1)**2 for w in left) * sum(weights.get(w, 1)**2 for w in right))
        return numerator / denominator if denominator else 0
    purpose = tokens(source.get('purpose', ''))
    result = []
    for item, doc in zip(vocabulary, docs):
        evidence = sorted([
            {'accountability_id': a['id'], 'score': round(cosine(tokens(a['text']),doc),6)}
            for a in source['accountabilities']
        ], key=lambda a: (-a['score'], a['accountability_id']))
        score = max([e['score'] for e in evidence] or [0]) + .15*cosine(purpose,doc)
        if score > 0:
            result.append({**item, 'score': round(score,6), 'evidence': [e for e in evidence if e['score'] > 0][:3]})
    result.sort(key=lambda v: (-v['score'],v['activity_id']))
    return [{**v,'rank': i+1} for i,v in enumerate(result[:limit])]


def load_source(c, source_id):
    row = c.execute('SELECT * FROM onet_sources WHERE source_id=?',(source_id,)).fetchone()
    if not row:
        raise ReviewError('Source snapshot not found',404)
    return json.loads(row['source_json'])


def vocabulary(c, version):
    retired=retired_ids(c)
    return [dict(r) for r in c.execute('SELECT activity_id,wording,group_label FROM onet_vocabulary WHERE version=? ORDER BY activity_id',(version,)).fetchall() if r['activity_id'] not in retired]


def retirement_lock(c):
    if getattr(c,'backend','')=='postgresql':
        c.execute('SELECT pg_advisory_xact_lock(hashtext(?))',('onet-activity-retirement',))


def retired_ids(c):
    # Older disposable SQLite fixtures may contain only the original review schema.
    if getattr(c,'backend','')!='postgresql' and not c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='onet_catalogue_events'").fetchone():return set()
    return {r['activity_id'] for r in c.execute('SELECT activity_id,payload_json FROM onet_catalogue_events').fetchall()
            if json.loads(r['payload_json']).get('action')=='retire'}


def saved_highlights(c, source_id, version):
    # Formatting is review metadata in the immutable audit, never source text.
    # Older clients omit the field: retain the last explicit set (including []).
    rows = c.execute('SELECT payload_json FROM onet_events WHERE source_id=? AND version=? ORDER BY revision DESC', (source_id, version)).fetchall()
    for row in rows:
        payload = json.loads(row['payload_json'])
        if 'highlights' in payload:
            return payload['highlights']
    return []


def validate_highlights(value, source):
    texts = {a['id']: a['text'] for a in source['accountabilities']}
    if not isinstance(value, list) or len(value) > 1000:
        raise ReviewError('Invalid accountability highlights')
    ends = {}
    for item in value:
        if not isinstance(item, dict) or set(item) != {'id', 'start', 'end'}:
            raise ReviewError('Invalid accountability highlight')
        aid, start, end = item['id'], item['start'], item['end']
        if (not isinstance(aid, str) or aid not in texts or type(start) is not int or type(end) is not int
                or not 0 <= start < end <= len(texts[aid]) or start < ends.get(aid, 0)):
            raise ReviewError('Invalid accountability highlight range')
        ends[aid] = end


def open_review(c, source_id, version, reviewer, *, scored_candidates=None, model_version=MODEL_VERSION):
    source = load_source(c,source_id)
    if source.get('copied_from'):
        scored_candidates=source['copied_candidates']
        model_version='copied-review:'+source['copied_from']['source_id']
    words = vocabulary(c,version)
    if not words:
        raise ReviewError('No vocabulary loaded for this release',409)
    c.execute('INSERT INTO onet_reviews(source_id,version) VALUES(?,?) ON CONFLICT(source_id,version) DO NOTHING',(source_id,version))
    review = dict(c.execute('SELECT * FROM onet_reviews WHERE source_id=? AND version=?',(source_id,version)).fetchone())
    review['decisions'] = json.loads(review.pop('decisions_json'))
    review['highlights'] = saved_highlights(c, source_id, version)
    candidates = shortlist(source,words) if scored_candidates is None else scored_candidates
    active_ids={w['activity_id'] for w in words}
    candidates=[v for v in candidates if v['activity_id'] in active_ids]
    run_id = str(uuid.uuid4())
    c.execute('INSERT INTO onet_runs(run_id,source_id,version,model_version,candidates_json,reviewer,created_at) VALUES(?,?,?,?,?,?,?)',
              (run_id,source_id,version,model_version,encode(candidates),reviewer,now()))
    return {'source':source,'review':review,'candidates':candidates,'run_id':run_id,'model_version':model_version,
            'exclusions':source.get('exclusions',[]),'source_warnings':source.get('source_warnings',[])}


def save_review(c, source_id, version, reviewer, payload):
    """Atomic revision check + immutable audit. Retry same ID with identical body.

    PostgreSQL row lock serialises concurrent saves; optimistic revision stops loss.
    SQLite support is exclusively for disposable unit-test fixtures.
    """
    if not isinstance(payload,dict):
        raise ReviewError('Expected an object')
    for field in ('request_id','run_id'):
        try: uuid.UUID(payload.get(field,''))
        except (ValueError,TypeError,AttributeError): raise ReviewError('Invalid '+field) from None
    revision = payload.get('revision')
    if type(revision) is not int or revision < 0:
        raise ReviewError('Invalid revision')
    payload_hash = digest(payload)
    # Retirement and accepting an activity must not race in separate sessions.
    retirement_lock(c)
    lock = ' FOR UPDATE' if getattr(c,'backend','') == 'postgresql' else ''
    current = c.execute('SELECT * FROM onet_reviews WHERE source_id=? AND version=?'+lock,(source_id,version)).fetchone()
    if not current:
        raise ReviewError('Open the review before saving',409)
    previous = c.execute('SELECT * FROM onet_events WHERE request_id=?',(payload['request_id'],)).fetchone()
    if previous:
        if (previous['source_id'],previous['version'],previous['reviewer'],previous['payload_sha256']) != (source_id,version,reviewer,payload_hash):
            raise ReviewError('Save request ID was already used for different work',409)
        return {'revision':previous['revision'],'saved':True,'replayed':True}
    if current['revision'] != revision:
        raise ReviewError('This review changed in another session. Reopen it before saving.',409)
    run = c.execute('SELECT * FROM onet_runs WHERE run_id=?',(payload['run_id'],)).fetchone()
    if not run or (run['source_id'],run['version'],run['reviewer']) != (source_id,version,reviewer):
        raise ReviewError('Suggestion session does not belong to this review',409)
    state = payload.get('state')
    decisions = payload.get('decisions')
    notes = payload.get('notes','')
    if state not in {'draft','complete'} or not isinstance(decisions,list) or not isinstance(notes,str) or len(notes)>10000:
        raise ReviewError('Invalid review contents')
    valid_ids = {v['activity_id'] for v in c.execute('SELECT activity_id FROM onet_vocabulary WHERE version=?',(version,)).fetchall()}
    retired=retired_ids(c)
    source = load_source(c,source_id)
    evidence_ids = {a['id'] for a in source['accountabilities']}
    jev_review=run['model_version'].startswith(('jev-job:','copied-review:'))
    if jev_review: evidence_ids.add('PURPOSE')
    if run['model_version'].startswith('scoring-job:'):
        job=c.execute('SELECT evidence_json FROM onet_scoring_jobs WHERE job_id=?',(run['model_version'].split(':',1)[1],)).fetchone()
        if not job:raise ReviewError('Scoring evidence snapshot is missing',409)
        evidence_ids={a['source_id'] for a in json.loads(job['evidence_json'])['included']}
    # Scored review screens show the frozen scoring evidence, including PURPOSE.
    # Validate formatting against exactly that display, not the shorter source list.
    display_source = source
    if payload.get('highlights') and run['model_version'].startswith(('jev-job:', 'scoring-job:')):
        table = 'onet_jev_jobs' if jev_review else 'onet_scoring_jobs'
        evidence_row = c.execute('SELECT evidence_json FROM '+table+' WHERE job_id=?',
                                 (run['model_version'].split(':', 1)[1],)).fetchone()
        if not evidence_row:
            raise ReviewError('Scoring evidence snapshot is missing',409)
        included = json.loads(evidence_row['evidence_json'])['included']
        display_source = {**source, 'accountabilities': [{'id': a['source_id'], 'text': a['text']} for a in included]}
    if 'highlights' in payload:
        validate_highlights(payload['highlights'], display_source)
    seen = set()
    for d in decisions:
        if not isinstance(d,dict) or not isinstance(d.get('activity_id'),str) or d['activity_id'] not in valid_ids or d['activity_id'] in seen:
            raise ReviewError('Unknown or repeated activity')
        seen.add(d['activity_id'])
        if d.get('decision')=='accept' and d['activity_id'] in retired:
            raise ReviewError('A selected activity was retired in another session. Deselect it before saving: '+d['activity_id'],409)
        if d.get('decision') not in {'accept','reject','unresolved'} or d.get('origin') not in {'suggestion','search','previous'}:
            raise ReviewError('Invalid activity decision')
        links = d.get('accountability_ids',[])
        if not isinstance(links,list) or any(not isinstance(i,str) or i not in evidence_ids for i in links):
            raise ReviewError('Invalid accountability evidence')
        if state=='complete' and d['decision']=='accept' and not links and not jev_review:
            raise ReviewError('Link each selected activity to at least one accountability')
        if state=='complete' and d['decision']=='unresolved':
            raise ReviewError('Resolve pending activities or save a draft')
    if state=='complete' and not any(d['decision']=='accept' for d in decisions) and not notes.strip():
        raise ReviewError('Explain why no activities apply, or save a draft')
    active = payload.get('active_seconds',0)
    if type(active) is not int or not 0 <= active <= 86400:
        raise ReviewError('Invalid active review time')
    timestamp = now()
    changed = c.execute('UPDATE onet_reviews SET revision=?,state=?,decisions_json=?,notes=?,reviewer=?,updated_at=? WHERE source_id=? AND version=? AND revision=?',
                       (revision+1,state,encode(decisions),notes,reviewer,timestamp,source_id,version,revision))
    if changed.rowcount != 1:
        raise ReviewError('Concurrent save; reopen this review',409)
    c.execute('INSERT INTO onet_events(request_id,source_id,version,revision,run_id,reviewer,payload_sha256,payload_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
              (payload['request_id'],source_id,version,revision+1,payload['run_id'],reviewer,payload_hash,encode(payload),timestamp))
    return {'revision':revision+1,'saved':True,'replayed':False}


def review_metrics(c):
    """Descriptive pilot measures, never independent relevance ground truth.

    Accepted-item recovery misses relevant activities the reviewer never found.
    Active seconds are cumulative within a run; use its maximum, not its sum.
    Concurrent browser sessions are not yet de-overlapped.
    """
    runs = {r['run_id']:dict(r) for r in c.execute('SELECT * FROM onet_runs').fetchall()}
    events = c.execute('SELECT * FROM onet_events ORDER BY source_id,version,revision').fetchall()
    latest = {}; completed = {}; corrections = 0; session_times = {}
    for event in events:
        p = json.loads(event['payload_json']); key = (event['source_id'],event['version'])
        latest[key] = (event,p)
        session_times[event['run_id']] = max(session_times.get(event['run_id'],0),p.get('active_seconds',0))
        accepted = {d['activity_id'] for d in p['decisions'] if d['decision']=='accept'}
        if p['state']=='complete':
            if key in completed and completed[key] != accepted: corrections += 1
            completed[key] = accepted
    groups = {}
    for event,p in latest.values():
        run = runs[event['run_id']]
        key = (event['version'],run['model_version'])
        g = groups.setdefault(key,{'version':key[0],'model_version':key[1],'completed_reviews':0,'draft_reviews':0,'approved_activities':0,'manual_additions_outside_shortlist':0,'top5_selected':0,'top5_shown':0,'top10_selected':0,'top10_shown':0})
        if p['state']!='complete':g['draft_reviews']+=1;continue
        g['completed_reviews']+=1
        accepted = {d['activity_id'] for d in p['decisions'] if d['decision']=='accept'}
        candidates=json.loads(run['candidates_json']); shown={v['activity_id'] for v in candidates}
        g['approved_activities']+=len(accepted)
        g['manual_additions_outside_shortlist']+=sum(d['decision']=='accept' and d['origin']=='search' and d['activity_id'] not in shown for d in p['decisions'])
        for n in (5,10):
            top={v['activity_id'] for v in candidates[:n]}
            g[f'top{n}_selected']+=len(top & accepted);g[f'top{n}_shown']+=len(top)
    times=[]
    for key,(event,p) in latest.items():
        if p['state']=='complete':
            times.append(sum(t for run_id,t in session_times.items() if (runs[run_id]['source_id'],runs[run_id]['version'])==key))
    return {'groups':list(groups.values()),'changed_completed_selection_sets':corrections,
            'median_estimated_active_seconds':statistics.median(times) if times else None,
            'timed_completed_reviews':len(times),
            'limitations':['Selections are reviewer outcomes, not independently adjudicated relevance.',
                           'Time excludes unsaved sessions; overlapping tabs are not yet de-overlapped.',
                           'Corrections compare selected IDs on the same frozen source; reason is recorded in review notes.']}
