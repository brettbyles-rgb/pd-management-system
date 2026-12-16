"""Narrow cloud-only router, installed separately from legacy SQLite writers."""
import os
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from .database import connect_database
from .onet_review import ReviewError, open_review, save_review, vocabulary, review_metrics
from .onet_catalogue import catalogue, create_activity, usage, retire_activity, retirement_matches, matching_notes, save_matching_note, alternative_labels, save_alternative_label
from .onet_scoring_jobs import create_job, job_status, submit_result, open_scored_review
from . import onet_jev_workflow as jev
from .onet_copy import copy_options, copy_review


def is_review_write(request):
    # The read-only profile exempts only these two exact route shapes.
    parts = request.url.path.strip('/').split('/')
    if request.method == 'POST' and parts[:3] == ['api','onet-review','activity-admin']:
        return len(parts) == 4 and parts[3] in {'save','display','catalogue'}
    if request.method == 'POST' and parts[:2] == ['accountability-review','api']:
        tail=parts[2:]
        return (len(tail)==1 and tail[0] in {'keys','check-openai','candidates','shortlist','preview','create'}) or (len(tail)==3 and tail[0]=='runs' and tail[2] in {'start','pause','budget','labels','compare'}) or (len(tail)==3 and tail[0]=='shared' and tail[2] in {'preview','apply'})
    if request.method == 'POST' and len(parts) == 4 and parts[:3] == ['api','onet-review','bulk']:
        return parts[3] in {'preview','apply'}
    if request.method == 'POST' and len(parts) == 5 and parts[:3] == ['api','onet-review','components']:
        return parts[4] in {'start','save','step'}
    if request.method == 'POST' and len(parts) == 5 and parts[:3] == ['api','onet-review','work-items']:
        return parts[4] in {'start','save','step','links','catalogue','passages','passage-step','passage-save'}
    return request.method == 'POST' and len(parts) == 5 and parts[:2] == ['api','onet-review'] and (parts[4] in {'open','save','prepare-scoring'} or (parts[2]=='catalogue' and parts[4] in {'create','retire','note','label'}) or (parts[2]=='jobs' and parts[4] in {'result','review'}) or (parts[2]=='pd' and parts[4] in {'start','copy'}) or (parts[2]=='jev' and parts[4] in {'step','review'}))


def review_origin_allowed(request):
    """Permit same-host HTTPS when the reverse proxy uses HTTP internally.

    Never trust an arbitrary forwarded host or accept a different origin host.
    Sec-Fetch-Site and the required custom header are checked separately.
    """
    origin=request.headers.get('origin')
    if not origin:return True
    return origin in {str(request.base_url).rstrip('/'), 'https://'+request.url.netloc}


def cloud_connector():
    url = os.environ.get('PD_ACTIVITY_REVIEW_DATABASE_URL','').strip()
    if not url:
        raise HTTPException(503,'Cloud review storage is not configured. No review has been saved.')
    if not url.startswith(('postgresql://','postgres://')):
        raise HTTPException(503,'Cloud review storage requires PostgreSQL.')
    c = connect_database(Path('.'),url)
    try:
        role = c.execute('SELECT current_user AS name').fetchone()['name']
        if role != 'pd_activity_reviewer':
            raise HTTPException(503,'Review storage must use the dedicated pd_activity_reviewer database role.')
        return c
    except Exception:
        c.close()
        raise


def live_connector():
    url=os.environ.get('PD_MANAGEMENT_DATABASE_URL','')
    if not url: raise HTTPException(503,'PD cloud storage is not configured')
    return connect_database(Path('.'),url,read_only=True)


