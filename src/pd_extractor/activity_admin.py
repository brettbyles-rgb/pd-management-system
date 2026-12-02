"""Catalogue maintenance and exact activity evidence for the explorer."""
import json
import os
import uuid
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from . import work_item_review as reviews
from .database import database_object_exists
from .onet_review import ReviewError, digest, encode, now
from .onet_review_api import cloud_connector, review_origin_allowed
from .work_item_api import live_source, source_from_connection
from .work_item_catalogue import change, reference, search

ROOT = Path(__file__).resolve().parents[2]


def install_local(c):
    if not database_object_exists(c, 'work_item_catalogues'):
        schema = (ROOT/'migrations/postgresql/0009_work_item_review.sql').read_text().split('GRANT SELECT')[0]
        c.executescript(schema.replace('CREATE TABLE ', 'CREATE TABLE IF NOT EXISTS '))
    if not c.execute('SELECT 1 FROM work_item_catalogues LIMIT 1').fetchone():
        raw = (ROOT/'data/work-items/retained-v2.json').read_text(encoding='utf8')
        c.execute('INSERT INTO work_item_catalogues VALUES(?,?,?)', (json.loads(raw)['version'], raw, now()))


@lru_cache(maxsize=1)
def dwa_wording():
    return {x['onet_id']: x['original_wording'] for x in reference()['items'] if x['type'] == 'activity'}


def display_items(cat):
    names = dwa_wording()
    items = []
    for x in cat['items']:
        code = x.get('dwa_id') if x['type'] == 'task' else x['onet_id']
        dwa = names.get(code, '')
        label = dwa if x.get('show') == 'dwa' and dwa else x['label']
        items.append({**x, 'dwa_code':code, 'dwa_wording':dwa, 'display':label})
    return items


def published(c, payload):
    """Expose only selected IDs and labels from each PD's last completion."""
    if not payload.get('roles'):
        return
    postgres = getattr(c, 'backend', '') == 'postgresql'
    state = "(CAST(e.result_json AS jsonb)->>'state')" if postgres else "json_extract(e.result_json,'$.state')"
    rows = c.execute(f'''SELECT pd_id,version,payload_json FROM (
        SELECT r.pd_id,r.version,e.payload_json,ROW_NUMBER() OVER (
          PARTITION BY r.pd_id ORDER BY e.created_at DESC,e.revision DESC,e.request_id DESC) AS n
        FROM work_item_events e JOIN work_item_reviews r ON r.review_id=e.review_id
        WHERE {state}='complete') ranked WHERE n=1''').fetchall()
    roles = {r['pd_id']:r for r in payload['roles']}
    labels, catalogues = {}, {}
    for row in rows:
        role = roles.get(row['pd_id'])
        if role is None:
            continue
        version = row['version']
        if version not in catalogues:
            catalogues[version] = {x['id']:x for x in display_items(reviews.catalogue(c,version))}
        role['published_version'] = version
        role['published_items'] = []
        for item_id in json.loads(row['payload_json'])['selected']:
            item = catalogues[version].get(item_id)
            if item:
                key = encode([version,item['type'],item_id])
                labels[key] = item['display']
                role['published_items'].append(key)
    payload['labels'].update(labels)


def current(c, version):
    rows = c.execute('''SELECT pd_id,review_id,revision,state,selections_json,source_hash
        FROM work_item_reviews WHERE version=? AND revision>0
        ORDER BY updated_at DESC,revision DESC,review_id''',(version,)).fetchall()
    result = {}
    for r in rows:
        result.setdefault(r['pd_id'],dict(r))
    return result


def active_roles(live):
    families = {}
    tree = {r['code']:r for r in live.execute('SELECT code,name,parent_code FROM active_job_family_entries')}
    for r in live.execute('''SELECT position_description_id,mapping_name,mapping_code
        FROM active_pd_job_family_mappings ORDER BY mapping_rank'''):
        labels = families.setdefault(r['position_description_id'],[])
        code = r['mapping_code']
        seen = set()
        while code and code not in seen:
            seen.add(code)
            node = tree.get(code)
            label = f"{code} {node['name'] if node else r['mapping_name']}"
            if label not in labels:
                labels.append(label)
            code = node['parent_code'] if node else None
    rows = live.execute("""SELECT id,role_title AS title,position_description_no AS number,
        classification_grade_band AS grade FROM position_descriptions WHERE record_status='active'
        ORDER BY role_title,id""").fetchall()
    return [{**dict(r),'family':' · '.join(families.get(r['id'],[]))} for r in rows]


