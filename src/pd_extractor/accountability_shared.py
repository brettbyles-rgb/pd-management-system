"""Previewed, additive trial imports using the existing catalogue and review workflow.

Callers own the transaction. No provider requests are made here.
"""
import json
import uuid
from . import work_item_review as reviews, work_item_catalogue as catalogue
from .onet_review import ReviewError, digest, encode, now, validate_highlights


def load(c, pd_id, version, source):
    cat = reviews.catalogue(c, version)
    row = c.execute('SELECT * FROM work_item_reviews WHERE pd_id=? AND version=? ORDER BY revision DESC,updated_at DESC', (pd_id,version)).fetchall()
    # Match the current source when available; never hide an older saved role.
    exact = next((r for r in row if r['source_hash']==digest(source)), None)
    saved = next((r for r in sorted(row,key=lambda r:r['updated_at'],reverse=True) if r['revision']>0),None)
    if saved and (not exact or saved['review_id']!=exact['review_id']):
        raise ReviewError('A saved review uses different PD evidence. Reconcile that review before importing this trial.',409)
    r = exact
    rid = r['review_id'] if r else str(uuid.uuid5(uuid.NAMESPACE_URL,digest([pd_id,version,digest(source)])))
    state = {'review_id':rid,'pd_id':pd_id,'version':version,'revision':r['revision'] if r else 0,
             'source':source,'catalogue':cat,'selected':json.loads(r['selections_json']) if r else [],
             'links':json.loads(r['links_json']) if r else {},'checked':json.loads(r['checked_json']) if r else [],
             'metadata':reviews.review_metadata(c,rid) if r else {'highlights':[],'notes':'','decisions':{},'origins':{},'hidden':[],'accepted_overlaps':[]}}
    state['baseline'] = digest([rid,state['revision'],cat['revision'],source])
    state['state'] = r['state'] if r else None
    return state


def merged_highlights(existing, incoming, source):
    validate_highlights(incoming,{'accountabilities':[{'id':e['source_id'],'text':e['text']} for e in source['evidence']]})
    if all(any(e['id']==h['id'] and e['start']<=h['start'] and e['end']>=h['end'] for e in existing) for h in incoming):
        return [dict(h) for h in existing]
    result=[]
    for h in sorted(existing+incoming,key=lambda x:(x['id'],x['start'],x['end'])):
        if result and result[-1]['id']==h['id'] and h['start']<=result[-1]['end']:
            result[-1]['end']=max(result[-1]['end'],h['end'])
        else:result.append(dict(h))
    return result


def preview(c,pd_id,version,source,p):
    state=load(c,pd_id,version,source)
    if p.get('baseline')!=state['baseline']:
        raise ReviewError('The role or shared catalogue changed. Reload saved selections before preparing this save.',409)
    role=p.get('role',{})
    passages={str(a['id']):a['text'] for a in role.get('accountabilities',[])}
    expected={e['source_id']:e['text'] for e in source['evidence']}
    if role.get('id')!=pd_id or passages!=expected:
        raise ReviewError('The trial evidence differs from the saved PD. Re-run or reconcile the trial before saving.',409)
    selections=p.get('selections')
    remove=p.get('remove_ids',[])
    if not isinstance(selections,list) or len(selections)>1000 or not isinstance(remove,list) or not set(remove)<=set(state['selected']):
        raise ReviewError('Invalid trial selections or removals')
    items=state['catalogue']['items'];by_id={x['id']:x for x in items}
    official={(x['type'],x['onet_id']):x for x in catalogue.reference()['items']}
    operations=[];seen=set();links={i:list(a) for i,a in state['links'].items() if i not in remove}
    retained=[i for i in state['selected'] if i not in remove]
    for item in selections:
        kind,code=item.get('type'),item.get('onet_id');identity=(kind,code)
        found=by_id.get(item.get('catalogue_id'))
        if item.get('catalogue_id') and (not found or (found['type'],found['onet_id'])!=identity):
            raise ReviewError('A trial catalogue identifier does not match its O*NET item.',409)
        matches=[x for x in items if (x['type'],x['onet_id'])==identity]
        if not found and len(matches)>1:raise ReviewError('Choose the exact catalogue variant for '+str(code),409)
        found=found or (matches[0] if matches else None)
        if found and found.get('retired'):raise ReviewError('Restore retired item '+found['id']+' through the catalogue first.',409)
        key=found['id'] if found else kind+':'+code
        if key in seen:raise ReviewError('Duplicate trial selection')
        seen.add(key)
        label=item.get('label');notes=item.get('notes',found.get('matching_notes','') if found else '');aids=item.get('accountability_ids',[])
        if not isinstance(label,str) or not label.strip() or len(label)>500 or not isinstance(notes,str) or len(notes)>4000:
            raise ReviewError('Invalid trial wording or notes')
        if not isinstance(aids,list) or not set(aids)<=expected.keys():raise ReviewError('Unknown accountability link')
        op={'key':key,'catalogue_id':found['id'] if found else None,'type':kind,'onet_id':code,
            'label':label.strip(),'notes':notes,'links':sorted(set(aids)),
            'previous_label':found['label'] if found else None,'previous_notes':found.get('matching_notes','') if found else None}
        if not found:
            ref=official.get(identity)
            if not ref:raise ReviewError('Only official O*NET items can be added to the catalogue')
            hierarchies=[]
            for hierarchy in ref['hierarchies']:
                activity=official.get(('activity',hierarchy['dwa_id']),{})
                hierarchies.append({**hierarchy,'dwa_name':activity.get('original_wording') or hierarchy.get('dwa_name') or hierarchy['dwa_id']})
            chosen=p.get('classifications',{}).get(key)
            if not chosen and len(hierarchies)==1:chosen=hierarchies[0]['dwa_id']
            op.update(reference_id=ref['reference_id'],dwa_id=chosen,classifications=hierarchies)
            if chosen and chosen not in {h['dwa_id'] for h in hierarchies}:raise ReviewError('Invalid DWA classification')
        elif found['id'] in remove:raise ReviewError('An item cannot be selected and explicitly removed')
        operations.append(op)
    result={'review_id':state['review_id'],'revision':state['revision'],'catalogue_revision':state['catalogue']['revision'],
            'retained_ids':retained,'remove_ids':remove,'operations':operations,
            'highlights':merged_highlights(state['metadata']['highlights'],p.get('highlights',[]),source),
            'ready':all(o.get('catalogue_id') or o.get('dwa_id') for o in operations)}
    if 'save_state' in p:
        if p['save_state'] not in ('draft','complete'):raise ReviewError('Choose draft or complete.')
        result['save_state']=p['save_state']
        selected=set(retained)|{op['catalogue_id'] for op in operations if op['catalogue_id']}
        overlaps=[o for o in state['metadata']['accepted_overlaps'] if {o['activity_id'],o['task_id']}<=selected]
        overlaps.extend(p.get('keep_both',[]))
        accepted=reviews.rules.validate_overlaps(state['catalogue'],selected,overlaps)
        result['accepted_overlaps']=overlaps
        if p['save_state']=='complete':
            result['overlap_choices']=[{'task_id':t,'activity_id':a,'task':by_id[t]['label'],'activity':by_id[a]['label']}
                for a,tasks in reviews.rules.blockers(state['catalogue'],selected).items() if a in selected
                for t in sorted(tasks) if (t,a) not in accepted]
            result['ready']=result['ready'] and not result['overlap_choices']
    result['preview_hash']=digest(result)
    return result


