"""Small versioned store, usable locally and through the restricted cloud review account."""
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .database import connect_database
from .development import canonical, defaults, DevelopmentError, validate_settings

DDL = [
    'CREATE TABLE IF NOT EXISTS development_settings (version INTEGER PRIMARY KEY, payload TEXT NOT NULL, created_at TEXT NOT NULL)',
    'CREATE TABLE IF NOT EXISTS development_runs (id TEXT PRIMARY KEY, payload TEXT NOT NULL, created_at TEXT NOT NULL)',
    'CREATE TABLE IF NOT EXISTS development_calls (run_id TEXT NOT NULL, step INTEGER NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(run_id,step))',
    'CREATE TABLE IF NOT EXISTS development_selections (selection_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, candidate_id TEXT NOT NULL)',
    'CREATE TABLE IF NOT EXISTS development_plans (id TEXT PRIMARY KEY, payload TEXT NOT NULL, version INTEGER NOT NULL, updated_at TEXT NOT NULL)'
]

REMOVAL_REASONS = {
    'not_relevant': 'Not relevant to my role',
    'outside_scope': 'Outside my responsibilities or authority',
    'not_practical': 'Not practical with available time, resources or access',
    'too_basic': 'Too basic / not enough stretch',
    'unclear': 'Unclear what I would do',
    'capability_fit': 'Does not develop the selected capability',
    'not_priority': 'Not a priority right now',
    'too_many': 'Too many activities in my plan',
}


