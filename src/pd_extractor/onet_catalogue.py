"""Isolated catalogue extensions; callers supply authenticated transactions."""
import json
import re
import uuid

from .onet_review import ReviewError, digest, encode, now, retired_ids, retirement_lock


def catalogue(c, version):
    retired=retired_ids(c)
    return [dict(r) for r in c.execute('''SELECT v.activity_id,v.wording,v.group_label,
        d.gwa_id,d.gwa_name,d.iwa_id,d.iwa_name,d.original_dwa_id,d.original_wording,
        d.variant_suffix,d.kind,d.definition
        FROM onet_vocabulary v LEFT JOIN onet_activity_details d
        ON d.version=v.version AND d.activity_id=v.activity_id
        WHERE v.version=? ORDER BY v.activity_id''',(version,)).fetchall() if r['activity_id'] not in retired]


def retirement_matches(c):
    """Count distinct saved source snapshots, including drafts and historical accepts."""
    matches={}
    rows=c.execute('SELECT source_id,decisions_json FROM onet_reviews').fetchall()
    values=[(r['source_id'],json.loads(r['decisions_json'])) for r in rows]
    values.extend((r['source_id'],json.loads(r['payload_json']).get('decisions',[])) for r in c.execute('SELECT source_id,payload_json FROM onet_events').fetchall())
    for source,decisions in values:
        for d in decisions:
            if d.get('decision')=='accept':matches.setdefault(d['activity_id'],set()).add(source)
    return {aid:len(sources) for aid,sources in matches.items()}


def matching_notes(c):
    """Shared guidance by stable activity ID, separate from model input."""
    notes={}
    for r in c.execute('SELECT activity_id,payload_json,actor,created_at FROM onet_catalogue_events').fetchall():
        p=json.loads(r['payload_json'])
        if p.get('action')!='matching_note':continue
        if p['revision']>notes.get(r['activity_id'],{}).get('revision',0):
            notes[r['activity_id']]={'text':p['text'],'revision':p['revision'],'updated_by':r['actor'],'updated_at':r['created_at']}
    return notes


def save_matching_note(c,version,actor,payload):
    try:request_id=str(uuid.UUID(payload.get('request_id','')))
    except (ValueError,TypeError,AttributeError):raise ReviewError('Invalid request ID') from None
    aid=payload.get('activity_id');text=payload.get('text');revision=payload.get('revision')
    if not isinstance(aid,str) or not isinstance(text,str) or len(text)>4000 or type(revision) is not int or revision<0:
        raise ReviewError('Supply an activity, note of at most 4000 characters and saved revision')
    if getattr(c,'backend','')=='postgresql':
        c.execute('SELECT pg_advisory_xact_lock(hashtext(?))',('onet-matching-note:'+aid,))
    prior=c.execute('SELECT * FROM onet_catalogue_events WHERE request_id=?',(request_id,)).fetchone()
    if prior:
        if (prior['version'],prior['actor'],prior['payload_sha256'])!=(version,actor,digest(payload)):
            raise ReviewError('Request ID already used for different work',409)
        p=json.loads(prior['payload_json'])
        if p.get('action')!='matching_note':raise ReviewError('Request ID already used',409)
        return {'saved':True,'replayed':True,'activity_id':aid,'note':{'text':p['text'],'revision':p['revision'],'updated_by':actor,'updated_at':prior['created_at']}}
    if not c.execute('SELECT activity_id FROM onet_vocabulary WHERE version=? AND activity_id=?',(version,aid)).fetchone():
        raise ReviewError('Activity not found',404)
    current=matching_notes(c).get(aid,{'revision':0})
    if revision!=current['revision']:
        raise ReviewError('This matching note changed in another session. Reload the saved note before editing again.',409)
    timestamp=now();note={'text':text,'revision':revision+1,'updated_by':actor,'updated_at':timestamp}
    record={'action':'matching_note','text':text,'revision':revision+1}
    c.execute('INSERT INTO onet_catalogue_events VALUES(?,?,?,?,?,?,?)',(request_id,version,aid,actor,digest(payload),encode(record),timestamp))
    return {'saved':True,'replayed':False,'activity_id':aid,'note':note}