def apply(c,pd_id,version,source,actor,p):
    try:uuid.UUID(p.get('request_id',''))
    except (ValueError,TypeError,AttributeError):raise ReviewError('Invalid request ID') from None
    # Serialize before checking idempotency: a concurrent copy of this request
    # may still be committing its event while we wait for the catalogue lock.
    reviews.lock(c,'catalogue:'+version)
    prior=c.execute('SELECT * FROM work_item_events WHERE request_id=?',(p['request_id'],)).fetchone()
    if prior:
        old=json.loads(prior['payload_json']).get('accountability_import',{})
        if prior['actor']!=actor or old.get('request_hash')!=digest(p):raise ReviewError('Save request ID already used',409)
        return json.loads(prior['result_json'])
    state=load(c,pd_id,version,source);reviews.lock(c,state['review_id'])
    plan=preview(c,pd_id,version,source,p)
    if p.get('preview_hash')!=plan['preview_hash'] or not plan['ready']:
        raise ReviewError('Review the complete save preview and choose any required classifications first.',409)
    selected=list(plan['retained_ids']);links={i:a for i,a in state['links'].items() if i in selected}
    revision=plan['catalogue_revision']
    for n,op in enumerate(plan['operations']):
        item_id=op['catalogue_id']
        def change(action,**extra):
            nonlocal revision
            result=catalogue.change(c,version,actor,{'request_id':str(uuid.uuid5(uuid.UUID(p['request_id']),str(n)+action)),
                'revision':revision,'action':action,**extra})
            revision=result['revision'];return result['id']
        if not item_id:item_id=change('add',reference_id=op['reference_id'],dwa_id=op['dwa_id'],text=op['label'])
        elif op['label']!=op['previous_label']:change('label',id=item_id,text=op['label'])
        if op['notes']!=(op['previous_notes'] or ''):change('note',id=item_id,text=op['notes'])
        if item_id not in selected:selected.append(item_id)
        links[item_id]=sorted(set(links.get(item_id,[])+op['links']))
    rid=state['review_id']
    if not c.execute('SELECT review_id FROM work_item_reviews WHERE review_id=?',(rid,)).fetchone():
        c.execute('INSERT INTO work_item_reviews(review_id,pd_id,version,source_hash,source_json,updated_at) VALUES(?,?,?,?,?,?)',
                  (rid,pd_id,version,digest(source),encode(source),now()))
    metadata=state['metadata']
    payload={'request_id':p['request_id'],'revision':state['revision'],'state':p.get('save_state','draft'),'selected':selected,
             'checked':state['checked'],'links':links,'notes':metadata['notes'],'highlights':plan['highlights'],
             'decisions':{i:v for i,v in metadata['decisions'].items() if i not in selected},
             'origins':metadata['origins'],'hidden':[i for i in metadata['hidden'] if i not in selected],
             'accepted_overlaps':plan.get('accepted_overlaps',[o for o in metadata['accepted_overlaps'] if o['task_id'] in selected and o['activity_id'] in selected]),
             'accountability_import':{'request_hash':digest(p),'trial_id':p.get('trial_id'),'preview_hash':plan['preview_hash']}}
    return reviews.save(c,rid,actor,payload)
