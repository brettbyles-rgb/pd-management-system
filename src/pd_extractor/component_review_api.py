"""Alternate UI and authenticated, isolated component experiment endpoints."""
import os
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool
from . import component_review as experiments
from . import work_item_review as workflow
from .onet_review import ReviewError, digest


def make_router(connect, identity, transaction, source, body):
    router = APIRouter()

    @router.get('/activity-components', response_class=HTMLResponse)
    def page(request: Request):
        identity(request)
        return Path(__file__).with_name('templates').joinpath('activity_components.html').read_text(encoding='utf-8')

    @router.get('/api/onet-review/components/{pd_id}/source')
    def get_source(pd_id: int, request: Request):
        identity(request)
        try:
            value = source(pd_id)
            return {'source': value, 'source_hash': digest(value)}
        except ReviewError as e:
            raise HTTPException(e.status, str(e)) from None

    @router.get('/api/onet-review/components/{pd_id}/runs')
    def runs(pd_id: int, version: str, request: Request):
        identity(request)
        with transaction() as c:
            return [dict(r) for r in c.execute(
                'SELECT experiment_id,created_at FROM component_experiments WHERE pd_id=? AND version=? ORDER BY created_at DESC',
                (pd_id, version)).fetchall()]

    @router.post('/api/onet-review/components/{pd_id}/start')
    async def start(pd_id: int, request: Request):
        actor = identity(request)
        payload = await body(request)
        def persist():
            with transaction() as c:
                return experiments.start(c, pd_id, payload.get('version'), source(pd_id),
                                         payload.get('ranges'), payload.get('source_hash'), actor)
        return await run_in_threadpool(persist)

    @router.get('/api/onet-review/components/{eid}/status')
    def status(eid: str, request: Request):
        identity(request)
        with transaction() as c:
            return experiments.status(c, eid)

    @router.post('/api/onet-review/components/{eid}/step')
    def step(eid: str, request: Request, compact: bool = False):
        identity(request)
        try:
            return experiments.step(connect, eid, os.environ.get('TYPESAFE_API_KEY', ''), compact=compact)
        except ReviewError as e:
            raise HTTPException(e.status, str(e)) from None
        except Exception:
            raise HTTPException(503, 'Scoring could not be confirmed. Reopen the experiment to check progress; uncertain calls are not repeated.') from None

    @router.post('/api/onet-review/components/{rid}/save')
    async def save(rid: str, request: Request):
        actor = identity(request)
        payload = await body(request)
        def persist():
            with transaction() as c:
                ec = experiments.ExperimentConnection(c)
                r = workflow.review(ec, rid)
                import json
                snapshot = json.loads(r['source_json'])
                if digest(source(r['pd_id'])) != snapshot['parent_source_hash']:
                    raise ReviewError('The PD has changed. This experiment remains available; start a new experiment for the current PD.', 409)
                workflow.save(ec, rid, actor, payload)
                return workflow.status(ec, rid)
        return await run_in_threadpool(persist)

    return router
