"""Bounded Kimi adapter using standard HTTP; no automatic paid retries."""
import json
import time
import socket
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError


class ProviderError(RuntimeError):
    pass


def pilot_cost_estimate(input_tokens, output_limit):
    # Official platform.kimi.ai prices checked 2026-09-17; no cache discount assumed.
    return {'input_usd_per_million':3.0,'output_usd_per_million':15.0,
            'estimated_max_usd':round((input_tokens*3+output_limit*15)/1000000,6),
            'pricing_source':'https://platform.kimi.ai/', 'pricing_checked':'2026-09-17',
            'note':'Before tax; input count is estimated, output includes reasoning.'}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


def response_schema():
    text={'type':'string'}
    nullable={'type':['string','null']}
    match={'type':'string','enum':['supported','partial','unsupported','unclear']}
    def obj(properties):return {'type':'object','properties':properties,'required':list(properties),'additionalProperties':False}
    row=obj({'activity_id':text,'assessment_status':{'type':'string','enum':['assessed','unable_to_assess']},
             'score':{'type':['integer','null'],'minimum':1,'maximum':5},
             'evidence':{'type':'array','items':obj({'source_id':text,'quote':text})},
             'action_match':match,'subject_outcome_match':match,'scope_match':match,
             'rationale':text,'gap_or_scope_difference':nullable,'needs_human_review':{'type':'boolean'},'review_reason':nullable})
    return obj({'results':{'type':'array','items':row}})


def completion_payload(request,max_tokens=8192):
    if type(max_tokens) is not int or not 1024<=max_tokens<=16384:raise ValueError('Invalid pilot token ceiling')
    return {'model':'kimi-k3','reasoning_effort':'high','max_completion_tokens':max_tokens,
            'messages':[{'role':'system','content':request['system']},{'role':'user','content':json.dumps(request['user'],ensure_ascii=False)}],
            'response_format':{'type':'json_schema','json_schema':{'name':'activity_assessments','strict':True,'schema':response_schema()}}}


class KimiScorer:
    def __init__(self,key,base='https://api.moonshot.ai/v1',transport=None):
        if base not in ('https://api.moonshot.ai/v1','https://api.moonshot.cn/v1'):raise ValueError('Unapproved provider endpoint')
        if not key or not key.strip():raise ValueError('Missing provider key')
        self.key=key.strip();self.base=base;self.transport=transport

    def call(self,path,payload=None,timeout=45):
        if self.transport:return self.transport(path,payload)
        request=Request(self.base+path,data=json.dumps(payload).encode() if payload is not None else None,
                        headers={'Authorization':'Bearer '+self.key,'Content-Type':'application/json'})
        try:
            with build_opener(NoRedirect()).open(request,timeout=timeout) as response:return json.loads(response.read())
        except HTTPError as e:raise ProviderError('Provider HTTP '+str(e.code)) from None
        except (TimeoutError,socket.timeout):raise ProviderError('Provider response timed out; billing outcome is uncertain. Do not automatically retry.') from None
        except URLError as e:raise ProviderError('Provider transport failed ('+type(e.reason).__name__+'); outcome may be uncertain. Do not automatically retry.') from None
        except Exception as e:raise ProviderError('Provider response failed ('+type(e).__name__+'); outcome may be uncertain. Do not automatically retry.') from None

    def estimate(self,request,max_tokens=8192):
        payload=completion_payload(request,max_tokens)
        # Include schema as text in estimate input to account approximately for its overhead.
        messages=payload['messages']+[{'role':'system','content':json.dumps(payload['response_format'])}]
        value=self.call('/tokenizers/estimate-token-count',{'model':'kimi-k3','messages':messages})
        tokens=value.get('data',{}).get('total_tokens')
        if type(tokens) is not int or tokens<=0:raise ProviderError('Invalid token estimate')
        return {'estimated_input_tokens':tokens,'max_completion_tokens':max_tokens,'note':'Provider token estimate includes a textual schema allowance; final billed tokens may differ.'}

    def score(self,request,max_tokens=8192):
        start=time.monotonic()
        raw=self.call('/chat/completions',completion_payload(request,max_tokens),timeout=240)
        choice=(raw.get('choices') or [{}])[0]
        content=choice.get('message',{}).get('content') or ''
        try:response=json.loads(content)
        except (ValueError,TypeError):response={'unparsed_content':content}
        if not isinstance(response,dict):response={'unparsed_content':content}
        metadata={'provider':'moonshot','model':raw.get('model','kimi-k3'),'reasoning_effort':'high',
                  'provider_request_id':raw.get('id'),'finish_reason':choice.get('finish_reason'),
                  'usage':raw.get('usage',{}),'elapsed_seconds':round(time.monotonic()-start,2),'max_completion_tokens':max_tokens}
        if choice.get('finish_reason')!='stop':
            response={'unusable_response':response,'failure':'Provider did not finish normally'}
        response['_execution']=metadata
        return response
