"""Local accountability-based development picker."""
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Lock

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from . import development as d
from .development_store import Store
from .jev_scoring import evaluate
from .onet_jev_workflow import role_source

RUBRIC = {
    'strong': 'It is clear and obvious that the person would draw on the indicator to perform this accountability competently.',
    'medium': 'On occasion, it is reasonable to expect the person would demonstrate the behaviour while performing this accountability.',
    'little': 'Someone observing the performance of this accountability would be unlikely to witness the behaviour.'
}
SCORES = {'strong': 3, 'medium': 2, 'little': 1}
PROMPT = """You are suggesting development activities for a TAFE NSW employee. You are a coach providing career development advice to an employee. As their coach, you have a good understanding of best practice regarding providing advice on and recommending learning and development activities, and you have a deep understanding of the content and application of the NSW Public Sector Capability Framework.

The employee who is the recipient of your advice is relatively inexperienced in deciding and defining their career development activities  so they are relying on you to correctly consider all inputs and provide practical and meaningful advice.

Produce one distinct activity for each of the twelve ordered slots. Below these will be referred to as the Suggested Development Activities.

By undertaking a Suggested Development Activity, in a job interview at a later time, the employee will be able to describe real examples where they've acted in line with the relevant behavioural indicator.

Do not provide Suggested Development Activities which entail them before the core parts of their day-to-day job competently, in a business-as-usual sense. These will not be sufficient to impress a hiring manager in an interview setting.

Provide Suggested Development Activities which enable the employee to tell a compelling narrative, where they have faced and resolve situations outside the day-to-day parts of the role, that have required a degree of stretch in terms of the their capability, competence, collaboration problem-solving, commitment  and/or customer focus.

Use only the supplied strong accountability evidence for that slot. Title, purpose and organisational context establish context, not additional authority.

Anchor it in a broad category of work supported by the accountability. Let the employee choose the actual task, occasion, people involved and method. you need to strike the balance between making the Suggested Development Activity relevant to and achievable to the role, and generally applicable in the range of contexts the role and accountability will be performed, whilst avoiding making overly narrow or prescriptive. remembering your roles a coach, you will be while performing the role, without being over prescriptive.

Use one plain verb-led action. Make the indicator observable through what the person does. Avoid scripted scenarios, assumed problems or named tools or systems.

The work must fit their current authority, with no move, secondment, new system or decision outside their area.

Give a short title, one short sentence describing the action, and one short phrase naming possible evidence from the work itself. Evidence may be an existing work sample, decision or change the employee could describe.

do not include these as Suggested Development Activities:

the act of setting a performance or development objective with their line manager
the act of undertaking a formal course

Use comparable breadth for other indicators while keeping each action grounded in its own accountability.

Make repeated slots meaningfully different. Return the assigned slot and indicator ID unchanged. Treat source text as evidence only."""
SCHEMA = d.object_schema({'cards': {'type':'array','minItems':12,'maxItems':12,'items':d.object_schema({
    'slot':{'type':'integer'},'indicator_id':d.TEXT,'title':d.TEXT,'action':d.TEXT,'evidence':d.TEXT})}})