def now():
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path, url=None):
        self.path, self.url = Path(path), url
        if not url:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.connect() as c:
                for sql in DDL:
                    c.execute(sql)

    @contextmanager
    def connect(self):
        c = connect_database(self.path, self.url)
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    def settings(self):
        with self.connect() as c:
            row = c.execute('SELECT payload FROM development_settings ORDER BY version DESC LIMIT 1').fetchone()
            if not row:
                initial = defaults()
                c.execute('INSERT INTO development_settings(version,payload,created_at) VALUES(?,?,?) ON CONFLICT(version) DO NOTHING',
                          (initial['version'], canonical(initial), now()))
                row = c.execute('SELECT payload FROM development_settings ORDER BY version DESC LIMIT 1').fetchone()
        return json.loads(row['payload'])

    def save_settings(self, payload, expected_version):
        current = self.settings()
        if current['version'] != expected_version:
            raise DevelopmentError('Settings changed. Reload before saving.')
        updated = {**current, 'context': payload['context'], 'thresholds': payload['thresholds'], 'version': current['version'] + 1}
        validate_settings(updated)
        with self.connect() as c:
            inserted = c.execute('INSERT INTO development_settings(version,payload,created_at) VALUES(?,?,?) ON CONFLICT(version) DO NOTHING RETURNING version',
                (updated['version'], canonical(updated), now())).fetchone()
            if not inserted:
                raise DevelopmentError('Settings changed. Reload before saving.')
        return updated

    def get(self, run_id):
        if str(run_id).startswith("picker:"):
            return None
        with self.connect() as c:
            row = c.execute('SELECT payload FROM development_runs WHERE id=?', (run_id,)).fetchone()
        return json.loads(row['payload']) if row else None

    def create(self, run):
        with self.connect() as c:
            c.execute('INSERT INTO development_runs(id,payload,created_at) VALUES(?,?,?) ON CONFLICT(id) DO NOTHING',
                      (run['id'], canonical(run), now()))
        return self.get(run['id'])

    def save(self, run):
        with self.connect() as c:
            c.execute('UPDATE development_runs SET payload=? WHERE id=?', (canonical(run), run['id']))

    def claim(self, run_id, step, request):
        with self.connect() as c:
            row = c.execute('INSERT INTO development_calls(run_id,step,status,payload) VALUES(?,?,?,?) ON CONFLICT(run_id,step) DO NOTHING RETURNING step',
                (run_id, step, 'running', canonical({'request': request}))).fetchone()
        return row is not None

    def finish(self, run_id, step, payload, status='complete'):
        with self.connect() as c:
            c.execute('UPDATE development_calls SET status=?,payload=? WHERE run_id=? AND step=?',
                      (status, canonical(payload), run_id, step))

    def calls(self, run_id):
        with self.connect() as c:
            return [dict(r) for r in c.execute('SELECT step,status,payload FROM development_calls WHERE run_id=? ORDER BY step', (run_id,))]

    def list_runs(self):
        with self.connect() as c:
            return [json.loads(r['payload']) for r in c.execute("SELECT payload FROM development_runs WHERE id NOT LIKE ? ORDER BY created_at DESC LIMIT 100", ("picker:%",))]

    def choose(self, selection_id, run_id, candidate_id):
        run = self.get(run_id)
        if not run or candidate_id not in {o['id'] for o in run.get('result', {}).get('options', [])}:
            raise DevelopmentError('Choose one of the two available activities.')
        with self.connect() as c:
            c.execute('INSERT INTO development_selections(selection_id,run_id,candidate_id) VALUES(?,?,?) ON CONFLICT(selection_id) DO UPDATE SET candidate_id=excluded.candidate_id WHERE development_selections.run_id=excluded.run_id',
                (selection_id, run_id, candidate_id))

    def selection_counts(self, run_id):
        with self.connect() as c:
            return {r['candidate_id']: r['count'] for r in c.execute(
                'SELECT candidate_id,COUNT(*) AS count FROM development_selections WHERE run_id=? GROUP BY candidate_id', (run_id,))}

    def plan(self, plan_id):
        with self.connect() as c:
            row = c.execute('SELECT payload FROM development_plans WHERE id=?', (plan_id,)).fetchone()
        return json.loads(row['payload']) if row else None

    def start_plan(self, plan_id, run_ids):
        if not isinstance(run_ids, list) or not 1 <= len(run_ids) <= 3 or len(set(run_ids)) != len(run_ids):
            raise DevelopmentError('Choose one to three distinct capabilities.')
        runs = [self.get(run_id) for run_id in run_ids]
        if any(not r or len(r.get('result', {}).get('options', [])) != 2 for r in runs):
            raise DevelopmentError('Each capability needs two ready activity suggestions.')
        if len({r['source']['role']['role_id'] for r in runs}) != 1 or len({r['source']['capability'] for r in runs}) != len(runs):
            raise DevelopmentError('A plan must use one starting role and distinct capabilities.')
        payload = {'id': plan_id, 'run_ids': run_ids, 'version': 1, 'finished_at': None,
            'items': [{'run_id': r['id'], 'candidate_id': o['id'], 'decision': 'pending', 'reasons': []}
                      for r in runs for o in r['result']['options']]}
        with self.connect() as c:
            c.execute('INSERT INTO development_plans(id,payload,version,updated_at) VALUES(?,?,?,?) ON CONFLICT(id) DO NOTHING',
                      (plan_id, canonical(payload), 1, now()))
        existing = self.plan(plan_id)
        if existing['run_ids'] != run_ids:
            raise DevelopmentError('These capabilities belong to a different draft plan.')
        return existing

    def save_plan(self, payload, expected_version):
        payload = {**payload, 'version': expected_version + 1}
        with self.connect() as c:
            saved = c.execute('UPDATE development_plans SET payload=?,version=?,updated_at=? WHERE id=? AND version=? RETURNING id',
                (canonical(payload), payload['version'], now(), payload['id'], expected_version)).fetchone()
            if not saved:
                raise DevelopmentError('The plan changed. Reload it before saving again.')
        return payload

    def decide(self, plan_id, run_id, candidate_id, decision, reasons, version):
        if decision not in {'pending', 'keep', 'remove'}:
            raise DevelopmentError('Choose Keep or Remove.')
        if not isinstance(reasons, list) or any(not isinstance(r, str) or r not in REMOVAL_REASONS for r in reasons):
            raise DevelopmentError('Choose a listed removal reason.')
        if decision != 'remove' and reasons:
            raise DevelopmentError('Reasons apply only to removed activities.')
        payload = self.plan(plan_id)
        if not payload:
            raise DevelopmentError('Draft plan not found.')
        item = next((i for i in payload['items'] if i['run_id'] == run_id and i['candidate_id'] == candidate_id), None)
        if not item:
            raise DevelopmentError('This activity is not in the draft plan.')
        item.update(decision=decision, reasons=sorted(set(reasons)))
        payload['finished_at'] = None
        return self.save_plan(payload, version)

    def finish_plan(self, plan_id, version):
        payload = self.plan(plan_id)
        if not payload or any(i['decision'] == 'pending' for i in payload['items']):
            raise DevelopmentError('Review every activity before finishing your plan.')
        payload['finished_at'] = now()
        return self.save_plan(payload, version)

    def review_counts(self, run_id):
        counts = {}
        with self.connect() as c:
            plans = [json.loads(r['payload']) for r in c.execute('SELECT payload FROM development_plans')]
        for plan in plans:
            for item in plan['items']:
                if item['run_id'] != run_id:
                    continue
                row = counts.setdefault(item['candidate_id'], {'pending': 0, 'keep': 0, 'remove': 0, 'reasons': {}})
                row[item['decision']] += 1
                for reason in item['reasons']:
                    row['reasons'][reason] = row['reasons'].get(reason, 0) + 1
        return counts


