"""New work-item screen. Reuses the existing authenticated cloud boundary."""
import json
import os
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool
from . import work_item_review as workflow
from .onet_jev_workflow import role_source
from .onet_review import digest, ReviewError
from .onet_scoring_pilot import normalise


def live_source(live_connect, pd_id, *, allow_empty=False):
    live = live_connect()
    try:
        return source_from_connection(live,pd_id,allow_empty=allow_empty)
    finally:
        live.close()


def source_from_connection(live, pd_id, *, allow_empty=False):
    pd, raw = role_source(live,pd_id,manual=True) if allow_empty else role_source(live,pd_id)
    rules = json.loads((Path(__file__).resolve().parents[2]/'docs/onet-boilerplate-exclusions-v1.json').read_text(encoding='utf-8'))
    exclusions={normalise(r['text']).casefold():r['rule_id'] for r in rules['rules']}
    evidence={'included':[],'excluded':[]}
    if raw['purpose'].strip():evidence['included'].append({'source_id':'PURPOSE','text':raw['purpose']})
    for item in raw['accountabilities']:
        if normalise(item['text']).casefold() in exclusions:
            evidence['excluded'].append(item)
        elif item['text'].strip():evidence['included'].append(item)
    if not allow_empty and not any(e['text'].strip() for e in evidence['included']):
        raise ReviewError('No substantive purpose or accountabilities available',409)
    return {'title':pd['role_title'],'pd_number':pd['position_description_no'],
            'raw_hash':digest(raw),'evidence':evidence['included'],'excluded':evidence['excluded']}


