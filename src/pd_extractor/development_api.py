"""Development prototype routes; paid execution is admin-only by default."""
import json
import os
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from . import development as d
from .development_store import Store, load_source, REMOVAL_REASONS
from .database import connect_database
from .jev_scoring import evaluate

PUBLIC_PATHS = {'/development', '/api/development/options', '/api/development/run', '/api/development/start', '/api/development/step', '/api/development/select'}
WRITE_PATHS = {'/api/development/start', '/api/development/step', '/api/development/select', '/api/development/settings'}
PLAN_PATHS = {'/api/development/plan/' + action for action in ['start', 'read', 'decision', 'finish']}
PUBLIC_PATHS.update(PLAN_PATHS)
WRITE_PATHS.update(PLAN_PATHS)
PUBLIC_PATHS.update({'/activity-picker', '/api/activity-picker/prepare'})
WRITE_PATHS.add('/api/activity-picker/prepare')


def is_development_write(request):
    return request.method == 'POST' and request.url.path in WRITE_PATHS


def advance(store, run, jev_call=evaluate, generator=d.call_openai, assessment_only=False):
    """One durable, bounded provider request per call. Failed calls never auto-retry."""
    settings = run['settings']
    payloads = d.assessment_payloads(run['source'], run['jev_model'])
    step = run['step']
    if run.get('error') or run.get('result'):
        return run
    if assessment_only and step >= len(payloads):
        run['assessment'] = d.select_indicators(run['source'], run['answers'], settings['thresholds'])
        store.save(run)
        return run
    if step < len(payloads):
        if not os.environ.get('TYPESAFE_API_KEY'):
            raise d.DevelopmentError('Jev API key is not configured.')
        request = payloads[step]
    else:
        run['assessment'] = d.select_indicators(run['source'], run['answers'], settings['thresholds'])
        data = d.generation_input(run['source'], run['assessment'], settings['context'])
        if not os.environ.get('OPENAI_API_KEY'):
            store.save(run)
            raise d.DevelopmentError('Indicator assessment is saved. Configure OPENAI_API_KEY to generate activities.')
        request = {'instructions': d.GENERATION_PROMPT if step == len(payloads) else d.COMPARISON_PROMPT,
                   'data': data if step == len(payloads) else {**data, 'candidates': run['candidates']},
                   'schema': d.CANDIDATE_SCHEMA if step == len(payloads) else d.COMPARISON_SCHEMA,
                   'model': run['generation_model']}
    claimed = store.claim(run['id'], step, request)
    if not claimed:
        previous = next(c for c in store.calls(run['id']) if c['step'] == step)
        if previous['status'] != 'complete':
            raise d.DevelopmentError('This step is already running or needs administrator review. It will not be charged again automatically.')
        record = json.loads(previous['payload'])
        raw, parsed = record['raw'], record['parsed']
    else:
        try:
            if step < len(payloads):
                raw = jev_call(os.environ['TYPESAFE_API_KEY'], request)
                parsed = d.validate_choices(request, raw)
            else:
                parsed, raw = generator(request['instructions'], request['data'], request['schema'], model=request['model'])
            # Store the response before applying deterministic transformations, for recovery.
            store.finish(run['id'], step, {'request': request, 'raw': raw, 'parsed': parsed})
        except Exception as error:
            message = str(error) if isinstance(error, d.DevelopmentError) else 'Provider step failed; administrator review required. No automatic retry.'
            store.finish(run['id'], step, {'request': request, 'error': message}, 'failed')
            run['error'] = message; store.save(run)
            raise d.DevelopmentError(message) from None
    try:
        if step < len(payloads):
            run['answers'].update(parsed)
            if step + 1 == len(payloads):
                run['assessment'] = d.select_indicators(run['source'], run['answers'], settings['thresholds'])
        elif step == len(payloads):
            run['candidates'] = d.validate_candidates(parsed, run['source'], run['assessment']['selected_ids'])
        else:
            run['result'] = d.rank_candidates(run['candidates'], parsed, run['assessment'])
        run['step'] += 1
        store.save(run)
    except d.DevelopmentError as error:
        run['error'] = str(error); store.save(run)
        raise
    return run


