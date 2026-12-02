"""Experimental compact scoring. Not a production assignment/import format."""
import json
from collections import defaultdict
from .onet_scoring_pilot import fingerprint,normalise

FORMATS=('quoted','justified','references')
UNCERTAINTY=('', 'scope', 'action', 'subject', 'context', 'input')


def grouped_activities(activities,limit=180):
    """Pack whole GWAs; never lose a candidate or split an oversized GWA silently."""
    if type(limit) is not int or limit<1:raise ValueError('Invalid group limit')
    groups=defaultdict(list)
    for activity in activities:groups[activity['gwa_id']].append(activity)
    packed=[];current=[]
    for key in sorted(groups):
        rows=sorted(groups[key],key=lambda a:a['activity_id'])
        if len(rows)>limit:raise ValueError('GWA exceeds limit')
        if len(current)+len(rows)>limit:packed.append(current);current=[]
        current.extend(rows)
    if current:packed.append(current)
    return packed


def make_request(activities,evidence,rules,format_name='references'):
    if format_name not in FORMATS:raise ValueError('Unknown experimental format')
    ids=[a['activity_id'] for a in activities]
    if len(ids)!=len(set(ids)):raise ValueError('Duplicate activities')
    source_ids=[s['source_id'] for s in evidence]
    if len(source_ids)!=len(set(source_ids)):raise ValueError('Duplicate evidence')
    source_map={str(i):s for i,s in enumerate(evidence)}
    activity_map={str(i):a for i,a in enumerate(activities)}
    hierarchy={}
    for alias,a in activity_map.items():
        gwa=hierarchy.setdefault(a['gwa_id'],{'name':a['gwa_name'],'iwas':{}})
        iwa=gwa['iwas'].setdefault(a['iwa_id'],{'name':a['iwa_name'],'activities':[]})
        iwa['activities'].append([int(alias),a.get('dwa_name',a.get('wording'))])
    fields='activity_number, source_numbers, uncertainty_code, '
    if format_name=='quoted':fields+='exact_quote, brief_justification, '
    if format_name=='justified':fields+='brief_justification, '
    fields+='score'
    instructions=('\n\n### Experimental response format\nReturn JSON {"results": [...]} with one array per activity: ['+fields+']. '
        'Activity and source numbers are integers referring to this request only. Score is 1–5; null only for uninterpretable input. '
        'Source numbers must identify the permitted passages supplying the connection for every score 2–5. '
        'Use [] for score 1 when no connection exists. Uncertainty code is "", "scope", "action", "subject", "context", or "input". '
        'Score 3 requires a nonempty uncertainty code; null score requires "input". '
        'Express missing support in this format. Assess action, subject, outcome and scope for every DWA using its IWA. '
        'Return every activity number exactly once, no commentary or omitted low scores. Do not target a score distribution. ')
    if format_name!='references':instructions+='Write a brief factual justification of at most 20 words before the final score. '
    if format_name=='quoted':instructions+='Copy a short exact quote from a cited passage for scores 2–5; otherwise use an empty string. '
    user={'sources':[[int(k),s['text']] for k,s in source_map.items()],'gwas':hierarchy}
    request={'system':rules+instructions,'user':user,'format':format_name,'activity_map':activity_map,'source_map':source_map}
    request['request_id']=fingerprint(request)
    return request


def payload(request,max_tokens,thinking=False):
    if type(max_tokens) is not int or not 256<=max_tokens<=32768:raise ValueError('Invalid output cap')
    return {'model':'kimi-k2.6','thinking':{'type':'enabled' if thinking else 'disabled'},
            'max_completion_tokens':max_tokens,'response_format':{'type':'json_object'},
            'messages':[{'role':'system','content':request['system']},
                        {'role':'user','content':json.dumps(request['user'],ensure_ascii=False,separators=(',',':'))}]}


def validate(request,response):
    rows=response.get('results') if isinstance(response,dict) else None
    if not isinstance(rows,list):return ['results must be an array']
    errors=[];seen=[]
    width={'references':4,'justified':5,'quoted':6}[request['format']]
    for row in rows:
        if not isinstance(row,list) or len(row)!=width:errors.append('Invalid row shape');continue
        aid,refs,uncertainty=row[:3];score=row[-1]
        if type(aid) is not int or str(aid) not in request['activity_map']:errors.append('Unknown activity');continue
        seen.append(str(aid))
        if score is not None and (type(score) is not int or not 1<=score<=5):errors.append(f'{aid}: invalid score')
        if uncertainty not in UNCERTAINTY:errors.append(f'{aid}: invalid uncertainty')
        if score is None and uncertainty!='input':errors.append(f'{aid}: null score needs input flag')
        if score==3 and not uncertainty:errors.append(f'{aid}: score 3 needs uncertainty')
        if type(score) is int and score>=4 and uncertainty:errors.append(f'{aid}: high score conflicts with material uncertainty')
        valid_refs=isinstance(refs,list) and all(type(s) is int and str(s) in request['source_map'] for s in refs)
        if not valid_refs:errors.append(f'{aid}: unknown source')
        if type(score) is int and score>=2 and not refs:errors.append(f'{aid}: missing source')
        if request['format']!='references' and (not isinstance(row[-2],str) or not row[-2].strip()):errors.append(f'{aid}: missing justification')
        if request['format']=='quoted':
            quote=row[3]
            if not isinstance(quote,str):errors.append(f'{aid}: invalid quote')
            elif type(score) is int and score>=2 and (not quote.strip() or not valid_refs or not any(normalise(quote) in normalise(request['source_map'][str(s)]['text']) for s in refs)):
                errors.append(f'{aid}: quote not found in cited evidence')
    if len(seen)!=len(set(seen)) or set(seen)!=set(request['activity_map']):errors.append('Missing, duplicate or unexpected activities')
    return errors


def cost(input_tokens,output_tokens,batch=False):
    if min(input_tokens,output_tokens)<0:raise ValueError('Negative tokens')
    return round((input_tokens*.95+output_tokens*4)/1000000*(.6 if batch else 1),6)


def compare(request_a,response_a,request_b,response_b):
    for req,res in ((request_a,response_a),(request_b,response_b)):
        if validate(req,res):raise ValueError('Cannot compare invalid results')
    def index(req,res):return {req['activity_map'][str(row[0])]['activity_id']:row[-1] for row in res['results']}
    a,b=index(request_a,response_a),index(request_b,response_b)
    if set(a)!=set(b):raise ValueError('Different activity sets')
    changed=[{'activity_id':k,'a':a[k],'b':b[k]} for k in a if a[k]!=b[k]]
    return {'activities':len(a),'changed':changed,'crossed_score_3_boundary':sum((r['a'] is not None and r['a']>=3)!=(r['b'] is not None and r['b']>=3) for r in changed),
            'quality_status':'unestablished: agreement is not accuracy; human benchmark required'}
