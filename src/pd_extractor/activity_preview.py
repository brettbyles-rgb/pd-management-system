"""Bring hosted assignment history forward into the writable local activity preview."""
from contextlib import closing

from .database import connect_database
from .onet_review import ReviewError


def refresh(local, path, url):
    with closing(connect_database(path, url, read_only=True)) as hosted:
        hosted.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        merge_assignments(local, hosted)


def insert(local, table, row, *, update_key=None):
    columns = list(row.keys())
    sql = f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})"
    if update_key:
        updates = ','.join(f'{col}=excluded.{col}' for col in columns if col != update_key)
        sql += f' ON CONFLICT({update_key}) DO UPDATE SET {updates}'
    local.execute(sql, tuple(row[col] for col in columns))


def merge_assignments(local, hosted):
    """Caller holds a local write transaction and a consistent hosted read snapshot."""
    for row in hosted.execute('SELECT version FROM work_item_catalogues'):
        version = row['version']
        if not local.execute('SELECT 1 FROM work_item_catalogues WHERE version=?', (version,)).fetchone():
            cat = hosted.execute('SELECT * FROM work_item_catalogues WHERE version=?', (version,)).fetchone()
            insert(local, 'work_item_catalogues', cat)

    local_catalogue = {(r['version'], r['revision']): r['event_id'] for r in local.execute(
        'SELECT version,revision,event_id FROM work_item_catalogue_events')}
    for event in hosted.execute('SELECT * FROM work_item_catalogue_events ORDER BY version,revision'):
        existing = local_catalogue.get((event['version'], event['revision']))
        if existing is None:
            insert(local, 'work_item_catalogue_events', event)
        elif existing != event['event_id']:
            raise ReviewError('The local and hosted catalogue have conflicting edits. The preview refresh was cancelled.',409)

    # The request ID identifies a particular save, even when two editors independently
    # reached the same revision number. Local-only suffixes are valid preview work.
    local_events = {(r['review_id'], r['revision']): r['request_id'] for r in local.execute(
        'SELECT review_id,revision,request_id FROM work_item_events')}
    hosted_events = {(r['review_id'], r['revision']): r['request_id'] for r in hosted.execute(
        'SELECT review_id,revision,request_id FROM work_item_events')}
    local_revisions = {r['review_id']: r['revision'] for r in local.execute(
        'SELECT review_id,revision FROM work_item_reviews')}
    for r in hosted.execute('SELECT review_id,revision,pd_id FROM work_item_reviews WHERE revision>0'):
        rid = r['review_id']
        local_revision = local_revisions.get(rid, 0)
        common = min(local_revision, r['revision'])
        ancestor = hosted_events.get((rid, common))
        if common and (not ancestor or ancestor != local_events.get((rid, common))):
            raise ReviewError(f"Local and hosted saves differ for PD record {r['pd_id']}. The preview refresh was cancelled.",409)
        if local_revision >= r['revision']:
            continue
        review = hosted.execute('SELECT * FROM work_item_reviews WHERE review_id=?', (rid,)).fetchone()
        insert(local, 'work_item_reviews', review, update_key='review_id')
        for event in hosted.execute('SELECT * FROM work_item_events WHERE review_id=? AND revision>? ORDER BY revision',
                                    (rid, local_revision)):
            insert(local, 'work_item_events', event)
        for call in hosted.execute('SELECT * FROM work_item_calls WHERE review_id=?', (rid,)):
            insert(local, 'work_item_calls', call, update_key='call_id')
