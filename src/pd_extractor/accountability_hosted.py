"""Authenticated second screen with durable scoring and additive shared saves."""
import json
import re
import threading
import time
from concurrent.futures import Future
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from fastapi import Request, HTTPException
from fastapi.responses import Response
from .accountability_prototype import Engine, create_app, provider, encode
from . import accountability_shared as shared, work_item_review as reviews
from .onet_review import ReviewError
from .onet_review_api import cloud_connector, live_connector
from .onet_jev_workflow import role_source

class LiveData(dict):
    """Only O*NET occupation definitions are static; user data is read live."""
    def __init__(self,connect,live):
        self.connect,self.live=connect,live
        occupations=json.loads((Path(__file__).resolve().parents[2]/'data/work-items/accountability-occupations.json').read_text(encoding='utf8'))
        super().__init__(occupations=occupations)

    def __getitem__(self,key):
        if key=='as_of':return datetime.now(timezone.utc).isoformat()
        if key=='roles':
            c=self.live()
            try:
                return [dict(id=r['id'],title=r['role_title'],number=r['position_description_no']) for r in c.execute("SELECT id,role_title,position_description_no FROM position_descriptions WHERE record_status!='withdrawn' AND role_id IS NOT NULL ORDER BY role_title").fetchall()]
            finally:c.close()
        if key in {'catalogue','reference_roles'}:
            c=self.connect()
            try:
                version=catalogue_version(c)
                if key=='catalogue':return reviews.catalogue(c,version)['items']
                rows=c.execute('SELECT * FROM work_item_reviews WHERE version=? AND revision>0 ORDER BY updated_at DESC',(version,)).fetchall()
                result=[];seen=set()
                for r in rows:
                    if r['pd_id'] in seen:continue
                    seen.add(r['pd_id'])
                    if r['state']!='complete':continue
                    s=json.loads(r['source_json'])
                    result.append(dict(id=r['review_id'],pd_id=r['pd_id'],revision=r['revision'],title=s['title'],number=s['pd_number'],selected=json.loads(r['selections_json']),source=s,updated_at=r['updated_at']))
                return result
            finally:c.close()
        return super().__getitem__(key)

    def get(self,key,default=None):
        try:return self[key]
        except KeyError:return default

def catalogue_version(c):
    rows=c.execute('SELECT version FROM work_item_catalogues').fetchall()
    if len(rows)!=1:raise ReviewError('Select a single active catalogue before using this screen.',409)
    return rows[0]['version']

class RunConnection:
    def __init__(self,c):self.c=c
    def execute(self,sql,args=()):
        return self.c.execute(self.translate(sql),args)
    def executemany(self,sql,args):
        return self.c.executemany(self.translate(sql),args)
    @staticmethod
    def translate(sql):
        sql=re.sub(r'\bruns\b','accountability_runs',sql)
        sql=re.sub(r'\bjobs\b','accountability_jobs',sql).replace('ORDER BY rowid','ORDER BY ordinal')
        sql=sql.replace("json_extract(payload,'$.parent')", "(payload::jsonb->>'parent')")
        sql=sql.replace("json_extract(payload,'$.threshold')", "(payload::jsonb->>'threshold')::integer")
        return sql

