"""Explicit, read-only pilot mapping and audited import into a new review."""
import json
import re
import uuid
from . import work_item_review as w
from .onet_review import ReviewError, digest, encode, now
from .onet_catalogue import alternative_labels


def normal(text):
    return re.sub(r'\s+', ' ', (text or '').strip().casefold()).rstrip('.')


def map_items(old_items, catalogue):
    rows=[]
    for old in old_items:
        # Full identity only. Never collapse a customised variant to its parent DWA.
        candidates=[x for x in catalogue['items'] if x['type']=='activity' and
                    x['onet_id']==old['activity_id'] and not x.get('retired')]
        exact=[x for x in candidates if normal(x['original_wording'])==normal(old['wording'])]
        match=exact[0] if len(exact)==1 else None
        row={'pilot_id':old['activity_id'],'pilot_label':old.get('alternative_label') or old['wording'],
             'pilot_wording':old['wording'],'work_item_id':match['id'] if match else None,
             'current_label':match['label'] if match else None,
             'status':'retained' if match else 'needs_review',
             'reason':'' if match else 'No unique active equivalent with the same full code and wording.',
             'candidates':[{'id':x['id'],'label':x['label']} for x in candidates]}
        if match and normal(row['pilot_label'])!=normal(match['label']):
            row['status']='label_changed'
            row['reason']='Same activity identity and wording; alternate label changed. Check its meaning.'
        rows.append(row)
    return rows


def preview(c,pd_id,version,source):
    old=c.execute('''SELECT r.*,s.source_json FROM onet_reviews r
        JOIN onet_sources s ON s.source_id=r.source_id
        WHERE s.pd_id=? AND r.revision>0 ORDER BY r.updated_at DESC,r.source_id,r.version''',(pd_id,)).fetchone()
    if not old:raise ReviewError('No saved pilot review exists for this PD.',404)
    old=dict(old);cat=w.catalogue(c,version)
    labels=alternative_labels(c)
    vocabulary={r['activity_id']:dict(r) for r in c.execute(
        'SELECT activity_id,wording FROM onet_vocabulary WHERE version=?',(old['version'],)).fetchall()}
    selected=[d['activity_id'] for d in json.loads(old['decisions_json']) if d.get('decision')=='accept']
    items=[{**vocabulary.get(i,{'activity_id':i,'wording':''}),
            'alternative_label':labels.get(i,{}).get('text','')} for i in selected]
    rows=map_items(items,cat)
    rid=str(uuid.uuid5(uuid.NAMESPACE_URL,digest([pd_id,version,digest(source)])))
    target=c.execute('SELECT revision,state FROM work_item_reviews WHERE review_id=?',(rid,)).fetchone()
    info={'pd_number':source.get('pd_number',''),'title':source.get('title',''),
          'source_id':old['source_id'],'version':old['version'],'revision':old['revision'],
          'state':old['state'],'saved_at':old['updated_at'],'review_notes':old['notes'],
          'rows':rows,'selected_count':len(selected),'carry_count':sum(r['work_item_id'] is not None for r in rows),
          'target_saved':bool(target and target['revision']),
          'catalogue_revision':cat['revision'],'source_hash':digest(source)}
    info['preview_hash']=digest(info)
    return info


def import_review(c,pd_id,version,source,actor,expected_hash):
    w.lock(c,'catalogue:'+version)
    rid=str(uuid.uuid5(uuid.NAMESPACE_URL,digest([pd_id,version,digest(source)])))
    w.lock(c,rid)
    existing=c.execute('SELECT revision FROM work_item_reviews WHERE review_id=?',(rid,)).fetchone()
    if existing:
        prior=w.review_metadata(c,rid).get('pilot_import')
        if prior and prior['preview_hash']==expected_hash:
            return w.status(c,rid)  # Safe response retry, never reapply selections.
        if existing['revision']:
            raise ReviewError('This PD already has a saved review in the revised app. Pilot import will not overwrite it.',409)
    report=preview(c,pd_id,version,source)
    if report['preview_hash']!=expected_hash:
        raise ReviewError('The pilot review, PD or catalogue changed. Preview the import again.',409)
    state=w.start(c,pd_id,version,source)
    selected=sorted({r['work_item_id'] for r in report['rows'] if r['work_item_id']})
    payload={'request_id':str(uuid.uuid4()),'revision':0,'state':'draft','selected':selected,
             'checked':[],'links':{},'highlights':[],'notes':'','origins':{i:'pilot' for i in selected},
             'pilot_import':report}
    w.save(c,rid,actor,payload)
    return w.status(c,rid)
