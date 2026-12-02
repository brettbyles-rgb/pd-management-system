"""Atomic, previewed assignment changes using the existing review audit trail."""
import json
import uuid
from . import work_item_review as w, work_items as rules
from .onet_review import ReviewError, digest


def uuid_value(value):
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise ReviewError('Invalid operation ID') from None


def latest(c):
    seen = set()
    result = []
    for row in c.execute('SELECT * FROM work_item_reviews WHERE revision>0 ORDER BY updated_at DESC,review_id').fetchall():
        if row['pd_id'] not in seen:
            seen.add(row['pd_id'])
            result.append(dict(row))
    return result


def listing(c):
    roles, catalogues = [], {}
    for r in latest(c):
        source = json.loads(r['source_json'])
        roles.append({k:r[k] for k in ('review_id','revision','state','version','pd_id','updated_at')} |
                     {'title':source.get('title',''), 'pd_number':source.get('pd_number',''),
                      'selected':json.loads(r['selections_json'])})
        if r['version'] not in catalogues:
            catalogues[r['version']] = w.catalogue(c,r['version'])
    return {'roles':sorted(roles,key=lambda r:(r['pd_number'],r['title'])), 'catalogues':catalogues}


def events(c, batch):
    batch = uuid_value(batch)
    return [dict(r) for r in c.execute('SELECT * FROM work_item_events WHERE payload_json LIKE ? ORDER BY review_id',('%'+batch+'%',)).fetchall()
            if json.loads(r['payload_json']).get('_bulk',{}).get('batch_id') == batch]


def history(c):
    batches = {}
    for r in c.execute('SELECT actor,created_at,payload_json FROM work_item_events ORDER BY created_at DESC').fetchall():
        b = json.loads(r['payload_json']).get('_bulk')
        if b:
            entry = batches.setdefault(b['batch_id'], {'batch_id':b['batch_id'],'at':r['created_at'],
                'actor':r['actor'],'undo_of':b.get('undo_of'), 'roles':0})
            entry['roles'] += 1
    return list(batches.values())[:20]


def snapshot(c,r):
    return w.review_metadata(c,r['review_id']) | {
        'selected':json.loads(r['selections_json']), 'checked':json.loads(r['checked_json']),
        'links':json.loads(r['links_json']), 'state':r['state']}