class HostedEngine(Engine):
    scoring_workers = 40
    def __init__(self,data,connect,live,call=provider):
        self.data,self.connect,self.live,self.call=data,connect,live,call
        self.lock=threading.RLock();self.active=set();self.leases={}
        self.waiting_groups = {}
        self.group_lock = threading.Lock()

    @contextmanager
    def db(self,read_only=False):
        c=self.connect()
        try:
            # Atomic job claiming and budget reservations across workers/processes.
            if not read_only:c.execute("SELECT pg_advisory_xact_lock(hashtext('accountability-job-storage'))")
            yield RunConnection(c)
            c.commit()
        except Exception:c.rollback();raise
        finally:c.close()

    def work_lock(self):
        # PostgreSQL transactions serialize writes. A Python lock here starves
        # workers waiting to persist completed responses while another loops.
        return nullcontext()

    @staticmethod
    def pipeline(c):
        return c.pipeline() if hasattr(c,'pipeline') else c._connection.pipeline()

    def claim_job(self,rid,max_jobs=None,cost_ceiling=None):
        # Coalesce workers already waiting for work. Each committed reservation
        # has a waiting worker, and each worker still makes one provider call.
        key = ('claim', rid, max_jobs, cost_ceiling)
        return self.group_operation(key, None, lambda entries: self.claim_group(rid,max_jobs,cost_ceiling,len(entries)))

    def group_operation(self, key, entry, operation):
        ticket = Future()
        with self.group_lock:
            group = self.waiting_groups.setdefault(key, [])
            group.append((ticket, entry))
            leader = len(group) == 1
        if leader:
            time.sleep(.035)
            with self.group_lock:
                self.waiting_groups.pop(key)
            try:
                rows = operation([value for _, value in group])
                for index, (waiter, _) in enumerate(group):
                    waiter.set_result(rows[index] if index < len(rows) else None)
            except Exception as exc:
                for waiter, _ in group:
                    waiter.set_exception(exc)
        return ticket.result()

    def claim_group(self,rid,max_jobs,cost_ceiling,size):
        c=self.connect()
        try:
            # The first statement locks this run. The following statement gets
            # a fresh READ COMMITTED snapshot AFTER the lock is acquired, so
            # concurrent claims cannot exceed the remaining budget or call cap.
            with self.pipeline(c):
                c.execute('SELECT id FROM accountability_runs WHERE id=? FOR UPDATE',(rid,))
                cursor=c.execute("""WITH limits AS (
                    SELECT r.id, LEAST(r.budget,COALESCE(?::double precision,r.budget)) -
                      SUM(j.cost + CASE WHEN j.state IN ('running','uncertain') THEN j.reserved ELSE 0 END) AS allowance,
                      COALESCE(?::integer - COUNT(*) FILTER (WHERE j.started >=
                        (r.payload::jsonb->>'started_at')::double precision), ?::integer) AS slots
                    FROM accountability_runs r JOIN accountability_jobs j ON j.run_id=r.id
                    WHERE r.id=? AND r.state='running' GROUP BY r.id),
                    pending AS (SELECT id, ordinal, reserved FROM accountability_jobs
                        WHERE run_id=? AND state='pending' ORDER BY ordinal LIMIT ?),
                    candidate AS (SELECT id, SUM(reserved) OVER (ORDER BY ordinal) AS needed,
                        ROW_NUMBER() OVER (ORDER BY ordinal) AS position FROM pending)
                    UPDATE accountability_jobs SET state='running',started=?
                    WHERE id IN (SELECT candidate.id FROM candidate,limits
                        WHERE needed <= allowance AND position <= slots) RETURNING *""",
                    (cost_ceiling,max_jobs,size,rid,rid,size,time.time()))
                c.commit()
            return cursor.fetchall()
        except Exception:c.rollback();raise
        finally:c.close()

    def store_result(self,rid,jid,state,amount,usage,result,error,elapsed):
        row = (state,amount,encode(usage) if usage else None,encode(result) if state=='complete' else None,error,elapsed,jid)
        self.group_operation(('save',rid), row, lambda entries: self.store_group(rid,entries))

    def store_group(self,rid,rows):
        c=self.connect()
        try:
            # This worker owns jid under the run lease. Saving its response
            # does not need the global queue lock or block unrelated results.
            with self.pipeline(c):
                for row in rows:
                    c.execute('UPDATE accountability_jobs SET state=?,cost=?,usage=?,result=?,error=?,elapsed=? WHERE id=?',row)
                if any(row[0]!='complete' for row in rows):c.execute("UPDATE accountability_runs SET state='error' WHERE id=?",(rid,))
                c.commit()
            return []
        except Exception:c.rollback();raise
        finally:c.close()

    def role(self,rid):
        c=self.live()
        try:pd,raw=role_source(c,int(rid))
        finally:c.close()
        original={'id':pd['id'],'title':pd['role_title'],'number':pd['position_description_no'],'purpose':raw['purpose'],
                  'accountabilities':[{'id':a['source_id'],'text':a['text']} for a in raw['accountabilities'] if a['text'].strip()]}
        # Reuse the prototype's exact exclusions, including primary purpose.
        holder=object.__new__(Engine);holder.data={'roles':[original]}
        role=Engine.role(holder,rid)
        # The existing save workflow retains purpose whitespace verbatim.
        for item in role['accountabilities']:
            if item['id']=='PURPOSE':item['text']=raw['purpose']
        return role

    def start(self,rid,**limits):
        with self.lock:
            if rid in self.active:return self.status(rid)
            lease=self.connect()
            acquired=lease.execute('SELECT pg_try_advisory_xact_lock(hashtext(?)) AS acquired',('accountability-run:'+rid,)).fetchone()['acquired']
            if not acquired:
                lease.close();return self.status(rid)
            self.leases[rid]=lease
            try:
                with self.db() as c:
                    c.execute("UPDATE jobs SET state='uncertain',error='Previous worker stopped. Billing is unknown; no automatic retry.' WHERE run_id=? AND state='running'",(rid,))
                return super().start(rid,**limits)
            except Exception:
                self.active.discard(rid)
                self.leases.pop(rid).close();raise

    def status(self,rid):
        result=super().status(rid)
        if (result['state']=='running' or result['counts']['running']) and rid not in self.active:
            lease=self.connect()
            try:
                acquired=lease.execute('SELECT pg_try_advisory_xact_lock(hashtext(?)) AS acquired',('accountability-run:'+rid,)).fetchone()['acquired']
                if acquired:
                    with self.db() as c:
                        c.execute("UPDATE jobs SET state='uncertain',error='Worker stopped during request; no automatic retry.' WHERE run_id=? AND state='running'",(rid,))
                        c.execute("UPDATE runs SET state='paused' WHERE id=? AND state='running'",(rid,))
                    result=super().status(rid)
            finally:lease.close()
        return result

    def work(self,rid,*limits):
        try:super().work(rid,*limits)
        finally:
            with self.lock:
                self.active.discard(rid)
                lease=self.leases.pop(rid,None)
                if lease:lease.close()

