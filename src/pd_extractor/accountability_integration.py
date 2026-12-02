"""Offline rehearsal: both review screens use a local copy of the saved database."""
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from fastapi import Request, HTTPException
from fastapi.responses import HTMLResponse
from . import accountability_shared as shared, work_item_review as reviews, work_item_catalogue
from .onet_review import ReviewError, digest


def install(app, data, database):
    def connect():
        c=sqlite3.connect(database,timeout=30);c.row_factory=sqlite3.Row;return c
    @contextmanager
    def transaction():
        c=connect()
        try:
            c.execute('BEGIN IMMEDIATE');yield c;c.commit()
        except ReviewError as e:
            c.rollback();raise HTTPException(e.status,str(e)) from None
        except Exception:
            c.rollback();raise
        finally:c.close()
    def source(c,pd_id):
        role=app.state.engine.role(pd_id)
        evidence=[{'source_id':a['id'],'text':a['text']} for a in role['accountabilities']]
        saved=c.execute('SELECT source_json FROM work_item_reviews WHERE pd_id=? ORDER BY updated_at DESC LIMIT 1',(pd_id,)).fetchone()
        if saved:
            old=json.loads(saved['source_json'])
            if old['evidence']==evidence:return old
        return {'title':role['title'],'pd_number':role['number'],'evidence':evidence,'excluded':role.get('excluded_accountabilities',[]),'raw_hash':digest(evidence)}
    def version(c):return c.execute('SELECT version FROM work_item_catalogues').fetchone()['version']
    @app.get('/api/shared/{pd_id}')
    def load(pd_id:int):
        with transaction() as c:return shared.load(c,pd_id,version(c),source(c,pd_id))
    @app.post('/api/shared/{pd_id}/{action}')
    async def persist(pd_id:int,action:str,request:Request):
        raw=await request.body()
        if len(raw)>1000000:raise HTTPException(413,'Save is too large')
        p=json.loads(raw)
        with transaction() as c:
            if action=='preview':return shared.preview(c,pd_id,version(c),source(c,pd_id),p)
            if action=='apply':return shared.apply(c,pd_id,version(c),source(c,pd_id),'local-integration-reviewer',p)
            raise HTTPException(404,'Unknown action')
    @app.get('/work-item-review',response_class=HTMLResponse)
    def current_screen():
        text=Path(__file__).with_name('templates').joinpath('work_item_review.html').read_text(encoding='utf8')
        return text.replace('<header>','<p style="background:#fff4d6;padding:12px">ISOLATED DATABASE COPY — no Supabase writes. <a href="/">New accountability screen</a></p><header>',1)
    @app.get('/api/onet-review/roles')
    def roles():return {'roles':[{'id':r['id'],'role_title':r['title'],'position_description_no':r['number']} for r in data['roles']]}
    @app.get('/api/onet-review/work-items/catalogues')
    def catalogues():
        with transaction() as c:return [dict(r) for r in c.execute('SELECT version,created_at FROM work_item_catalogues')]
    @app.get('/api/onet-review/work-items/{key}/{action}')
    def current_read(key:str,action:str,q:str=''):
        with transaction() as c:
            if action=='status':return reviews.status(c,key)
            if action=='usage':return reviews.usage(c,key)
            if action=='search':return work_item_catalogue.search(c,key,q[:200])
            raise HTTPException(404,'Not available in this rehearsal')
    @app.post('/api/onet-review/work-items/{key}/{action}')
    async def current_write(key:str,action:str,request:Request):
        p=await request.json()
        with transaction() as c:
            if action=='save':
                r=reviews.review(c,key)
                if digest(source(c,r['pd_id']))!=r['source_hash']:raise ReviewError('PD evidence changed; reopen before saving.',409)
                return reviews.save(c,key,'local-integration-reviewer',p)
            if action=='catalogue':return work_item_catalogue.change(c,key,'local-integration-reviewer',p)
            if action=='start':
                s=shared.load(c,int(key),p['version'],source(c,int(key)))
                if not c.execute('SELECT review_id FROM work_item_reviews WHERE review_id=?',(s['review_id'],)).fetchone():
                    raise ReviewError('Save this role from the new screen first, or choose Load saved roles.',409)
                return reviews.status(c,s['review_id'])
            raise HTTPException(409,'Paid scoring and pilot imports are disabled in the integration rehearsal.')
