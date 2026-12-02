"""Provider-neutral pilot inputs and response checks. No database writes or API calls."""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def normalise(text):
    return re.sub(r'\s+', ' ', text).strip()


def prepare_evidence(purpose, accountabilities, exclusions):
    rules = {normalise(r['text']).casefold(): r['rule_id'] for r in exclusions['rules']}
    included = [{'source_id': 'PURPOSE', 'text': purpose}]
    excluded = []
    for item in accountabilities:
        rule = rules.get(normalise(item['text']).casefold())
        if rule:
            excluded.append({**item, 'rule_id': rule, 'version': exclusions['version']})
        else:
            included.append(item)
    if not purpose.strip() or len(included) == 1:
        raise ValueError('Pilot requires purpose and at least one eligible accountability')
    return {'included': included, 'excluded': excluded}


def build_requests(activities, evidence, prompt, source_hash, mode='gwa'):
    if mode not in ('gwa', 'individual'):
        raise ValueError('Unknown request mode')
    ids = [a['activity_id'] for a in activities]
    if len(ids) != len(set(ids)):
        raise ValueError('Duplicate activity IDs')
    groups = defaultdict(list)
    for activity in activities:
        groups[activity['gwa_id'] if mode == 'gwa' else activity['activity_id']].append(activity)
    requests = []
    for key, candidates in groups.items():
        payload = {'evidence': evidence['included'], 'activities': candidates}
        request = {'mode': mode, 'batch': key, 'source_hash': source_hash,
                   'system': prompt, 'user': payload}
        requests.append({'request_id': fingerprint(request), **request})
    return requests


def validate_response(request, response):
    """Return structural/evidence errors; does not certify semantic correctness."""
    errors = []
    rows = response.get('results') if isinstance(response, dict) else None
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        return ['results must be an array of objects']
    expected = {a['activity_id'] for a in request['user']['activities']}
    actual = [r.get('activity_id') for r in rows]
    if any(not isinstance(x, str) for x in actual):
        return ['activity IDs must be strings']
    if set(actual) != expected or len(actual) != len(expected):
        errors.append('Missing, duplicate or unexpected activity IDs')
    sources = {s['source_id']: normalise(s['text']) for s in request['user']['evidence']}
    match_values = {'supported', 'partial', 'unsupported', 'unclear'}
    for r in rows:
        aid = r.get('activity_id')
        def error(message):
            errors.append(f'{aid}: {message}')
        status, score = r.get('assessment_status'), r.get('score')
        if status == 'assessed':
            if type(score) is not int or not 1 <= score <= 5:
                error('score must be an integer 1–5')
        elif status == 'unable_to_assess':
            if score is not None:
                error('unable_to_assess requires null score')
        else:
            error('invalid assessment_status')
        for field in ('action_match', 'subject_outcome_match', 'scope_match'):
            if not isinstance(r.get(field), str) or r.get(field) not in match_values:
                error(f'invalid {field}')
        if not isinstance(r.get('rationale'), str) or not r['rationale'].strip():
            error('rationale required')
        for field in ('gap_or_scope_difference', 'review_reason'):
            if field not in r or (r[field] is not None and not isinstance(r[field], str)):
                error(f'{field} must be text or null')
        if type(r.get('needs_human_review')) is not bool:
            error('needs_human_review must be boolean')
        if r.get('needs_human_review') and not r.get('review_reason'):
            error('review_reason required')
        evidence = r.get('evidence')
        if not isinstance(evidence, list):
            error('evidence must be an array')
            evidence = []
        if type(score) is int and score >= 2 and not evidence:
            error('evidence required for scores 2–5')
        for e in evidence:
            if not isinstance(e, dict):
                error('invalid evidence item')
                continue
            quote = e.get('quote')
            if not isinstance(e.get('source_id'),str) or not isinstance(quote, str) or not quote.strip() or normalise(quote) not in sources.get(e.get('source_id'), ''):
                error('quote not found in eligible cited source')
        if score == 3 and (not r.get('gap_or_scope_difference') or r.get('needs_human_review') is not True):
            error('score 3 requires gap and human review')
        if type(score) is int and score >= 4 and any(r.get(f) in ('unsupported', 'unclear') for f in ('action_match', 'subject_outcome_match', 'scope_match')):
            error('high score conflicts with match fields')
        if status=='unable_to_assess' and (r.get('needs_human_review') is not True or not r.get('review_reason')):
            error('unable_to_assess requires human review and reason')
    return errors