def alternative_labels(c):
    """Shared display labels by stable activity ID, separate from model input."""
    notes={}
    for r in c.execute('SELECT activity_id,payload_json,actor,created_at FROM onet_catalogue_events').fetchall():
        p=json.loads(r['payload_json'])
        if p.get('action')!='alternative_label':continue
        if p['revision']>notes.get(r['activity_id'],{}).get('revision',0):
            notes[r['activity_id']]={'text':p['text'],'revision':p['revision'],'updated_by':r['actor'],'updated_at':r['created_at']}
    return notes


def save_alternative_label(c,version,actor,payload):
    try:request_id=str(uuid.UUID(payload.get('request_id','')))
    except (ValueError,TypeError,AttributeError):raise ReviewError('Invalid request ID') from None
    aid=payload.get('activity_id');text=payload.get('text');revision=payload.get('revision')
    if not isinstance(aid,str) or not isinstance(text,str) or len(text)>500 or type(revision) is not int or revision<0:
        raise ReviewError('Supply an activity, note of at most 500 characters and saved revision')
    if getattr(c,'backend','')=='postgresql':
        c.execute('SELECT pg_advisory_xact_lock(hashtext(?))',('onet-alternative-label:'+aid,))
    prior=c.execute('SELECT * FROM onet_catalogue_events WHERE request_id=?',(request_id,)).fetchone()
    if prior:
        if (prior['version'],prior['actor'],prior['payload_sha256'])!=(version,actor,digest(payload)):
            raise ReviewError('Request ID already used for different work',409)
        p=json.loads(prior['payload_json'])
        if p.get('action')!='alternative_label':raise ReviewError('Request ID already used',409)
        return {'saved':True,'replayed':True,'activity_id':aid,'label':{'text':p['text'],'revision':p['revision'],'updated_by':actor,'updated_at':prior['created_at']}}
    if not c.execute('SELECT activity_id FROM onet_vocabulary WHERE version=? AND activity_id=?',(version,aid)).fetchone():
        raise ReviewError('Activity not found',404)
    current=alternative_labels(c).get(aid,{'revision':0})
    if revision!=current['revision']:
        raise ReviewError('This alternative label changed in another session. Reload the saved label before editing again.',409)
    timestamp=now();note={'text':text,'revision':revision+1,'updated_by':actor,'updated_at':timestamp}
    record={'action':'alternative_label','text':text,'revision':revision+1}
    c.execute('INSERT INTO onet_catalogue_events VALUES(?,?,?,?,?,?,?)',(request_id,version,aid,actor,digest(payload),encode(record),timestamp))
    return {'saved':True,'replayed':False,'activity_id':aid,'label':note}


def retire_activity(c,version,actor,payload):
    try:request_id=str(uuid.UUID(payload.get('request_id','')))
    except (ValueError,TypeError,AttributeError):raise ReviewError('Invalid request ID') from None
    aid=payload.get('activity_id')
    if not isinstance(aid,str):raise ReviewError('Choose an activity')
    retirement_lock(c)
    prior=c.execute('SELECT * FROM onet_catalogue_events WHERE request_id=?',(request_id,)).fetchone()
    record={**payload,'action':'retire'}
    if prior:
        if (prior['version'],prior['actor'],prior['payload_sha256'])!=(version,actor,digest(record)):
            raise ReviewError('Request ID already used for different work',409)
        return {'activity_id':aid,'retired':True,'replayed':True}
    if not c.execute('SELECT activity_id FROM onet_vocabulary WHERE version=? AND activity_id=?',(version,aid)).fetchone():
        raise ReviewError('Activity not found',404)
    if retirement_matches(c).get(aid,0):
        raise ReviewError('Cannot retire this activity: it has saved selections in current or past reviews, including drafts.',409)
    if aid in retired_ids(c):return {'activity_id':aid,'retired':True,'replayed':True}
    c.execute('INSERT INTO onet_catalogue_events VALUES(?,?,?,?,?,?,?)',(request_id,version,aid,actor,digest(record),encode(record),now()))
    return {'activity_id':aid,'retired':True,'replayed':False}


