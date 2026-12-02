"""Copy a saved review into an independent target draft; never call a model."""
import json
import uuid
from pathlib import Path
from .onet_review import ReviewError, digest, encode, now, open_review, save_review
from .onet_scoring_pilot import normalise


def copy_options(c, version):
    rows=c.execute('SELECT r.source_id,r.revision,r.state,r.updated_at,r.decisions_json,s.pd_id,s.source_json FROM onet_reviews r JOIN onet_sources s ON s.source_id=r.source_id WHERE r.version=? AND r.revision>0 ORDER BY r.updated_at DESC',(version,)).fetchall()
    return [{'source_id':r['source_id'],'revision':r['revision'],'state':r['state'],
             'pd_id':r['pd_id'],'title':json.loads(r['source_json'])['title'],
             'pd_number':json.loads(r['source_json']).get('pd_number',''),
             'selected':sum(d['decision']=='accept' for d in json.loads(r['decisions_json']))} for r in rows]


def copy_review(c, pd, raw, version, donor_id, donor_revision, actor):
    # Serialise simultaneous copy requests for a target; never overwrite its work.
    if getattr(c,'backend','')=='postgresql':
        c.execute('SELECT pg_advisory_xact_lock(hashtext(?))',('onet-copy:'+str(pd['id'])+':'+version,))
    donor=c.execute('SELECT r.*,s.pd_id,s.source_json FROM onet_reviews r JOIN onet_sources s ON s.source_id=r.source_id WHERE r.source_id=? AND r.version=?',(donor_id,version)).fetchone()
    if not donor or donor['revision']<1:raise ReviewError('Choose a saved source review',404)
    if donor['pd_id']==pd['id']:raise ReviewError('Choose a different source PD')
    if type(donor_revision) is not int or donor['revision']!=donor_revision:
        raise ReviewError('The source review changed. Refresh the source list before copying.',409)
    event=c.execute('SELECT e.run_id,r.candidates_json FROM onet_events e JOIN onet_runs r ON r.run_id=e.run_id WHERE e.source_id=? AND e.version=? AND e.revision=?',(donor_id,version,donor_revision)).fetchone()
    if not event:raise ReviewError('The source review audit record is missing',409)
    origin=json.loads(donor['source_json'])
    provenance={'source_id':donor_id,'revision':donor_revision,'run_id':event['run_id'],
                'pd_id':donor['pd_id'],'pd_number':origin.get('pd_number',''),
                'title':origin['title'],'state':donor['state']}
    existing=c.execute('SELECT s.source_id,s.source_json FROM onet_sources s JOIN onet_reviews r ON r.source_id=s.source_id WHERE s.pd_id=? AND r.version=? AND r.revision>0',(pd['id'],version)).fetchall()
    for row in existing:
        snapshot=json.loads(row['source_json'])
        if snapshot.get('live_source_hash')==digest(raw):
            if snapshot.get('copied_from')==provenance:
                return open_review(c,row['source_id'],version,actor)
            raise ReviewError('This PD already has a saved review. Open it to preserve its existing decisions.',409)
    rules=json.loads((Path(__file__).resolve().parents[2]/'docs/onet-boilerplate-exclusions-v1.json').read_text(encoding='utf-8'))
    lookup={normalise(r['text']).casefold():r['rule_id'] for r in rules['rules']}
    included=[];excluded=[]
    for a in raw['accountabilities']:
        rule=lookup.get(normalise(a['text']).casefold())
        if rule:excluded.append({**a,'rule_id':rule,'version':rules['version']})
        else:included.append({'id':a['source_id'],'text':a['text']})
    if not included:raise ReviewError('The target PD needs at least one substantive accountability',409)
    # Source-role scores and evidence must never masquerade as target-role evidence.
    candidates=[{k:a[k] for k in ('activity_id','wording','group_label','rank') if k in a}
                for a in json.loads(event['candidates_json'])]
    source={'title':pd['role_title'],'pd_number':pd['position_description_no'],
            'purpose':raw['purpose'],'accountabilities':included,'live_source_hash':digest(raw),
            'exclusions':excluded,'exclusion_version':rules['version'],
            'copied_from':provenance,'copied_candidates':candidates,
            'source_warnings':['Copied suggestions and decisions require review against this PD. No model scoring was performed for this copy.']}
    sid=str(uuid.uuid5(uuid.NAMESPACE_URL,'onet-copy:'+pd['role_id']+digest(source)))
    c.execute('INSERT INTO onet_sources VALUES(?,?,?,?,?,?) ON CONFLICT(role_id,source_sha256) DO NOTHING',
              (sid,pd['role_id'],pd['id'],digest(source),encode(source),now()))
    result=open_review(c,sid,version,actor)
    decisions=[{'activity_id':d['activity_id'],'decision':d['decision'],'origin':'previous','accountability_ids':[]}
               for d in json.loads(donor['decisions_json'])]
    saved=save_review(c,sid,version,actor,{'request_id':str(uuid.uuid4()),'run_id':result['run_id'],
        'revision':0,'state':'draft','decisions':decisions,'notes':'','active_seconds':0})
    result['review'].update(decisions=decisions,revision=saved['revision'],state='draft')
    return result
