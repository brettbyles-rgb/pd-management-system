"""Isolated passage experiments using the existing task/activity workflow unchanged."""
import json
import re
import uuid

from . import work_item_review as workflow
from .onet_review import ReviewError, digest, encode, now


class ExperimentConnection:
    """Route only review-owned tables to experiment storage; share the catalogue."""
    tables = {'work_item_reviews': 'component_reviews',
              'work_item_calls': 'component_calls', 'work_item_events': 'component_events'}
    pattern = re.compile(r'\b(' + '|'.join(tables) + r')\b')

    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, *args, **kwargs):
        return self.connection.execute(self.pattern.sub(lambda m: self.tables[m[0]], sql), *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.connection, name)


def bank(source, ranges):
    if not isinstance(ranges, list) or not 1 <= len(ranges) <= 10:
        raise ReviewError('Bank between 1 and 10 passages before running Jev.')
    evidence = {e['source_id']: e['text'] for e in source['evidence']}
    result = []
    for item in ranges:
        if not isinstance(item, dict) or set(item) != {'id', 'start', 'end'}:
            raise ReviewError('Invalid banked passage.')
        sid, start, end = item['id'], item['start'], item['end']
        if (not isinstance(sid, str) or sid not in evidence or type(start) is not int
                or type(end) is not int or not 0 <= start < end <= len(evidence[sid])):
            raise ReviewError('Invalid banked passage range.')
        text = evidence[sid][start:end]
        if not text.strip():
            raise ReviewError('A banked passage cannot be empty.')
        if any(x['id'] == sid and start < x['end'] and end > x['start'] for x in result):
            raise ReviewError('Banked passages must not overlap. Remove or adjust the existing passage.')
        result.append({**item, 'text': text})
    order = {e['source_id']: i for i, e in enumerate(source['evidence'])}
    return sorted(result, key=lambda x: (order[x['id']], x['start']))


def start(c, pd_id, version, source, ranges, expected_hash, actor):
    if digest(source) != expected_hash:
        raise ReviewError('The PD has changed. Reload it before banking passages.', 409)
    components = bank(source, ranges)
    cat = workflow.catalogue(c, version)
    eid = str(uuid.uuid5(uuid.NAMESPACE_URL, digest(['component-v1', pd_id, version,
                                                  cat['revision'], source, components])))
    ec = ExperimentConnection(c)
    workflow.lock(c, 'component-experiment:' + eid)
    existing = c.execute('SELECT experiment_id FROM component_experiments WHERE experiment_id=?', (eid,)).fetchone()
    if existing:
        return status(c, eid)
    for index, component in enumerate(components):
        subset = {**source, 'evidence': [{'source_id': component['id'], 'text': component['text']}],
                  'experiment_id': eid, 'component_index': index,
                  'parent_source_hash': digest(source), 'bank_range': component}
        review = workflow.start(ec, pd_id, version, subset)
        component['review_id'] = review['review_id']
    c.execute('INSERT INTO component_experiments VALUES(?,?,?,?,?,?,?,?)',
              (eid, pd_id, version, digest(source), encode(source), encode(components), actor, now()))
    return status(c, eid)


def experiment(c, eid):
    row = c.execute('SELECT * FROM component_experiments WHERE experiment_id=?', (eid,)).fetchone()
    if not row:
        raise ReviewError('Experiment not found.', 404)
    return dict(row)


def status(c, eid):
    r = experiment(c, eid)
    components = json.loads(r['components_json'])
    ec = ExperimentConnection(c)
    reviews = [workflow.status(ec, item['review_id']) for item in components]
    usage = {'input_tokens': 0, 'output_tokens': 0}
    component_usage = {}
    models = set()
    for review in reviews:
        totals = {'input_tokens': 0, 'output_tokens': 0}
        for row in c.execute('SELECT response_json FROM component_calls WHERE review_id=? AND response_json IS NOT NULL',
                             (review['review_id'],)).fetchall():
            response = json.loads(row['response_json']) or {}
            if response.get('model'):
                models.add(response['model'])
            for key in usage:
                usage[key] += response.get('usage', {}).get(key, 0)
                totals[key] += response.get('usage', {}).get(key, 0)
        component_usage[review['review_id']] = totals
    catalogue = reviews[0]['catalogue']
    for review in reviews:
        del review['catalogue']
    return {'experiment_id': eid, 'pd_id': r['pd_id'], 'version': r['version'],
            'source_hash': r['source_hash'], 'source': json.loads(r['source_json']),
            'components': components, 'reviews': reviews, 'catalogue': catalogue,
            'usage': usage, 'component_usage': component_usage, 'models': sorted(models)}


def step(connect, eid, key, *, compact=False):
    class BorrowedConnection(ExperimentConnection):
        def close(self):
            pass  # The outer request owns this connection.

    c = connect()
    try:
        r = experiment(c, eid)
        ids = [item['review_id'] for item in json.loads(r['components_json'])]
        placeholders = ','.join('?' for _ in ids)
        pending_ids = {row['review_id'] for row in c.execute(
            "SELECT DISTINCT review_id FROM component_calls WHERE state='pending' AND phase!='links' AND review_id IN ("+placeholders+")",
            tuple(ids)).fetchall()}
        pending = next((rid for rid in ids if rid in pending_ids), None)
        progress = None
        if pending:
            progress = workflow.step(lambda: BorrowedConnection(c), pending, key, compact=True)
        if compact:
            result = {'experiment_id': eid, 'progress': progress}
            if progress and progress['ready']:
                # Reconcile restored activities only when this component finishes.
                # Intermediate batches need just their new scores and call states.
                result['review'] = workflow.status(ExperimentConnection(c), pending)
            if pending:
                # Transfer only small usage objects, not all answers/catalogues.
                usage_sql = ("response_json::jsonb->'usage' AS usage, response_json::jsonb->>'model' AS model"
                             if getattr(c, 'backend', '') == 'postgresql' else
                             "json_extract(response_json,'$.usage') AS usage, json_extract(response_json,'$.model') AS model")
                usage = {'input_tokens': 0, 'output_tokens': 0}
                models = set()
                for row in c.execute('SELECT '+usage_sql+' FROM component_calls WHERE review_id=? AND response_json IS NOT NULL', (pending,)).fetchall():
                    values = row['usage']
                    if isinstance(values, str):
                        values = json.loads(values)
                    for name in usage:
                        value = (values or {}).get(name, 0)
                        if type(value) is int:
                            usage[name] += value
                    if row['model']:
                        models.add(row['model'])
                result.update(component_usage=usage, models=sorted(models))
            return result
        return status(c, eid)
    finally:
        c.close()