def create_activity(c, version, actor, payload):
    if not isinstance(payload,dict):
        raise ReviewError('Expected an object')
    try:
        request_id=str(uuid.UUID(payload.get('request_id','')))
    except (ValueError,TypeError,AttributeError):
        raise ReviewError('Invalid request ID') from None
    prior=c.execute('SELECT * FROM onet_catalogue_events WHERE request_id=?',(request_id,)).fetchone()
    if prior:
        if (prior['version'],prior['actor'],prior['payload_sha256'])!=(version,actor,digest(payload)):
            raise ReviewError('Request ID already used for different work',409)
        return {'activity_id':prior['activity_id'],'saved':True,'replayed':True}
    kind=payload.get('kind')
    wording=payload.get('wording')
    definition=payload.get('definition','')
    if kind not in ('variant','custom') or not isinstance(wording,str) or not 3<=len(wording.strip())<=1000:
        raise ReviewError('Choose custom or variant and supply activity wording')
    if not isinstance(definition,str) or not 1<=len(definition.strip())<=4000:
        raise ReviewError('Supply a scope definition')
    words=catalogue(c,version)
    if not words:
        raise ReviewError('Import the curated release first',409)
    if any(w['wording'].strip().casefold()==wording.strip().casefold() for w in words):
        raise ReviewError('This wording already exists; select the existing activity',409)
    original_id=original_wording=None
    suffix=''
    if kind=='variant':
        parent=next((w for w in words if w['activity_id']==payload.get('parent_activity_id') and w['kind']=='onet'),None)
        suffix=payload.get('variant_suffix','')
        if not parent or not isinstance(suffix,str) or not re.fullmatch(r'[A-Z0-9][A-Z0-9-]{0,31}',suffix):
            raise ReviewError('Choose an original DWA and a suffix using uppercase letters, numbers or hyphens')
        original_id,original_wording=parent['original_dwa_id'],parent['original_wording']
        if any(w['original_dwa_id']==original_id and w['variant_suffix']==suffix for w in words):
            raise ReviewError('This DWA suffix already exists',409)
    else:
        parent=next((w for w in words if w['iwa_id']==payload.get('iwa_id') and w['gwa_id']==payload.get('gwa_id')),None)
        if not parent:
            raise ReviewError('Choose an existing GWA/IWA pair')
    # Identity is independent of mutable display wording; no invented O*NET code.
    activity_id=('TAFE-ACT-' if kind=='custom' else 'TAFE-VAR-')+str(uuid.uuid4())
    timestamp=now()
    c.execute('INSERT INTO onet_vocabulary(version,activity_id,wording,group_label) VALUES(?,?,?,?)',
              (version,activity_id,wording.strip(),parent['gwa_name']))
    c.execute('''INSERT INTO onet_activity_details(version,activity_id,gwa_id,gwa_name,iwa_id,iwa_name,
        original_dwa_id,original_wording,variant_suffix,kind,definition,created_by,created_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',(version,activity_id,parent['gwa_id'],parent['gwa_name'],parent['iwa_id'],parent['iwa_name'],original_id,original_wording,suffix,kind,definition.strip(),actor,timestamp))
    c.execute('INSERT INTO onet_catalogue_events VALUES(?,?,?,?,?,?,?)',(request_id,version,activity_id,actor,digest(payload),encode(payload),timestamp))
    return {'activity_id':activity_id,'saved':True,'replayed':False}


def usage(c,version):
    sources=c.execute('SELECT * FROM onet_sources ORDER BY created_at DESC,source_id DESC').fetchall()
    current={}
    for s in sources:
        current.setdefault(s['role_id'],s)
    reviews={r['source_id']:r for r in c.execute("SELECT * FROM onet_reviews WHERE version=? AND state='complete'",(version,)).fetchall()}
    details={r['activity_id']:r for r in catalogue(c,version)}
    members={}; parents={}; denominator=0
    for role_id,s in current.items():
        review=reviews.get(s['source_id'])
        if not review: continue
        denominator+=1
        example={'role_id':role_id,'title':json.loads(s['source_json'])['title'],'source_id':s['source_id']}
        for d in json.loads(review['decisions_json']):
            if d['decision']!='accept':continue
            aid=d['activity_id']
            members.setdefault(aid,{})[role_id]=example
            parent=details.get(aid,{}).get('original_dwa_id')
            if parent:parents.setdefault(parent,{})[role_id]=example
    def rows(groups):
        return {key:{'role_count':len(value),'percentage':round(100*len(value)/denominator,2) if denominator else None,'examples':list(value.values())[:5]} for key,value in groups.items()}
    return {'denominator':denominator,'denominator_definition':'Distinct roles with completed reviews on their latest source snapshot in this release','activities':rows(members),'parent_dwas':rows(parents)}
