"""Previewed administrative imports. Full-profile SQLite writes only."""
import hashlib
import io
import json
import re
from datetime import datetime, timezone
from openpyxl import Workbook, load_workbook
from .reference_workbook import (MAPPING_SHEET, _next_id, _effective_mapping_rows, _active_framework,
    validate_reference_workbook, parse_reference_workbook, apply_reference_workbook)


def mapping_template():
    w=Workbook(); s=w.active; s.title=MAPPING_SHEET
    s.append(['pd_id','position_title','primary_mapping_code','secondary_mapping_code','secondary_2_mapping_code','action'])
    s.freeze_panes='A2'; s.auto_filter.ref='A1:F1'
    for column in 'ABCDEF': s.column_dimensions[column].width=28
    b=io.BytesIO(); w.save(b); return b.getvalue()


def fingerprint(c):
    tables=['position_descriptions','job_family_import_batches','job_family_entries','pd_job_family_mappings','pd_assigned_job_family_mappings','job_family_adjacency_entries']
    from .database import database_object_exists
    if database_object_exists(c,'pd_mapping_reference'): tables.append('pd_mapping_reference')
    data={t:[dict(r) for r in c.execute('SELECT * FROM '+t+' ORDER BY '+('pd_id' if t=='pd_mapping_reference' else 'id'))] if t!='job_family_adjacency_entries' else [dict(r) for r in c.execute('SELECT * FROM '+t+' ORDER BY import_batch_id,source_family_code,target_family_code')] for t in tables}
    return hashlib.sha256(json.dumps(data,sort_keys=True,default=str).encode()).hexdigest()


def selected_rows(path):
    w=load_workbook(path,read_only=True,data_only=False)
    try:
        if MAPPING_SHEET not in w.sheetnames: raise ValueError('Use the job_mapping_input sheet from the mapping template.')
        it=w[MAPPING_SHEET].iter_rows(values_only=True)
        headers=[str(v or '').strip() for v in next(it)]
        if not {'pd_id','primary_mapping_code'}<=set(headers): raise ValueError('Required columns: pd_id and primary_mapping_code.')
        return [{k:str(v).strip() if v is not None else '' for k,v in zip(headers,row)} for row in it if any(v is not None for v in row)]
    finally: w.close()


