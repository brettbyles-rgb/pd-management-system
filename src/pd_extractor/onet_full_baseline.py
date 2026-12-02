"""Full-format baseline transport and accounting helpers; no assignment writes."""
import json
from .kimi_scoring import response_schema


def full_payload(request):
    count=len(request['user']['activities'])
    schema=response_schema()
    # Moonshot rejects numeric constraints/enums on nullable unions. Keep the
    # transport nullable; the unchanged prompt and application validator enforce 1–5.
    schema['properties']['results']['items']['properties']['score']={'type':['integer','null']}
    return {'model':'kimi-k2.6','thinking':{'type':'disabled'},
            'max_completion_tokens':256+220*count,
            'messages':[{'role':'system','content':request['system']},
                        {'role':'user','content':json.dumps(request['user'],ensure_ascii=False)}],
            'response_format':{'type':'json_schema','json_schema':{'name':'activity_assessments','strict':True,'schema':schema}}}


def price(usage,batch=True):
    """Published K2.6 USD price, before tax; cache accounting where reported."""
    prompt=usage['prompt_tokens'];completion=usage['completion_tokens']
    cached=usage.get('prompt_tokens_details',{}).get('cached_tokens',usage.get('cached_tokens',0)) or 0
    if any(type(n) is not int or n<0 for n in (prompt,completion,cached)) or cached>prompt:raise ValueError('Invalid usage')
    return round(((prompt-cached)*.95+cached*.16+completion*4)/1000000*(.6 if batch else 1),8)


def decode_result(line):
    envelope=line.get('response') or {}
    raw=envelope.get('body') or {}
    choice=(raw.get('choices') or [{}])[0]
    content=choice.get('message',{}).get('content') or ''
    try:response=json.loads(content)
    except (TypeError,ValueError):response={'unparsed_content':content}
    if not isinstance(response,dict):response={'unparsed_content':content}
    if envelope.get('status_code')!=200 or choice.get('finish_reason')!='stop':
        response={'unusable_response':response,'failure':'Incomplete or failed provider response'}
    response['_execution']={'provider':'moonshot','model':raw.get('model','kimi-k2.6'),
                            'thinking':'disabled','transport':'batch','provider_request_id':raw.get('id'),
                            'finish_reason':choice.get('finish_reason'),'http_status':envelope.get('status_code'),
                            'usage':raw.get('usage',{})}
    return response
