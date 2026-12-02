"""Typed Jev scoring experiment; deliberately separate from approved reviews."""
import json
import math
import re
from urllib.request import Request, build_opener
from urllib.error import HTTPError
from pd_extractor.kimi_scoring import NoRedirect

ENDPOINT = 'https://api.typesafe.ai/v1/systemone'


def build_payload(request):
    prompt = request['system']
    rules = prompt.split('### Required assessment for every activity')[0]
    criteria = {}
    for line in prompt.splitlines():
        match = re.match(r'\| ([1-5]) \| (.*?) \| (.*?) \|', line)
        if match:
            criteria[match[1]] = match[2] + ': ' + match[3]
    if set(criteria) != set('12345'):
        raise ValueError('Frozen rubric must contain all five score definitions')
    criteria['unable_to_assess'] = ('Missing, corrupt or ambiguous input prevents interpretation. '
                                    'Ordinary lack of supporting evidence is score 1.')
    # Preserve substantive rules; written explanation requirements are not output fields here.
    rules += ('\nAssess related candidates independently; never lower a supported score because '
              'another candidate seems preferable. Choose a category only; this experiment does '
              'not request written explanations or quotations.')
    questions = {}
    for activity in request['user']['activities']:
        aid = activity['activity_id']
        if aid in questions:
            raise ValueError('Duplicate activity ID')
        questions[aid] = {
            'type': 'choice', 'criteria': criteria.copy(),
            'instructions': rules + '\nAssess this specific candidate:\n' + json.dumps({
                'GWA': activity['gwa_name'], 'IWA': activity['iwa_name'],
                'DWA': activity['wording'], 'definition': activity.get('definition', '')}, ensure_ascii=False)}
    return {'model': 'jev-latest', 'state': {'permitted_pd_evidence': request['user']['evidence']},
            'questions': questions}


def validate_result(payload, response, probability_sum_tolerance=.001, allow_choice_mismatch=False):
    if not isinstance(response, dict) or not isinstance(response.get('answers'), dict):
        raise ValueError('Missing answers')
    if set(response['answers']) != set(payload['questions']):
        raise ValueError('Missing or unexpected activity answers')
    if not isinstance(response.get('model'), str) or not response['model']:
        raise ValueError('Missing returned model')
    usage = response.get('usage', {})
    if any(type(usage.get(k)) is not int or usage[k] < 0 for k in ('input_tokens', 'output_tokens')):
        raise ValueError('Missing or invalid usage')
    def probability(value):
        return type(value) in (float, int) and math.isfinite(value) and 0 <= value <= 1
    rows = []
    for aid, answer in response['answers'].items():
        criteria = payload['questions'][aid]['criteria']
        if not isinstance(answer, dict) or answer.get('type') != 'choice' or answer.get('choice') not in criteria:
            raise ValueError('Invalid choice')
        probs = answer.get('probabilities')
        if not isinstance(probs, dict) or set(probs) != set(criteria):
            raise ValueError('Incomplete probability distribution')
        rounded = all(type(p) in (int, float) and math.isfinite(p) and abs(p * 100 - round(p * 100)) < 1e-8 for p in probs.values())
        tolerance = max(probability_sum_tolerance, .005 * len(probs) + 1e-8) if rounded else probability_sum_tolerance
        if not all(probability(p) for p in probs.values()) or abs(sum(probs.values()) - 1) > tolerance:
            raise ValueError('Invalid probability distribution')
        if not probability(answer.get('confidence')):
            raise ValueError('Invalid confidence')
        mismatch = probs[answer['choice']] + 1e-6 < max(probs.values())
        if mismatch and not allow_choice_mismatch:
            raise ValueError('Choice is not a highest probability option')
        rows.append({'activity_id': aid, 'score': None if answer['choice'] == 'unable_to_assess'
                     else int(answer['choice']), 'probabilities': probs, 'confidence': answer['confidence'],
                     'validation_warnings': ['Provider choice is not the highest reported probability; retain original choice for review.'] if mismatch else []})
    return rows


def evaluate(key, payload):
    """One attempt only. Never log credentials, response errors, or auto-repeat paid calls."""
    request = Request(ENDPOINT, data=json.dumps(payload).encode('utf-8'),
                      headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    try:
        with build_opener(NoRedirect()).open(request, timeout=120) as response:
            return json.loads(response.read())
    except HTTPError as error:
        raise RuntimeError(f'Jev HTTP {error.code}; no automatic retry') from None
    except Exception as error:
        raise RuntimeError(f'Jev request failed ({type(error).__name__}); billing outcome may be unknown') from None


def build_score_payload(request):
    """Ordered levels for an already readable frozen PD; no ordinal abstention level."""
    payload = build_payload(request)
    for question in payload['questions'].values():
        question['type'] = 'score'
        question['criteria'] = [question['criteria'][str(i)] for i in range(1, 6)]
        question['instructions'] = re.sub(r'Use `unable_to_assess`.*?not unable to assess\.',
            'The supplied input is readable. Ordinary lack of supporting evidence belongs to the lowest level.',
            question['instructions'], flags=re.S)
        question['instructions'] = question['instructions'].replace('Choose a category only;', 'Rate against the ordered descriptive levels;')
    return payload


def validate_score_result(payload, response):
    # Reuse envelope/probability validation without changing the stored raw response.
    import copy
    mapped_payload = copy.deepcopy(payload)
    mapped_response = copy.deepcopy(response)
    if not isinstance(response.get('answers'), dict):
        raise ValueError('Missing answers')
    for aid, question in payload['questions'].items():
        answer = response['answers'].get(aid, {})
        levels = {str(i): text for i, text in enumerate(question['criteria'])}
        probs = answer.get('probabilities', {})
        value = answer.get('score')
        if answer.get('type') != 'score' or answer.get('legend') != levels:
            raise ValueError('Invalid score type or legend')
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 4:
            raise ValueError('Invalid weighted score')
        if set(probs) != set(levels) or any(type(p) not in (int, float) or not math.isfinite(p) for p in probs.values()):
            raise ValueError('Invalid score probabilities')
        # API returns score and probabilities rounded to two decimals. Maximum
        # accumulated rounding error: .005 * sum(0..4) + .005 for score.
        if abs(value - sum(int(k) * p for k, p in probs.items())) > .0550001:
            raise ValueError('Weighted score does not match probabilities')
        remapped = {str(int(k) + 1): v for k, v in probs.items()}
        mapped_payload['questions'][aid] = {'criteria': {str(i + 1): t for i, t in enumerate(question['criteria'])}}
        mapped_response['answers'][aid] = {'type': 'choice', 'choice': max(remapped, key=remapped.get),
            'probabilities': remapped, 'confidence': answer.get('confidence')}
    rows = validate_result(mapped_payload, mapped_response, probability_sum_tolerance=.0250001)
    for row in rows:
        row['modal_score'] = row.pop('score')
        row['modal_levels'] = [int(k) for k, p in row['probabilities'].items() if p == max(row['probabilities'].values())]
        row['weighted_score_1_to_5'] = response['answers'][row['activity_id']]['score'] + 1
    return rows