def reviewed_activities(review, pd_id):
    """Prefer the current full-role review; legacy O*NET is only a fallback.

    Component reviews are partial experiments and must never be merged into a role.
    A saved draft in the current workflow must not fall back to an old completion.
    """
    from .database import database_object_exists
    from .development import unique_activities
    if database_object_exists(review, 'work_item_reviews'):
        saved = review.execute('SELECT * FROM work_item_reviews WHERE pd_id=? AND revision>0 ORDER BY updated_at DESC,review_id', (pd_id,)).fetchone()
        if saved:
            if saved['state'] != 'complete':
                raise DevelopmentError('The latest saved work-item activity review is still a draft. Complete it before assessment.')
            from .work_item_review import catalogue
            cat = catalogue(review, saved['version'])
            items = {str(item['id']): item for item in cat['items']}
            activities = []
            for item_id in json.loads(saved['selections_json']):
                item = items.get(str(item_id))
                if not item or item.get('retired'):
                    raise DevelopmentError('A selected work item is missing or retired. Review the role selections.')
                activities.append({'id': str(item_id), 'text': item.get('label') or item.get('original_wording') or ''})
            return unique_activities(activities), {'system': 'work_items', 'review_id': saved['review_id'],
                'revision': saved['revision'], 'catalogue_version': saved['version'], 'catalogue_revision': cat['revision'],
                'updated_at': saved['updated_at']}
    saved = review.execute('SELECT r.*,s.source_json FROM onet_reviews r JOIN onet_sources s ON s.source_id=r.source_id WHERE s.pd_id=? AND r.revision>0 ORDER BY r.updated_at DESC,r.source_id', (pd_id,)).fetchone()
    if not saved or saved['state'] != 'complete':
        raise DevelopmentError('This role needs a completed activity review. The latest saved review is missing or still a draft.')
    decisions = json.loads(saved['decisions_json'])
    vocabulary = {r['activity_id']: r['wording'] for r in review.execute('SELECT activity_id,wording FROM onet_vocabulary WHERE version=?', (saved['version'],))}
    activities = []
    for decision in decisions:
        if decision['decision'] == 'accept':
            if decision['activity_id'] not in vocabulary:
                raise DevelopmentError('An accepted activity is missing from its catalogue version.')
            activities.append({'id': decision['activity_id'], 'text': vocabulary[decision['activity_id']]})
    return unique_activities(activities), {'system': 'onet_legacy', 'source_id': saved['source_id'],
        'revision': saved['revision'], 'catalogue_version': saved['version'], 'updated_at': saved['updated_at']}


def load_source(live, review, role_id, capability, level, reference):
    from .development import LEVELS, unique_activities, leaf_mappings
    if capability not in reference['summaries'] or level not in LEVELS:
        raise DevelopmentError('Choose a known capability and level.')
    if not reference.get('indicator_source_confirmed'):
        raise DevelopmentError('The behavioural-indicator source must be confirmed before assessment.')
    indicators = reference['indicators'].get(capability + '|' + level, [])
    if len(indicators) < 3:
        raise DevelopmentError('This capability level has fewer than three reference indicators.')
    role = live.execute('SELECT id,role_id,role_title,classification_grade_band FROM position_descriptions WHERE role_id=? AND record_status=?', (role_id, 'active')).fetchone()
    if not role:
        raise DevelopmentError('The selected role is unavailable or unpublished.')
    activities, provenance = reviewed_activities(review, role['id'])
    if not activities:
        raise DevelopmentError('This completed review contains no accepted activities.')
    nodes = {str(r['code']): dict(r) for r in live.execute('SELECT code,name,level,parent_code,main_definition FROM active_job_family_entries')}
    mappings = []
    for row in live.execute('SELECT mapping_code,mapping_name,mapping_level FROM active_pd_job_family_mappings WHERE position_description_id=? ORDER BY mapping_rank,mapping_code', (role['id'],)):
        code = str(row['mapping_code'])
        mappings.append({'code': code, 'name': row['mapping_name'], 'level': row['mapping_level'], 'definition': nodes.get(code, {}).get('main_definition', '')})
    if not mappings:
        raise DevelopmentError('Assign a job-family mapping before development assessment.')
    return {'role': dict(role), 'capability': capability, 'summary': reference['summaries'][capability], 'level': level,
        'activities': activities, 'families': leaf_mappings(mappings, nodes), 'indicators': indicators,
        'review': provenance,
        'reference_source': reference['sources']}
