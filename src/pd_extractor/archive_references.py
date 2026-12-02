"""Archive retention and explicit mapping-reference eligibility."""
import json
from .database import database_object_exists


def install_schema(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS pd_mapping_reference (
      pd_id INTEGER PRIMARY KEY REFERENCES position_descriptions(id),
      enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
      reason TEXT NOT NULL DEFAULT '', titles_json TEXT NOT NULL DEFAULT '{}');
    CREATE TABLE IF NOT EXISTS mapping_reference_history (
      id INTEGER PRIMARY KEY, pd_id INTEGER NOT NULL REFERENCES position_descriptions(id),
      enabled INTEGER NOT NULL, reason TEXT NOT NULL, actor TEXT NOT NULL,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
    """)


def states(c):
    if not database_object_exists(c,'pd_mapping_reference'): return {}
    return {r['pd_id']:dict(r) for r in c.execute('SELECT * FROM pd_mapping_reference')}


def disabled_ids(c):
    return {key for key,r in states(c).items() if not r['enabled']}


def normalise(title):
    return ' '.join(str(title or '').split()).casefold()


def assess(mappings, framework, baseline):
    reasons=[]
    for mapping in mappings:
        code=mapping['mapping_code']
        old=baseline.get(code,mapping['mapping_name'])
        if code not in framework: reasons.append(f'{code}: code removed from framework')
        elif normalise(old)!=normalise(framework[code]):
            reasons.append(f'{code}: title changed from "{old}" to "{framework[code]}"')
    return '; '.join(reasons)


def save(c,pd_id,enabled,reason,titles,actor):
    old=c.execute('SELECT enabled,reason,titles_json FROM pd_mapping_reference WHERE pd_id=?',(pd_id,)).fetchone()
    encoded=json.dumps(titles,sort_keys=True)
    c.execute("""INSERT INTO pd_mapping_reference(pd_id,enabled,reason,titles_json) VALUES(?,?,?,?)
       ON CONFLICT(pd_id) DO UPDATE SET enabled=excluded.enabled,reason=excluded.reason,titles_json=excluded.titles_json""",
       (pd_id,int(enabled),reason,encoded))
    if old is None or (old['enabled'],old['reason'],old['titles_json'])!=(int(enabled),reason,encoded):
        c.execute('INSERT INTO mapping_reference_history(pd_id,enabled,reason,actor) VALUES(?,?,?,?)',(pd_id,int(enabled),reason,actor))


def change_reference(c,pd_id,payload,actor):
    if not isinstance(payload.get('enabled'),bool): raise ValueError('Choose Enabled or Disabled.')
    with c:
        if getattr(c,'backend','sqlite') == 'sqlite':
            c.execute('BEGIN IMMEDIATE')
        pd=c.execute('SELECT record_status FROM position_descriptions WHERE id=?',(pd_id,)).fetchone()
        if pd is None: raise KeyError(pd_id)
        if pd['record_status']!='archived': raise ValueError('Reference controls are available on archived roles.')
        old=states(c).get(pd_id,{'enabled':1,'reason':''})
        if bool(old['enabled'])!=payload.get('expected_enabled') or old['reason']!=payload.get('expected_reason',''):
            raise ValueError('Reference eligibility changed. Refresh before saving.')
        mappings=list(c.execute('SELECT mapping_code,mapping_name FROM active_pd_job_family_mappings WHERE position_description_id=?',(pd_id,)))
        framework={r['code']:r['name'] for r in c.execute('SELECT code,name FROM active_job_family_entries')}
        if payload['enabled'] and any(r['mapping_code'] not in framework for r in mappings):
            raise ValueError('A retained code is missing from the current framework. Correct the mapping before enabling reference use.')
        titles={r['mapping_code']:framework.get(r['mapping_code'],r['mapping_name']) for r in mappings}
        save(c,pd_id,payload['enabled'],'Reviewed and enabled by administrator' if payload['enabled'] else 'Disabled by administrator',titles,actor)
    return {'ok':True}
