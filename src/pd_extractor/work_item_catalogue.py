"""Official search and audited shared labels. No standalone custom-item creation."""
import json
import uuid
from functools import lru_cache
from pathlib import Path
from .onet_review import ReviewError, encode, now
from .work_item_review import catalogue, lock


@lru_cache(maxsize=1)
def reference():
    path=Path(__file__).resolve().parents[2]/'data/work-items/onet-search-31.json'
    if not path.exists():raise ReviewError('Full O*NET reference has not been installed',503)
    return json.loads(path.read_text(encoding='utf8'))


def search(c,version,query):
    cat=catalogue(c,version);words=query.casefold().split()
    if not words:return []
    existing={}
    for x in cat['items']:existing.setdefault((x['type'],x['onet_id']),[]).append(x['id'])
    matches=[]
    for x in reference()['items']:
        if all(w in (x['onet_id']+' '+x['original_wording']).casefold() for w in words):
            ids=existing.get((x['type'],x['onet_id']),[])
            matches.append({**x,'existing_ids':ids,'existing_items':[i for i in cat['items'] if i['id'] in ids]})
            if len(matches)==50:break
    return matches


def change(c,version,actor,p):
    lock(c,'catalogue:'+version)
    cat=catalogue(c,version)
    try:uuid.UUID(p.get('request_id',''))
    except (ValueError,TypeError,AttributeError):raise ReviewError('Invalid request ID') from None
    old=c.execute('SELECT * FROM work_item_catalogue_events WHERE event_id=?',(p['request_id'],)).fetchone()
    if old:
        saved=json.loads(old['payload_json'])
        if old['version']!=version or old['actor']!=actor or saved['request']!=p:raise ReviewError('Request ID already used',409)
        return {'saved':True,'id':saved.get('id') or saved['item']['id'],'revision':old['revision']}
    if type(p.get('revision')) is not int or p['revision']!=cat['revision']:
        raise ReviewError('Shared catalogue changed. Reload before saving.',409)
    if p.get('action') == 'display':
        item = next((i for i in cat['items'] if i['id'] == p.get('id')), None)
        label, show = p.get('text'), p.get('show')
        if not item or not isinstance(label, str) or len(label) > 500:
            raise ReviewError('Choose an item and enter a label of up to 500 characters')
        if show not in {'item', 'dwa'} or (show == 'dwa' and (item['type'] != 'task' or not item.get('dwa_id'))):
            raise ReviewError('Choose an available display wording')
        event = {'action':'display', 'id':item['id'], 'text':label.strip() or item['original_wording'], 'show':show}
    elif p.get('action') in {'label','note'}:
        x=next((x for x in cat['items'] if x['id']==p.get('id')),None)
        if not x:raise ReviewError('Unknown work item')
        value=p.get('text')
        if not isinstance(value,str) or len(value)>(500 if p['action']=='label' else 4000):raise ReviewError('Invalid text')
        if p['action']=='label' and not value.strip():value=x['original_wording']
        event={'action':'edit','id':x['id'],'field':'label' if p['action']=='label' else 'matching_notes','text':value.strip()}
    elif p.get('action')=='restore':
        x=next((x for x in cat['items'] if x['id']==p.get('id')),None)
        if not x:raise ReviewError('Unknown work item')
        if not x.get('retired'):raise ReviewError('This work item is already active',409)
        event={'action':'restore','id':x['id']}
    elif p.get('action')=='retire':
        x=next((x for x in cat['items'] if x['id']==p.get('id')),None)
        if not x:raise ReviewError('Unknown work item')
        # The catalogue lock is also held by saves: current selections and retirement
        # cannot race. Earlier revisions remain intact in the immutable audit.
        for row in c.execute('SELECT selections_json FROM work_item_reviews WHERE version=?',(version,)).fetchall():
            if x['id'] in json.loads(row['selections_json']):
                raise ReviewError('Cannot retire an item selected in a current saved review. Remove it from all saved drafts and completed reviews first.',409)
        event={'action':'retire','id':x['id']}
    elif p.get('action')=='add':
        ref=next((x for x in reference()['items'] if x['reference_id']==p.get('reference_id')),None)
        if not ref:raise ReviewError('Choose an official O*NET item')
        if any((x['type'],x['onet_id'])==(ref['type'],ref['onet_id']) for x in cat['items']):
            raise ReviewError('This O*NET item is already in your catalogue. Select or edit the existing item.',409)
        h=next((h for h in ref['hierarchies'] if h['dwa_id']==p.get('dwa_id')),None)
        if not h:raise ReviewError('Choose one of the official DWA/IWA classifications for this task')
        label=p.get('text') or ref['original_wording']
        if not isinstance(label,str) or not label.strip() or len(label)>500:raise ReviewError('Invalid alternate label')
        next_id=str(max([int(x['id']) for x in cat['items'] if x['id'].isdigit()] or [99999])+1)
        item={'id':next_id,'type':ref['type'],
              'onet_id':ref['onet_id'],'label':label.strip(),'original_wording':ref['original_wording'],
              'legacy_id':'','matching_notes':'','interpersonal_order':None,'leadership_order':None,**h}
        # Exclusions are explicit reviewer choices, not automatically inferred from taxonomy.
        excluded=p.get('exclude_ids',[])
        if not isinstance(excluded,list) or any(not isinstance(a,str) for a in excluded) or len(set(excluded))!=len(excluded):raise ReviewError('Invalid exclusion list')
        allowed={x['id'] for x in cat['items'] if x['type']=='activity' and any(h['dwa_id']==x['onet_id'] for h in ref['hierarchies'])}
        if (ref['type']!='task' and excluded) or not set(excluded)<=allowed:raise ReviewError('Invalid task exclusions')
        event={'action':'add','item':item,'exclusions':[[item['id'],a] for a in excluded]}
    else:raise ReviewError('Unsupported catalogue action')
    event['request']=p
    c.execute('INSERT INTO work_item_catalogue_events VALUES(?,?,?,?,?,?)',
              (p['request_id'],version,cat['revision']+1,actor,encode(event),now()))
    return {'saved':True,'id':event.get('id') or event['item']['id'],'revision':cat['revision']+1}