def assign(c, live_connect, actor, p):
    version, changes, state = p.get('version'), p.get('changes'), p.get('state')
    if not isinstance(version,str):
        raise ReviewError('Choose a catalogue')
    try:
        batch = uuid.UUID(p['request_id'])
    except (KeyError,TypeError,ValueError,AttributeError):
        raise ReviewError('Invalid save request') from None
    if state not in {'draft','complete'} or not isinstance(changes,list) or not changes:
        raise ReviewError('Choose roles to save and a review state')
    if any(not isinstance(x,dict) or type(x.get('id')) is not int for x in changes):
        raise ReviewError('Invalid role')
    ids = [x['id'] for x in changes]
    if len(set(ids)) != len(ids):
        raise ReviewError('A role appears twice')
    reviews.lock(c,'catalogue:'+version)
    signature = digest(p)
    # An atomic batch has either all its events or none of them.
    prior = c.execute('SELECT actor,payload_json FROM work_item_events WHERE request_id=?',
                      (str(uuid.uuid5(batch,str(min(ids)))),)).fetchone()
    if prior:
        if prior['actor'] != actor or json.loads(prior['payload_json']).get('admin_batch') != signature:
            raise ReviewError('Request ID already used',409)
        return {'saved':len(ids)}
    cat = reviews.catalogue(c,version)
    if cat['revision'] != p.get('catalogue_revision'):
        raise ReviewError('The catalogue changed. Reload before saving.',409)
    saved = current(c,version)
    with closing(live_connect()) as live:
        active = {r['id'] for r in live.execute("SELECT id FROM position_descriptions WHERE record_status='active'")}
        for edit in sorted(changes,key=lambda x:x['id']):
            pd_id = edit['id']
            if pd_id not in active:
                raise ReviewError('This role is no longer active.',409)
            old = saved.get(pd_id,{})
            if (edit.get('review_id'),edit.get('revision')) != (old.get('review_id'),old.get('revision',0)):
                raise ReviewError('A role has changed. Reload before saving.',409)
            source = source_from_connection(live,pd_id,allow_empty=True)
            fingerprint = digest(source)
            rid = str(uuid.uuid5(uuid.NAMESPACE_URL,digest([pd_id,version,fingerprint])))
            if old and old['source_hash'] != fingerprint:
                raise ReviewError(f"The PD for {source['title']} has changed. Refresh its review before reconciliation.",409)
            rid = old.get('review_id',rid)
            c.execute('''INSERT INTO work_item_reviews(review_id,pd_id,version,source_hash,source_json,updated_at)
                VALUES(?,?,?,?,?,?) ON CONFLICT(review_id) DO NOTHING''',(rid,pd_id,version,fingerprint,encode(source),now()))
            r = reviews.review(c,rid)
            selected = edit.get('selected')
            if not isinstance(selected,list) or any(not isinstance(i,str) for i in selected):
                raise ReviewError('Invalid activity selections')
            meta = reviews.review_metadata(c,rid)
            meta['hidden'] = [i for i in meta['hidden'] if i not in selected]
            meta['decisions'] = {i:v for i,v in meta['decisions'].items() if i not in selected}
            meta['accepted_overlaps'] = [o for o in meta['accepted_overlaps'] if o['task_id'] in selected and o['activity_id'] in selected]
            links = {i:v for i,v in json.loads(r['links_json']).items() if i in selected}
            reviews.save(c,rid,actor,{**meta,'revision':edit['revision'],'selected':selected,'state':state,
                'links':links,'checked':json.loads(r['checked_json']),'admin_batch':signature,
                'request_id':str(uuid.uuid5(batch,str(pd_id)))},version=version,manual=True,locked_catalogue=cat)
    return {'saved':len(ids)}