def make_router(connect, live_connect, identity, transaction):
    router = APIRouter()

    def source(pd_id):
        return live_source(live_connect,pd_id)

    async def body(request):
        raw = await request.body()
        if len(raw)>250000:
            raise HTTPException(413,'Request is too large')
        try:
            value = json.loads(raw)
        except ValueError:
            raise HTTPException(400,'Invalid JSON') from None
        if not isinstance(value,dict):
            raise HTTPException(400,'Expected an object')
        return value

    @router.get('/work-item-review',response_class=HTMLResponse)
    def page(request:Request):
        identity(request)
        return Path(__file__).with_name('templates').joinpath('work_item_review.html').read_text(encoding='utf-8')

    @router.get('/work-item-review-2', response_class=HTMLResponse)
    def page_two(request: Request):
        html = page(request)
        script = Path(__file__).with_name('templates').joinpath('work_item_passages.js').read_text(encoding='utf-8')
        return html.replace('<html lang="en">', '<html lang="en" data-passage-review>').replace(
            '>Work item review<', '>Work Item Review 2<').replace('</html>', '<script>'+script+'</script></html>')

    @router.post('/api/onet-review/work-items/{rid}/passages')
    def prepare_passages(rid: str, request: Request):
        from .work_item_passages import prepare
        identity(request)
        with transaction() as c:
            return prepare(c, rid)

    @router.post('/api/onet-review/work-items/{rid}/passage-step')
    async def passage_step(rid: str, request: Request):
        from .work_item_passages import score
        identity(request)
        payload = await body(request)
        try:
            return await run_in_threadpool(score, connect, rid, str(payload.get('batch', '')),
                                           os.environ.get('TYPESAFE_API_KEY', ''), payload.get('retry') is True)
        except ReviewError as e:
            raise HTTPException(e.status, str(e)) from None

    @router.get('/api/onet-review/work-items/catalogues')
    def catalogues(request:Request):
        identity(request)
        with transaction() as c:
            return [dict(r) for r in c.execute('SELECT version,created_at FROM work_item_catalogues ORDER BY created_at DESC').fetchall()]

    @router.post('/api/onet-review/work-items/{pd_id}/start')
    async def start(pd_id:int,request:Request):
        actor=identity(request)
        payload=await body(request)
        with transaction() as c:
            if payload.get('pilot_preview_hash'):
                from .work_item_pilot import import_review
                return import_review(c,pd_id,payload.get('version'),source(pd_id),actor,payload['pilot_preview_hash'])
            if payload.get('copy_from'):
                if payload.get('passage_review') is True:
                    from .work_item_passages import copy_selections
                    return copy_selections(c, pd_id, payload, source(pd_id), actor)
                return workflow.copy_start(c,pd_id,payload.get('version'),source(pd_id),payload['copy_from'],payload.get('copy_revision'),actor)
            return workflow.start(c,pd_id,payload.get('version'),source(pd_id))

    @router.get('/api/onet-review/work-items/{pd_id}/pilot-preview')
    def pilot_preview(pd_id:int,version:str,request:Request):
        identity(request)
        from .work_item_pilot import preview
        with transaction() as c:return preview(c,pd_id,version,source(pd_id))

    @router.get('/api/onet-review/work-items/{rid}/status')
    def status(rid:str,request:Request):
        identity(request)
        with transaction() as c:
            return workflow.status(c,rid)

    @router.get('/api/onet-review/work-items/{version}/usage')
    def usage(version:str,request:Request):
        identity(request)
        with transaction() as c:return workflow.usage(c,version)

    @router.post('/api/onet-review/work-items/{rid}/step')
    def step(rid:str,request:Request,compact:bool=False):
        identity(request)
        try:
            return workflow.step(connect,rid,os.environ.get('TYPESAFE_API_KEY',''),compact=compact)
        except ReviewError as e:
            raise HTTPException(e.status,str(e)) from None
        except Exception:
            raise HTTPException(503,'Scoring could not be confirmed. Reopen to check saved progress; requests will not be repeated.') from None

    @router.post('/api/onet-review/work-items/{rid}/save')
    @router.post('/api/onet-review/work-items/{rid}/passage-save')
    async def save(rid:str,request:Request):
        actor=identity(request)
        payload=await body(request)
        if '_bulk' in payload:
            raise HTTPException(400,'Bulk provenance is created only by the bulk edit workflow.')
        if 'pilot_import' in payload:
            raise HTTPException(400,'Pilot provenance is created only by the pilot import workflow.')
        def persist():
            with transaction() as c:
                r=workflow.review(c,rid)
                if digest(source(r['pd_id']))!=r['source_hash']:
                    raise ReviewError('The PD has changed. Saved draft remains available; reopen the current PD.',409)
                if request.url.path.endswith('/passage-save'):
                    return workflow.save(c,rid,actor,payload,version=r['version'],manual=True)
                return workflow.save(c,rid,actor,payload,version=r['version'])
        return await run_in_threadpool(persist)

    @router.post('/api/onet-review/work-items/{rid}/links')
    async def links(rid:str,request:Request):
        identity(request);payload=await body(request)
        # Blocking provider work runs outside the ASGI event loop.
        from starlette.concurrency import run_in_threadpool
        try:
            return await run_in_threadpool(workflow.suggest_links,connect,rid,payload.get('selected'),os.environ.get('TYPESAFE_API_KEY',''))
        except ReviewError as e:
            raise HTTPException(e.status,str(e)) from None

    @router.get('/api/onet-review/work-items/{version}/search')
    def search(version:str,q:str,request:Request):
        identity(request)
        from .work_item_catalogue import search
        with transaction() as c:return search(c,version,q[:200])

    @router.post('/api/onet-review/work-items/{version}/catalogue')
    async def edit(version:str,request:Request):
        actor=identity(request);payload=await body(request)
        from .work_item_catalogue import change
        with transaction() as c:return change(c,version,actor,payload)

    from .bulk_assignment_api import make_router as bulk_router
    router.include_router(bulk_router(identity, transaction, source, body))
    from .component_review_api import make_router as component_router
    router.include_router(component_router(connect, identity, transaction, source, body))
    return router