def prepare(c,p,source):
    """Read and validate only. No writes, scoring requests or queued calls."""
    undo = p.get('undo_batch')
    changes = p.get('changes')
    originals = {}
    if undo:
        if changes:
            raise ReviewError('Undo cannot be combined with new edits')
        prior = events(c,undo)
        if not prior:
            raise ReviewError('Bulk operation not found',404)
        changes = []
        for event in prior:
            before = json.loads(event['payload_json'])['_bulk']['before']
            originals[event['review_id']] = before
            changes.append({'review_id':event['review_id'],'revision':event['revision']})
    if not isinstance(changes,list) or not 1 <= len(changes) <= 200:
        raise ReviewError('Choose between 1 and 200 changed roles')
    if any(not isinstance(x,dict) or not isinstance(x.get('review_id'),str) for x in changes):
        raise ReviewError('Invalid role changes')
    ids = [x['review_id'] for x in changes]
    if len(ids) != len(set(ids)):
        raise ReviewError('A role may appear only once')
    rows = {rid:w.review(c,rid) for rid in ids}
    # Use the same lock order as ordinary saves and catalogue edits.
    for v in sorted({r['version'] for r in rows.values()}): w.lock(c,'catalogue:'+v)
    for rid in sorted(ids): w.lock(c,rid)
    current = {r['review_id'] for r in latest(c)}
    cats = {}
    plans = []
    for change in sorted(changes,key=lambda x:x['review_id']):
        rid = change['review_id']; r = w.review(c,rid)
        if rid not in current or type(change.get('revision')) is not int or r['revision'] != change['revision']:
            raise ReviewError('A role has changed since it was loaded or saved. Reload and preview again. Undo cannot overwrite newer edits.',409)
        if digest(source(r['pd_id'])) != r['source_hash']:
            raise ReviewError('A PD has changed. Open its current activity assignment before bulk editing.',409)
        if r['version'] not in cats: cats[r['version']] = w.catalogue(c,r['version'])
        cat = cats[r['version']]; items = {x['id']:x for x in cat['items']}
        before = snapshot(c,r)
        if undo:
            after = originals[rid]
        else:
            add,remove = change.get('add',[]),change.get('remove',[])
            if any(not isinstance(a,list) or any(not isinstance(i,str) for i in a) or len(a)!=len(set(a)) for a in (add,remove)):
                raise ReviewError('Invalid item changes')
            if set(add)&set(remove) or not (set(add)|set(remove))<=items.keys():
                raise ReviewError('Unknown or contradictory item changes')
            selected = [i for i in before['selected'] if i not in remove]
            selected += [i for i in add if i not in selected]
            after = {**before,'selected':selected,
                'links':{i:v for i,v in before['links'].items() if i in selected},
                'checked':list(dict.fromkeys(before['checked']+remove)),
                'decisions':{i:v for i,v in before['decisions'].items() if i not in selected},
                'hidden':[i for i in before['hidden'] if i not in selected],
                'origins':before['origins'] | {i:'search' for i in add if i not in before['selected']},
                'accepted_overlaps':[o for o in before['accepted_overlaps'] if o['task_id'] in selected and o['activity_id'] in selected]}
        added = sorted(set(after['selected'])-set(before['selected']))
        removed = sorted(set(before['selected'])-set(after['selected']))
        if not added and not removed and not undo: continue
        check = rules.reconcile(cat,w.scores(c,rid),after['selected'],after['checked'],after['accepted_overlaps'])
        frozen = json.loads(r['source_json'])
        plans.append({'review_id':rid,'revision':r['revision'],'version':r['version'],
            'catalogue_hash':digest(cat),'source_hash':r['source_hash'],'before':before,
            'after':{**after,'state':'draft'},'title':frozen.get('title',''), 'pd_number':frozen.get('pd_number',''),
            'added':[items[i] for i in added],'removed':[items[i] for i in removed],
            'conflicts':[items[i] for i in check['conflicts']], 'reconciliation':check})
    if not plans: raise ReviewError('No assignment changes to save')
    return plans


def preview(c,p,source):
    plans = prepare(c,p,source)
    return {'preview_hash':digest(plans),'can_save':not any(x['conflicts'] for x in plans),
        'roles':[{k:v for k,v in x.items() if k not in ('before','after','catalogue_hash','source_hash')} |
                 {'previous_state':x['before']['state'],'next_state':'draft',
                  'removed_link_count':sum(len(x['before']['links'].get(i['id'],[])) for i in x['removed'])} for x in plans]}


def apply(c,p,actor,source):
    batch = uuid_value(p.get('request_id'))
    request_hash = digest(p)
    w.lock(c,'bulk:'+batch)
    prior = events(c,batch)
    if prior:
        if any(e['actor']!=actor or json.loads(e['payload_json'])['_bulk']['request_hash']!=request_hash for e in prior):
            raise ReviewError('Operation ID already used',409)
        return {'saved':True,'batch_id':batch,'roles':len(prior),'replayed':True}
    plans = prepare(c,p,source)
    if p.get('preview_hash') != digest(plans):
        raise ReviewError('The preview is out of date. Preview again before saving.',409)
    if any(x['conflicts'] for x in plans):
        raise ReviewError('Resolve task/activity conflicts before saving. Existing accepted exceptions are preserved.',409)
    for plan in plans:
        payload = {**plan['after'],'request_id':str(uuid.uuid5(uuid.UUID(batch),plan['review_id'])),
            'revision':plan['revision'],'active_seconds':0,
            '_bulk':{'batch_id':batch,'request_hash':request_hash,'before':plan['before'],'undo_of':p.get('undo_batch')}}
        w.save(c,plan['review_id'],actor,payload)
    return {'saved':True,'batch_id':batch,'roles':len(plans),'replayed':False}