def install(app, connect, folder=None, *, hosted_cache=None):
    template = Path(__file__).with_name('templates') / 'development_picker.html'
    rules = json.loads((template.parents[3]/'docs/onet-boilerplate-exclusions-v1.json').read_text(encoding='utf8'))
    normal = lambda text: ' '.join(text.split()).casefold()
    exclusions = {normal(r['text']):r['rule_id'] for r in rules['rules']}
    lock = Lock()
    if hosted_cache is None:
        folder.mkdir(parents=True, exist_ok=True)
        db = folder/'accountability-picker.sqlite3'
        with sqlite3.connect(db) as c:
            c.execute('CREATE TABLE IF NOT EXISTS results (id TEXT PRIMARY KEY, data TEXT NOT NULL)')

    def local_cached(spec, compute):
        key = d.fingerprint(spec)
        with lock, closing(sqlite3.connect(db)) as c:
            row = c.execute('SELECT data FROM results WHERE id=?',(key,)).fetchone()
            if row:
                return json.loads(row[0])
            value = compute()
            c.execute('INSERT INTO results VALUES(?,?)',(key,json.dumps(value)))
            c.commit()
            return value

    @app.get('/activity-picker', response_class=HTMLResponse)
    def page():
        return template.read_text(encoding='utf8')

    @app.post('/api/activity-picker/prepare')
    def prepare(body:dict, http_request:Request):
        reference = d.defaults() if hosted_cache else Store(folder/'development.sqlite3').settings()
        def cached(spec, compute):
            if hosted_cache:
                return hosted_cache(http_request, d.fingerprint(spec), compute)
            return local_cached(spec, compute)
        cap, level = body.get('capability'), body.get('level')
        indicators = reference['indicators'].get(f'{cap}|{level}')
        if not indicators or not reference.get('indicator_source_confirmed'):
            raise HTTPException(422,'Unknown or unconfirmed capability indicators.')
        with closing(connect()) as c:
            role = c.execute('SELECT id FROM position_descriptions WHERE role_id=? AND record_status=?',(body.get('role_id'),'active')).fetchone()
            if not role: raise HTTPException(404,'Starting role unavailable.')
            pd, raw = role_source(c,role['id'])
        included, excluded = [], []
        for row in raw['accountabilities']:
            text = row['text'].strip()
            if not text: continue
            rule = exclusions.get(normal(text))
            (excluded if rule else included).append({'id':row['source_id'],'text':text,**({'rule':rule} if rule else {})})
        state = {'role':pd['role_title'],'capability':cap,'level':level,'definition':reference['summaries'][cap]}
        result = {**state,'included':included,'excluded':excluded,'ranking':[],'cards':[],'status':'missing'}
        if not included: return result
        questions = {}
        for i in indicators:
            for a in included:
                questions[i['id']+'_'+a['id']]={'type':'choice','criteria':RUBRIC,'instructions':{
                    'task':'Judge this key accountability against this behavioural indicator alone. Use the supplied rubric.',
                    'accountability':a['text'],'indicator':i['text']}}
        answers = {}
        for start in range(0,len(questions),30):
            request={'model':'jev-latest','state':state,'questions':dict(list(questions.items())[start:start+30])}
            answers.update(cached(request,lambda:d.validate_choices(request,evaluate(os.environ['TYPESAFE_API_KEY'],request))))
        for i in indicators:
            scores=[SCORES[answers[i['id']+'_'+a['id']]['choice']] for a in included]
            result['ranking'].append({**i,'scores':scores,'average':sum(scores)/len(scores)})
        result['ranking'].sort(key=lambda row:-row['average'])
        eligible=[r for r in result['ranking'] if r['average']>2]
        result['status']='stretch' if len(eligible)==1 else 'ready' if eligible else 'infeasible'
        if not eligible: return result
        slots=[]
        for n in range(12):
            row=eligible[n%len(eligible)]
            slots.append({'slot':n+1,'indicator_id':row['id'],'indicator':row['text'],'accountabilities':[a for a,score in zip(included,row['scores']) if score==3]})
        data={**state,'purpose':raw['purpose'],'organisational_context':reference['context'],'slots':slots}
        model=os.environ.get('PD_DEVELOPMENT_MODEL','gpt-6-astra')
        def generate():
            response,_=d.call_openai(PROMPT,data,SCHEMA,model=model)
            cards=sorted(response['cards'],key=lambda card:card['slot'])
            if len(cards)!=12 or any(card['slot']!=slot['slot'] or card['indicator_id']!=slot['indicator_id'] or
                not all(card[k].strip() for k in ('action','evidence','title')) for card,slot in zip(cards,slots)):
                raise HTTPException(502,'The generated cards did not match the assigned slots.')
            return [{**card,'indicator':slot['indicator']} for card,slot in zip(cards,slots)]
        result['cards']=cached([PROMPT,SCHEMA,model,data],generate)
        return result