def router(settings, connect):
    api = APIRouter()
    def live():
        return connect(settings)

    @contextmanager
    def storage(write=False, refresh_preview=False):
        with closing(cloud_connector() if settings.database_url else live()) as c:
            try:
                preview_url = None if settings.database_url else os.environ.get('PD_ACTIVITY_PREVIEW_READ_URL')
                refresh_needed = preview_url and (write or refresh_preview)
                if (write or refresh_needed) and not settings.database_url:
                    c.execute('BEGIN IMMEDIATE')
                if refresh_needed:
                    from .activity_preview import refresh
                    try:
                        refresh(c, settings.database_path, preview_url)
                    except ReviewError:
                        raise
                    except Exception:
                        raise ReviewError('Could not refresh the preview from hosted assignments. Please reload to retry.',503) from None
                yield c
                if write or refresh_needed:
                    c.commit()
            except ReviewError as exc:
                c.rollback()
                raise HTTPException(exc.status,str(exc)) from None

    @api.get('/admin',response_class=HTMLResponse)
    def landing():
        return Path(__file__).with_name('templates').joinpath('catalogue_admin.html').read_text(encoding='utf8')

    @api.get('/admin/activities',response_class=HTMLResponse)
    def page():
        return Path(__file__).with_name('templates').joinpath('activity_admin.html').read_text(encoding='utf8')

    @api.get('/api/onet-review/activity-admin/data')
    def data(version:str=''):
        with storage(refresh_preview=True) as c, closing(live()) as pd:
            versions = [r['version'] for r in c.execute('SELECT version FROM work_item_catalogues ORDER BY created_at DESC')]
            if not versions:
                raise HTTPException(409,'Install the activity catalogue first.')
            version = version or versions[0]
            cat = reviews.catalogue(c,version)
            saved = current(c,version)
            roles = active_roles(pd)
            for role in roles:
                r = saved.get(role['id'],{})
                role.update(review_id=r.get('review_id'),revision=r.get('revision',0),state=r.get('state','unreviewed'),
                            selected=json.loads(r.get('selections_json','[]')))
            source = 'hosted' if settings.database_url else (
                'refreshed-preview' if os.environ.get('PD_ACTIVITY_PREVIEW_READ_URL') else 'local')
            return dict(versions=versions,version=version,revision=cat['revision'],items=display_items(cat),
                        roles=roles,assignment_source=source)

    @api.post('/api/onet-review/activity-admin/save')
    @api.post('/api/onet-review/activity-admin/catalogue')
    @api.post('/api/onet-review/activity-admin/display')
    def save(request:Request, payload:dict):
        if request.headers.get('X-Review-Request') != '1' or not review_origin_allowed(request) or request.headers.get('sec-fetch-site')=='cross-site':
            raise HTTPException(403,'Cross-site request rejected')
        actor = getattr(request.state,'onet_reviewer',None) or getattr(request.state,'admin_actor',None) or 'Local administrator'
        with storage(True) as c:
            if request.url.path.endswith('/display'):
                return change(c,payload.get('version'),actor,{**payload,'action':'display'})
            if request.url.path.endswith('/catalogue'):
                if payload.get('action') not in {'retire','restore','add'}:
                    raise HTTPException(400,'Unknown catalogue operation')
                return change(c,payload.get('version'),actor,payload)
            return assign(c,live,actor,payload)

    @api.get('/api/onet-review/activity-admin/search')
    def find(version:str,q:str):
        with storage() as c:
            return search(c,version,q[:200])

    @api.get('/api/onet-review/activity-admin/evidence')
    def evidence(pd_id:int,version:str):
        with storage() as c:
            r = c.execute('''SELECT source_json,links_json FROM work_item_reviews
                WHERE pd_id=? AND version=? AND revision>0 ORDER BY updated_at DESC,review_id LIMIT 1''',
                (pd_id,version)).fetchone()
            source = json.loads(r['source_json']) if r else live_source(live,pd_id,allow_empty=True)
            return {'evidence':source['evidence'],'links':json.loads(r['links_json']) if r else {}}
    return api