def make_router(settings, live_connect):
    router = APIRouter()
    storage = None

    def store():
        nonlocal storage
        if storage is None:
            url = os.environ.get('PD_DEVELOPMENT_DATABASE_URL') or (os.environ.get('PD_ACTIVITY_REVIEW_DATABASE_URL') if os.environ.get('PD_CATALOGUE_ADMIN_DATABASE_URL') else None)
            local_override = settings.environment in {'development', 'test'} and settings.host in {'127.0.0.1', 'localhost', '::1'} and os.environ.get('PD_DEVELOPMENT_SQLITE')
            if settings.database_url and not url and not local_override:
                raise HTTPException(503, 'Development storage is not configured. Apply the migration and set PD_DEVELOPMENT_DATABASE_URL.')
            storage = Store(os.environ.get('PD_DEVELOPMENT_SQLITE', str(settings.database_path.parent / 'development.sqlite3')), url)
        return storage

    def admin(request):
        return bool(getattr(request.state, 'onet_reviewer', None) or getattr(request.state, 'admin_actor', None) or
                    (settings.environment in {'development', 'test'} and settings.host in {'127.0.0.1', 'localhost', '::1'}))

    def require_admin(request):
        if not admin(request):
            raise HTTPException(401, 'Administrator sign-in required.')

    def require_execution(request):
        if not admin(request) and os.environ.get('PD_DEVELOPMENT_PUBLIC_GENERATION') != '1':
            raise HTTPException(503, 'New suggestions are not available yet. Please try again later; previously prepared suggestions remain available.')

    def source(role_id, capability, level, reference):
        url = os.environ.get('PD_ACTIVITY_REVIEW_DATABASE_URL')
        review = connect_database(settings.database_path, url, read_only=True)
        live = None
        try:
            live = live_connect(settings)
            return load_source(live, review, role_id, capability, level, reference)
        finally:
            if live is not None:
                live.close()
            review.close()

    def serialise(run, private=False):
        if not run:
            raise HTTPException(404, 'Development assessment not found.')
        if run.get('assessment') and not run.get('candidates'):
            run = {**run, 'assessment': d.select_indicators(run['source'], run['answers'], run['settings']['thresholds'])}
        total = len(d.assessment_payloads(run['source'], run['jev_model']))
        result = {'id': run['id'], 'role': run['source']['role']['role_title'], 'capability': run['source']['capability'],
            'level': run['source']['level'], 'step': run['step'], 'assessment_steps': total, 'total_steps': total + 2,
            'error': run.get('error'), 'assessment_complete': bool(run.get('assessment')),
            'sufficient': run.get('assessment', {}).get('sufficient'), 'options': run.get('result', {}).get('options', []),
            'settings_version': run['settings']['version']}
        result['selected_indicators'] = [{'id': r['id'], 'text': r['text']} for r in run.get('assessment', {}).get('rows', []) if r.get('selected')]
        if private:
            result.update({'source': run['source'], 'assessment': run.get('assessment'), 'candidates': run.get('candidates'),
                'evaluation': run.get('result', {}).get('evaluation'), 'settings': run['settings'],
                'candidate_scores': run.get('result', {}).get('scores', {}),
                'selection_counts': store().selection_counts(run['id']), 'review_counts': store().review_counts(run['id'])})
        return result

    @router.get('/development', response_class=HTMLResponse)
    def development_page():
        return Path(__file__).with_name('templates').joinpath('development.html').read_text(encoding='utf-8')

    @router.get('/admin/development', response_class=HTMLResponse)
    def admin_page(request: Request):
        require_admin(request)
        return Path(__file__).with_name('templates').joinpath('development_admin.html').read_text(encoding='utf-8')

    @router.get('/api/development/options')
    def options(request: Request):
        reference = d.defaults()
        ready = bool(os.environ.get('TYPESAFE_API_KEY') and os.environ.get('OPENAI_API_KEY'))
        return {'capabilities': list(reference['summaries']), 'summaries': reference['summaries'], 'levels': d.LEVELS, 'removal_reasons': REMOVAL_REASONS,
            'can_generate': ready and (admin(request) or os.environ.get('PD_DEVELOPMENT_PUBLIC_GENERATION') == '1')}

    @router.get('/api/development/settings')
    def get_settings(request: Request):
        require_admin(request)
        return {**store().settings(), 'providers': {'jev': bool(os.environ.get('TYPESAFE_API_KEY')), 'openai': bool(os.environ.get('OPENAI_API_KEY'))},
            'generation_model': os.environ.get('PD_DEVELOPMENT_MODEL', 'gpt-6-astra')}

    @router.post('/api/development/settings')
    async def save_settings(request: Request):
        require_admin(request)
        body = await request.json()
        try:
            return store().save_settings(body, body['version'])
        except (d.DevelopmentError, KeyError, TypeError) as e:
            raise HTTPException(409, str(e) if isinstance(e, d.DevelopmentError) else 'Invalid settings.') from None

    @router.get('/api/development/roles')
    def roles(request: Request):
        require_admin(request)
        c = live_connect(settings)
        try:
            return {'roles': [dict(r) for r in c.execute("SELECT role_id,role_title,position_description_no FROM position_descriptions WHERE record_status='active' AND role_id IS NOT NULL ORDER BY role_title")]}
        finally:
            c.close()

    @router.get('/api/development/runs')
    def runs(request: Request):
        require_admin(request)
        return {'runs': [serialise(r) for r in store().list_runs()]}

    @router.get('/api/development/run')
    def get_run(request: Request, id: str):
        return serialise(store().get(id), admin(request))

    @router.post('/api/development/start')
    async def start(request: Request):
        body = await request.json()
        try:
            reference = store().settings()
            src = source(str(body['role_id']), str(body['capability']), str(body['level']), reference)
            jev_model = os.environ.get('PD_DEVELOPMENT_JEV_MODEL', 'jev-latest')
            generation_model = os.environ.get('PD_DEVELOPMENT_MODEL', 'gpt-6-astra')
            input_hash = d.fingerprint({'source': src, 'rubric': d.CONNECTIONS, 'model': jev_model, 'version': d.VERSION})
            run_id = d.fingerprint({'input': input_hash, 'settings': reference, 'model': generation_model, 'version': d.VERSION, 'selection': 'total-hits-with-ties-v1'})
            existing = store().get(run_id)
            if existing:
                return serialise(existing, admin(request))
            require_execution(request)
            run = {'id': run_id, 'source': src, 'settings': reference, 'input_hash': input_hash,
                'jev_model': jev_model, 'generation_model': generation_model, 'answers': {}, 'step': 0}
            # Threshold/context edits reuse the same completed activity classifications.
            for previous in store().list_runs():
                if previous['input_hash'] == input_hash and previous.get('assessment'):
                    run['answers'] = previous['answers']
                    run['assessment'] = d.select_indicators(src, run['answers'], reference['thresholds'])
                    run['step'] = len(d.assessment_payloads(src, jev_model))
                    break
            return serialise(store().create(run), admin(request))
        except (KeyError, TypeError):
            raise HTTPException(400, 'Choose a starting role, capability and target level.') from None
        except d.DevelopmentError as e:
            raise HTTPException(422, str(e)) from None

    @router.post('/api/development/step')
    async def step(request: Request):
        require_execution(request)
        body = await request.json()
        run = store().get(str(body.get('id', '')))
        if not run:
            raise HTTPException(404, 'Assessment not found.')
        if run['settings']['version'] != store().settings()['version']:
            raise HTTPException(409, 'Settings have changed. Start a new assessment; completed classifications can be reused.')
        current = source(run['source']['role']['role_id'], run['source']['capability'], run['source']['level'], store().settings())
        if d.fingerprint(current) != d.fingerprint(run['source']):
            raise HTTPException(409, 'Role inputs have changed. Start a new assessment.')
        try:
            # Blocking provider work runs off the ASGI event loop.
            from starlette.concurrency import run_in_threadpool
            result = await run_in_threadpool(advance, store(), run, assessment_only=bool(body.get('assessment_only')))
            return serialise(result, admin(request))
        except d.DevelopmentError as e:
            raise HTTPException(422, str(e)) from None

    @router.post('/api/development/select')
    async def select(request: Request):
        body = await request.json()
        try:
            selection = str(uuid.UUID(body['selection_id']))
            store().choose(selection, str(body['id']), str(body['candidate_id']))
            return {'saved': True}
        except (KeyError, ValueError) as e:
            raise HTTPException(400, str(e) if isinstance(e, d.DevelopmentError) else 'Invalid selection.') from None

    @router.post('/api/development/plan/{action}')
    async def plan_action(action: str, request: Request):
        if action not in {'start', 'read', 'decision', 'finish'}:
            raise HTTPException(404, 'Unknown plan action.')
        body = await request.json()
        try:
            plan_id = str(uuid.UUID(body['plan_id']))
            if action == 'start':
                return store().start_plan(plan_id, body['run_ids'])
            if action == 'read':
                plan = store().plan(plan_id)
                if not plan:
                    raise HTTPException(404, 'Draft plan not found.')
                return plan
            version = body['version']
            if type(version) is not int or version < 1:
                raise ValueError('Invalid version')
            if action == 'finish':
                return store().finish_plan(plan_id, version)
            return store().decide(plan_id, body['run_id'], body['candidate_id'], body['decision'], body.get('reasons', []), version)
        except (KeyError, ValueError, TypeError) as e:
            raise HTTPException(409 if isinstance(e, d.DevelopmentError) else 400,
                str(e) if isinstance(e, d.DevelopmentError) else 'Invalid plan request.') from None

    return router