def preview(c,path,mode):
    if mode not in {'mappings','refresh'}: raise ValueError('Choose mappings or refresh.')
    roles=[dict(r) for r in c.execute('SELECT id,position_description_no,role_title,record_status FROM position_descriptions')]
    by_number={}
    for role in roles: by_number.setdefault(str(role['position_description_no'] or '').strip(),[]).append(role)
    current={}
    for row in _effective_mapping_rows(c):
        # Resolve by full PD number; ambiguous identities are rejected below.
        if not row['mapping_code']:
            continue
        current.setdefault(row['pd_id'],[]).append((int(row['mapping_rank']),str(row['mapping_code'])))
    current={key:[code for rank,code in sorted(values)] for key,values in current.items()}
    errors=[]; warnings=[]; incoming={}; actions={}
    if mode=='refresh':
        result=validate_reference_workbook(c,path)
        errors+=result['errors']; warnings+=result['warnings']
        data=parse_reference_workbook(path,c)
        if data.adjacency_only: errors.append('Full refresh requires the complete reference workbook. Use the existing adjacency maintenance endpoint for adjacency-only files.')
        rows=data.mappings
    else:
        result={}; rows=selected_rows(path)
    codes={str(r['code']) for r in _active_framework(c)}
    for row in rows:
        number=row.get('pd_id',''); action=row.get('action','').lower() or 'replace'
        chosen=[row.get(k,'') for k in ('primary_mapping_code','secondary_mapping_code','secondary_2_mapping_code') if row.get(k,'')]
        if number in incoming: errors.append(f'Duplicate PD number: {number}')
        if not re.fullmatch(r'[0-9]{5}-[0-9]{2}',number): errors.append(f'{number}: use a full XXXXX-XX PD number.')
        matches=by_number.get(number,[])
        if len(matches)!=1: errors.append(f'{number}: expected one existing catalogue PD; found {len(matches)}. Add new PDs separately or resolve duplicates.')
        if mode=='mappings':
            if action not in {'replace','clear'}: errors.append(f'{number}: action must be replace or clear.')
            if action=='clear' and chosen: errors.append(f'{number}: clear requires all mapping codes blank.')
            if action=='replace' and not row.get('primary_mapping_code'): errors.append(f'{number}: primary mapping is required; use action clear to remove all mappings.')
            if len(set(chosen))!=len(chosen): errors.append(f'{number}: repeated mapping code.')
            for code in chosen:
                if code not in codes: errors.append(f'{number}: unknown active framework code {code}.')
        if len(matches)==1 and row.get('position_title') and row['position_title']!=matches[0]['role_title']:
            warnings.append(f'{number}: workbook title differs from catalogue; catalogue title will remain unchanged.')
        incoming[number]=chosen; actions[number]=action
    if not rows: errors.append('No mapping rows supplied.')
    changes=[]
    for number in sorted(set(current)|set(incoming)):
        before=current.get(number,[]); after=incoming.get(number,before if mode=='mappings' or number in by_number else [])
        if before!=after:
            role=by_number.get(number,[{}])[0]
            changes.append({'pd_id':number,'title':role.get('role_title',''),'before':before,'after':after,'published':role.get('record_status')=='active'})
    removed=[]
    if mode=='refresh': removed=sorted(codes-{r['code'] for r in data.framework})
    unlinked_changes=[x for x in changes if x['pd_id'] not in by_number]
    if unlinked_changes: warnings.append(str(len(unlinked_changes))+' unlinked mapping IDs have no catalogue PD and will be removed: '+', '.join(x['pd_id'] for x in unlinked_changes))
    result.update(valid=not errors,errors=errors,warnings=warnings,role_changes=[x for x in changes if x['pd_id'] in by_number],removed_framework_codes=removed,
        roles_changed=sum(x['pd_id'] in by_number for x in changes),roles_unchanged=len(roles)-len([x for x in changes if x['pd_id'] in by_number]),
        roles_unmapped=sum(x['pd_id'] in by_number and bool(x['before']) and not x['after'] for x in changes),mode=mode)
    result['archive_roles']=[]
    if mode=='refresh':
        from .archive_references import states,assess
        saved=states(c)
        mapped={}
        for r in _effective_mapping_rows(c):
            if r['mapping_code']: mapped.setdefault(r['position_description_id'],[]).append(r)
        framework={r['code']:r['name'] for r in data.framework}
        for role in roles:
            omitted=str(role['position_description_no'] or '').strip() not in incoming
            if not omitted and role['record_status']!='archived': continue
            state=saved.get(role['id'],{'enabled':1,'reason':'','titles_json':'{}'})
            baseline=json.loads(state['titles_json'])
            role_mappings=mapped.get(role['id'],[])
            for original in role_mappings: baseline.setdefault(original['mapping_code'],original['mapping_name'])
            # Included archived roles receive the explicitly supplied mappings.
            if not omitted:
                role_mappings=[{'mapping_code':code,'mapping_name':framework.get(code,'')} for code in incoming[str(role['position_description_no']).strip()]]
            reason=assess(role_mappings,framework,baseline)
            result['archive_roles'].append({'id':role['id'],'pd_id':role['position_description_no'],
                'title':role['role_title'],'newly_archived':omitted and role['record_status']!='archived',
                'reference_enabled':bool(state['enabled']) and not bool(reason),
                'reference_reason':reason or state['reason'] or 'Retained mappings available as reference'})
        result['changes']['mapping_assignments_removed']=sum(len(set(enumerate(x['before'],1))-set(enumerate(x['after'],1))) for x in changes)
        result['changes']['mapping_assignments_added']=sum(len(set(enumerate(x['after'],1))-set(enumerate(x['before'],1))) for x in changes)
        result['roles_archived']=sum(r['newly_archived'] for r in result['archive_roles'])
        changed_ids={r['pd_id'] for r in changes}|{r['pd_id'] for r in result['archive_roles'] if r['newly_archived']}
        result['roles_unchanged']=sum(str(r['position_description_no'] or '').strip() not in changed_ids for r in roles)
    result['token']=hashlib.sha256(path.read_bytes()+mode.encode()+fingerprint(c).encode()).hexdigest()
    return result