def make_router(connect=cloud_connector, actor=None, live_connect=live_connector):
    router = APIRouter()

    def identity(request):
        value = actor(request) if actor else getattr(request.state,'onet_reviewer',None)
        if not value:
            raise HTTPException(401,'Authenticated cloud reviewer required')
        return value

    def freshness(c,source_id):
        # Legacy snapshots have no live hash and retain their original workflow.
        import json
        source=c.execute('SELECT source_json FROM onet_sources WHERE source_id=?',(source_id,)).fetchone()
        if source and json.loads(source['source_json']).get('live_source_hash'):
            live=live_connect()
            try: jev.assert_fresh(c,live,source_id)
            finally: live.close()

    @contextmanager
    def transaction():
        c = None
        try:
            c = connect()
            yield c
            c.commit()
        except ReviewError as e:
            if c: c.rollback()
            raise HTTPException(e.status,str(e)) from None
        except HTTPException:
            if c: c.rollback()
            raise
        except Exception:
            if c: c.rollback()
            # Never expose credentials, source text or database diagnostics.
            raise HTTPException(503,'Cloud operation failed. Your changes are not confirmed saved; retry the same save.') from None
        finally:
            if c: c.close()

    @router.get('/onet-review',response_class=HTMLResponse)
    def page(request: Request):
        identity(request)
        return Path(__file__).with_name('templates').joinpath('onet_review.html').read_text(encoding='utf-8')

    @router.get('/api/onet-review/queue')
    def queue(request: Request):
        identity(request)
        with transaction() as c:
            releases = [dict(r) for r in c.execute('SELECT * FROM onet_releases ORDER BY version').fetchall()]
            sources = [dict(r) for r in c.execute('SELECT source_id,role_id,source_json FROM onet_sources ORDER BY role_id,created_at DESC').fetchall()]
            reviews = [dict(r) for r in c.execute('SELECT source_id,version,state,revision FROM onet_reviews').fetchall()]
        import json
        for s in sources:
            s['title'] = json.loads(s.pop('source_json'))['title']
        return {'releases':releases,'sources':sources,'reviews':reviews}

    @router.get('/api/onet-review/roles')
    def role_queue(request: Request):
        identity(request)
        live=live_connect()
        try:
            return {'roles':[dict(r) for r in live.execute("""
                SELECT p.id,p.role_title,p.position_description_no
                FROM position_descriptions p
                WHERE p.record_status='active'
                   OR (p.record_status IN ('draft','awaiting_publication') AND EXISTS (
                       SELECT 1 FROM validation_records v
                       WHERE v.position_description_id=p.id
                         AND v.validation_status='Validated'
                   ))
                ORDER BY p.role_title,p.id
            """).fetchall()],
                    'configured':bool(os.environ.get('TYPESAFE_API_KEY','').strip())}
        finally: live.close()

    @router.post('/api/onet-review/pd/{pd_id}/start')
    async def start_jev(pd_id: int,request: Request):
        reviewer=identity(request); payload=await object_body(request,20000)
        if not os.environ.get('TYPESAFE_API_KEY','').strip(): raise HTTPException(503,'Jev API access is not configured')
        with transaction() as c:
            live=live_connect()
            try: pd,raw=jev.role_source(live,pd_id)
            finally: live.close()
            return jev.prepare(c,pd,raw,payload.get('version'),reviewer)

    @router.get('/api/onet-review/copy-options')
    def sources_to_copy(version: str,request: Request):
        identity(request)
        with transaction() as c:return copy_options(c,version)

    @router.post('/api/onet-review/pd/{pd_id}/copy')
    async def copy_to_pd(pd_id: int,request: Request):
        reviewer=identity(request); payload=await object_body(request,20000)
        if not isinstance(payload.get('version'),str) or not isinstance(payload.get('source_id'),str):
            raise HTTPException(400,'Choose a source review and catalogue')
        with transaction() as c:
            live=live_connect()
            try:pd,raw=jev.role_source(live,pd_id)
            finally:live.close()
            return copy_review(c,pd,raw,payload['version'],payload['source_id'],payload.get('revision'),reviewer)

    @router.get('/api/onet-review/pd/{pd_id}/progress')
    def role_progress(pd_id: int,version: str,request: Request):
        identity(request)
        with transaction() as c:
            live=live_connect()
            try: _,raw=jev.role_source(live,pd_id)
            finally:live.close()
            import json
            copies=c.execute('SELECT s.source_id,s.source_json FROM onet_sources s JOIN onet_reviews r ON r.source_id=s.source_id WHERE s.pd_id=? AND r.version=? AND r.revision>0 ORDER BY r.updated_at DESC',(pd_id,version)).fetchall()
            for row in copies:
                snapshot=json.loads(row['source_json'])
                if snapshot.get('copied_from') and snapshot.get('live_source_hash')==jev.digest(raw):
                    return {'state':'copied','source_id':row['source_id'],'version':version}
            job=c.execute('SELECT j.job_id FROM onet_jev_jobs j JOIN onet_sources s ON j.source_id=s.source_id WHERE s.pd_id=? AND j.version=? AND j.source_hash=? ORDER BY j.created_at DESC LIMIT 1',(pd_id,version,jev.digest(raw))).fetchone()
            return jev.status(c,job['job_id']) if job else {'state':'not_started'}

    @router.get('/api/onet-review/jev/{job_id}')
    def jev_status(job_id: str,request: Request):
        identity(request)
        with transaction() as c:return jev.status(c,job_id)

    @router.post('/api/onet-review/jev/{job_id}/step')
    def jev_step(job_id: str,request: Request):
        identity(request)
        try: return jev.step(connect,job_id,os.environ.get('TYPESAFE_API_KEY','').strip())
        except ReviewError as e: raise HTTPException(e.status,str(e)) from None
        except Exception: raise HTTPException(503,'Scoring progress could not be confirmed. Reopen the role to check saved progress; uncertain requests will not be repeated.') from None

    @router.post('/api/onet-review/jev/{job_id}/review')
    def jev_review(job_id: str,request: Request):
        reviewer=identity(request)
        with transaction() as c:
            s=jev.status(c,job_id);freshness(c,s['source_id'])
            return jev.open_job(c,job_id,reviewer)

    @router.get('/api/onet-review/vocabulary/{version}')
    def words(version: str, request: Request):
        identity(request)
        with transaction() as c: result = vocabulary(c,version)
        return result

    @router.get('/api/onet-review/metrics')
    def metrics(request: Request):
        identity(request)
        with transaction() as c: result = review_metrics(c)
        return result

    async def object_body(request, limit=2000000):
        import json
        body=await request.body()
        if len(body)>limit:raise HTTPException(413,'Request is too large')
        try:value=json.loads(body)
        except ValueError:raise HTTPException(400,'Invalid JSON') from None
        if not isinstance(value,dict):raise HTTPException(400,'Expected an object')
        return value

    @router.post('/api/onet-review/{source_id}/{version}/prepare-scoring')
    async def prepare_scoring(source_id: str, version: str, request: Request):
        reviewer=identity(request)
        payload=await object_body(request,20000)
        with transaction() as c:return create_job(c,source_id,version,reviewer,payload)

    @router.get('/api/onet-review/jobs/{job_id}')
    def scoring_status(job_id: str, request: Request):
        identity(request)
        with transaction() as c:return job_status(c,job_id)

    @router.post('/api/onet-review/jobs/{job_id}/result')
    async def scoring_result(job_id: str, request: Request):
        reviewer=identity(request)
        payload=await object_body(request)
        batch_id=payload.get('batch_id')
        if not isinstance(batch_id,str):raise HTTPException(400,'batch_id required')
        with transaction() as c:return submit_result(c,job_id,batch_id,reviewer,payload)

    @router.post('/api/onet-review/jobs/{job_id}/review')
    def scored_review(job_id: str, request: Request):
        reviewer=identity(request)
        with transaction() as c:return open_scored_review(c,job_id,reviewer)

    @router.get('/api/onet-review/catalogue/{version}')
    def catalogue_view(version: str, request: Request):
        identity(request)
        with transaction() as c:
            return {'activities':catalogue(c,version),'usage':usage(c,version),'retirement_matches':retirement_matches(c),'matching_notes':matching_notes(c),'alternative_labels':alternative_labels(c)}

    @router.post('/api/onet-review/catalogue/{version}/label')
    async def alternative_label_save(version: str, request: Request):
        reviewer=identity(request)
        payload=await object_body(request,10000)
        with transaction() as c:return save_alternative_label(c,version,reviewer,payload)

    @router.post('/api/onet-review/catalogue/{version}/note')
    async def matching_note_save(version: str, request: Request):
        reviewer=identity(request)
        payload=await object_body(request,30000)
        with transaction() as c:return save_matching_note(c,version,reviewer,payload)

    @router.post('/api/onet-review/catalogue/{version}/retire')
    async def catalogue_retire(version: str, request: Request):
        reviewer=identity(request)
        payload=await object_body(request,20000)
        with transaction() as c:return retire_activity(c,version,reviewer,payload)

    @router.post('/api/onet-review/catalogue/{version}/create')
    async def catalogue_create(version: str, request: Request):
        reviewer=identity(request)
        body=await request.body()
        if len(body)>20000: raise HTTPException(413,'Activity is too large')
        import json
        try: payload=json.loads(body)
        except ValueError: raise HTTPException(400,'Invalid JSON') from None
        with transaction() as c: result=create_activity(c,version,reviewer,payload)
        return result

    # Specific work-item paths must precede the legacy catch-all save route.
    # Otherwise /work-items/<rid>/save is interpreted as a pilot save.
    from .work_item_api import make_router as work_item_router
    router.include_router(work_item_router(connect, live_connect, identity, transaction))

    @router.post('/api/onet-review/{source_id}/{version}/open')
    def start(source_id: str, version: str, request: Request):
        reviewer = identity(request)
        with transaction() as c: result = open_review(c,source_id,version,reviewer)
        return result

    @router.post('/api/onet-review/{source_id}/{version}/save')
    async def save(source_id: str, version: str, request: Request):
        reviewer = identity(request)
        body = await request.body()
        if len(body)>250000: raise HTTPException(413,'Review is too large')
        import json
        try: payload = json.loads(body)
        except ValueError: raise HTTPException(400,'Invalid JSON') from None
        with transaction() as c:
            freshness(c,source_id)
            result = save_review(c,source_id,version,reviewer,payload)
        return result

    return router
