from pathlib import Path
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool
from . import bulk_assignments as bulk


def make_router(identity,transaction,source,body):
    router=APIRouter()

    @router.get('/activity-bulk-edit',response_class=HTMLResponse)
    def page(request:Request):
        identity(request)
        return Path(__file__).with_name('templates').joinpath('activity_bulk_edit.html').read_text(encoding='utf8')

    @router.get('/api/onet-review/bulk/roles')
    def roles(request:Request):
        identity(request)
        with transaction() as c: return bulk.listing(c)

    @router.get('/api/onet-review/bulk/history')
    def history(request:Request):
        identity(request)
        with transaction() as c: return bulk.history(c)

    @router.post('/api/onet-review/bulk/preview')
    async def preview(request:Request):
        identity(request); payload=await body(request)
        def run():
            with transaction() as c: return bulk.preview(c,payload,source)
        return await run_in_threadpool(run)

    @router.post('/api/onet-review/bulk/apply')
    async def apply(request:Request):
        actor=identity(request); payload=await body(request)
        def run():
            with transaction() as c: return bulk.apply(c,payload,actor,source)
        return await run_in_threadpool(run)

    return router