def apply(c,path,mode,token):
    if getattr(c,'backend','sqlite') == 'sqlite':
        c.execute('BEGIN IMMEDIATE')
    try:
        check=preview(c,path,mode)
        if check['token']!=token: raise ValueError('Data changed since preview. Validate again before applying.')
        if not check['valid']: raise ValueError('; '.join(check['errors']))
        if mode=='refresh':
            from .archive_references import states,save
            prior=states(c)
            supplied={r['pd_id'] for r in parse_reference_workbook(path,c).mappings}
            omitted={r['id'] for r in c.execute('SELECT id,position_description_no FROM position_descriptions') if str(r['position_description_no'] or '').strip() not in supplied}
            retained=[r for r in _effective_mapping_rows(c) if r['position_description_id'] in omitted]
            result=apply_reference_workbook(c,path,manage_transaction=False)
            batch=result['import_batch_id']
            framework={r['code']:r['name'] for r in _active_framework(c)}
            next_mapping_id=_next_id(c,'pd_job_family_mappings')
            for r in retained:
                c.execute("""INSERT INTO pd_job_family_mappings(id,import_batch_id,position_description_id,pd_id,position_title,position_grade,mapping_rank,mapping_code,mapping_name,mapping_level,mapping_validated,validation_notes,framework_code_valid)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",(next_mapping_id,batch,r['position_description_id'],r['pd_id'],r['position_title'],r['position_grade'],r['mapping_rank'],r['mapping_code'],r['mapping_name'],r['mapping_level'],r['mapping_validated'],r['validation_notes'],int(r['mapping_code'] in framework)))
                next_mapping_id += 1
            for role in check['archive_roles']:
                pd_id=role['id']
                if role['newly_archived']:
                    c.execute("UPDATE position_descriptions SET record_status='archived' WHERE id=?",(pd_id,))
                    c.execute("UPDATE catalogue_status_history SET actor='Full reference refresh: role omitted' WHERE id=(SELECT MAX(id) FROM catalogue_status_history WHERE pd_id=?)",(pd_id,))
                old=prior.get(pd_id,{'titles_json':'{}'})
                titles=json.loads(old['titles_json'])
                for r in c.execute('SELECT mapping_code,mapping_name FROM active_pd_job_family_mappings WHERE position_description_id=?',(pd_id,)):
                    if r['mapping_code']: titles.setdefault(r['mapping_code'],r['mapping_name'])
                save(c,pd_id,role['reference_enabled'],role['reference_reason'],titles,'Full reference refresh')
            c.execute('UPDATE job_family_import_batches SET mapping_rows=(SELECT COUNT(*) FROM pd_job_family_mappings WHERE import_batch_id=?) WHERE id=?',(batch,batch))
            c.commit()
        else:
            # Version the imported mappings so clearing a selected role never
            # destroys the preceding release. Unrelated manual overrides remain.
            old=c.execute('SELECT id FROM job_family_import_batches WHERE is_active=1').fetchone()
            if old is None: raise ValueError('Import the framework before updating mappings.')
            old=old['id']; stamp=datetime.now(timezone.utc).isoformat()
            c.execute('UPDATE job_family_import_batches SET is_active=0')
            new=_next_id(c,"job_family_import_batches")
            c.execute("INSERT INTO job_family_import_batches(id,source_filename,source_path,framework_sheet,mapping_sheet,framework_rows,mapping_rows,is_active,imported_at) SELECT ?,?,NULL,framework_sheet,mapping_sheet,framework_rows,mapping_rows,1,? FROM job_family_import_batches WHERE id=?",(new,path.name,stamp,old))
            for table in ['job_family_entries','pd_job_family_mappings','job_family_adjacency_entries']:
                columns=[col[0] for col in c.execute(f'SELECT * FROM {table} LIMIT 0').description]
                cols=','.join(k for k in columns if k not in {'id','import_batch_id'})
                if 'id' in columns:
                    offset=_next_id(c,table)
                    c.execute(f'INSERT INTO {table}(id,import_batch_id,{cols}) SELECT id+?, ?,{cols} FROM {table} WHERE import_batch_id=?',(offset,new,old))
                else:
                    c.execute(f'INSERT INTO {table}(import_batch_id,{cols}) SELECT ?,{cols} FROM {table} WHERE import_batch_id=?',(new,old))
            next_mapping_id=_next_id(c,'pd_job_family_mappings')
            entries={str(r['code']):dict(r) for r in _active_framework(c)}
            for row in selected_rows(path):
                pd=c.execute('SELECT * FROM position_descriptions WHERE TRIM(position_description_no)=?',(row['pd_id'],)).fetchone()
                c.execute('DELETE FROM pd_job_family_mappings WHERE import_batch_id=? AND position_description_id=?',(new,pd['id']))
                c.execute('DELETE FROM pd_assigned_job_family_mappings WHERE position_description_id=?',(pd['id'],))
                for rank,key in enumerate(('primary_mapping_code','secondary_mapping_code','secondary_2_mapping_code'),1):
                    code=row.get(key,'')
                    if not code: continue
                    entry=entries[code]
                    c.execute("INSERT INTO pd_job_family_mappings(id,import_batch_id,position_description_id,pd_id,position_title,position_grade,mapping_rank,mapping_code,mapping_name,mapping_level,mapping_validated,validation_notes,framework_code_valid) VALUES (?,?,?,?,?,?,?,?,?,?,'Yes','Selected-role mapping import',1)",(next_mapping_id,new,pd['id'],row['pd_id'],pd['role_title'],pd['classification_grade_band'],rank,code,entry['name'],entry['level']))
                    next_mapping_id+=1
            c.execute('UPDATE job_family_import_batches SET mapping_rows=(SELECT COUNT(*) FROM pd_job_family_mappings WHERE import_batch_id=?) WHERE id=?',(new,new))
            c.commit(); result={'import_batch_id':new}
        return {**result,'roles_changed':check['roles_changed'],'roles_unmapped':check['roles_unmapped'],'roles_archived':check.get('roles_archived',0),'similarity_status':'Preparation required'}
    except Exception:
        c.rollback(); raise