def build_app(connect=cloud_connector,live=live_connector):
    from .accountability_connections import ConnectionPool
    connect=ConnectionPool(connect)
    live=ConnectionPool(live,maximum=4)
    data=LiveData(connect,live);engine=HostedEngine(data,connect,live)
    app=create_app(data,None,hosted_engine=engine)

    @contextmanager
    def transaction():
        c=connect()
        try:yield c;c.commit()
        except ReviewError as e:
            c.rollback();raise HTTPException(e.status,str(e)) from None
        except Exception:c.rollback();raise
        finally:c.close()

    def source(pd_id):
        from .work_item_api import live_source
        return live_source(live,pd_id)

    @app.get('/api/shared/{pd_id}')
    def load(pd_id:int):
        with transaction() as c:return shared.load(c,pd_id,catalogue_version(c),source(pd_id))

    @app.post('/api/shared/{pd_id}/{action}')
    async def persist(pd_id:int,action:str,request:Request):
        from starlette.concurrency import run_in_threadpool
        raw=await request.body()
        if len(raw)>1000000:raise HTTPException(413,'Save is too large')
        try:p=json.loads(raw)
        except ValueError:raise HTTPException(400,'Invalid JSON') from None
        if not isinstance(p,dict):raise HTTPException(400,'Expected an object')
        def save():
            with transaction() as c:
                args=(c,pd_id,catalogue_version(c),source(pd_id))
                if action=='preview':return shared.preview(*args,p)
                if action=='apply':return shared.apply(*args,request.state.onet_reviewer,p)
                raise HTTPException(404,'Unknown action')
        return await run_in_threadpool(save)

    @app.get('/shared.js')
    def script():
        text=Path(__file__).with_name('templates').joinpath('accountability_shared.js').read_text(encoding='utf8')
        replacements={
          'Shared save rehearsal — isolated database copy':'Save to shared assignments',
          'This screen and the current screen below share a local copy. Supabase is unchanged. Paid scoring is disabled here.':'Both screens use the same saved assignments and catalogue. Review changes before saving.',
          'Open current screen on this copy':'Open current assignment screen',
          'Preview save to copy':'Preview save',
          'Save reviewed changes to copy':'Save reviewed changes',
          'Trial choices imported into this isolated browser copy. Supabase is unchanged.':'Trial choices imported. Preview and save when ready; saved assignments are unchanged.',
          'on this copy':'across both screens',
          'Saved to the isolated copy as ':'Saved to shared assignments as ',
        }
        for a,b in replacements.items():text=text.replace(a,b)
        return Response(text,media_type='application/javascript',headers={'Cache-Control':'no-store'})
    return app
