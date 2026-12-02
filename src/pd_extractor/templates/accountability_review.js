/* Presentation-only choices. No provider calls and no database mutations. */
let dwaLinks = {}, linkRun = null;
let reviewSetupRun = null, editingItem = null;
async function loadDwaLinks(id) {
  if (linkRun === id) return;
  const response = await api('runs/' + id + '/dwa-links');
  dwaLinks = response.tasks;
  linkRun = id;
}
function drafts() {
  try { return JSON.parse(localStorage.getItem('accountability-trial-' + assessment.id) || '{}'); }
  catch { return {}; }
}
function saveDraft(tid, change) {
  const d = drafts(); d[tid] = {...d[tid], ...change};
  localStorage.setItem('accountability-trial-' + assessment.id, JSON.stringify(d));
}
function manualDrafts() {
  try {return JSON.parse(localStorage.getItem('accountability-manual-'+assessment.id)||'{}');}
  catch {return {};}
}
function manualItemKey(item) {return item.trial_key || item.type+':'+item.onet_id;}
function manualDraftKey(item) {return item.trial_key || (item.type==='task'?item.onet_id:'dwa:'+item.onet_id);}
function storeManualItem(item, accountabilityIds, origin) {
  const all=manualDrafts(), key=manualItemKey(item), previous=all[key];
  const valid=new Set(assessment.payload.role.accountabilities.map(a=>a.id));
  all[key]={...item,accountability_ids:[...new Set(accountabilityIds)].filter(id=>valid.has(id)),
    origins:[...new Set([...(previous?.origins||[]),origin].filter(Boolean))],assessed:false};
  localStorage.setItem('accountability-manual-'+assessment.id,JSON.stringify(all));
}
function pairChoices() {
  try { return JSON.parse(localStorage.getItem('accountability-choices-' + assessment.id) || '{}'); }
  catch { return {}; }
}
function pairKey(aid, tid) { return JSON.stringify([aid, tid]); }
function trialHighlights() {
  try { return JSON.parse(localStorage.getItem('accountability-highlights-'+assessment.id)||'[]'); }
  catch { return []; }
}
function changeHighlightRanges(ranges, h, clear) {
  if (clear) return ranges.flatMap(x => x.id!==h.id || x.end<=h.start || x.start>=h.end ? [x] :
    [...(x.start<h.start?[{...x,end:h.start}]:[]),...(x.end>h.end?[{...x,start:h.end}]:[])]);
  const merged=[];
  for (const x of ranges.filter(x=>x.id===h.id).concat(h).sort((a,b)=>a.start-b.start)) {
    const prev=merged.at(-1);
    if(prev && x.start<=prev.end) prev.end=Math.max(prev.end,x.end); else merged.push({...x});
  }
  return ranges.filter(x=>x.id!==h.id).concat(merged);
}
function editHighlight(aid, clear) {
  const sel=getSelection();
  if(!sel.rangeCount || sel.isCollapsed) { alert('Select words within this accountability or primary purpose first.'); return; }
  const range=sel.getRangeAt(0), node=range.startContainer.nodeType===3?range.startContainer.parentElement:range.startContainer;
  const passage=node.closest('[data-highlight-text]');
  if(!passage || passage.dataset.highlightText!==String(aid) || !passage.contains(range.endContainer)) { alert('Select words within this one passage.'); return; }
  const prefix=range.cloneRange();prefix.selectNodeContents(passage);prefix.setEnd(range.startContainer,range.startOffset);
  const start=Array.from(prefix.toString()).length, end=start+Array.from(range.toString()).length;
  localStorage.setItem('accountability-highlights-'+assessment.id,JSON.stringify(changeHighlightRanges(trialHighlights(),{id:aid,start,end},clear)));
  sel.removeAllRanges();renderResults();
}
function accountabilityTitle(a) {
  const wrap=el('div',undefined,'accountability-title'),title=el('h3');
  if(a.id==='PURPOSE')wrap.append(el('span','Primary purpose','eyebrow'));
  title.dataset.highlightText=a.id;
  const chars=Array.from(a.text);let at=0;
  for(const h of trialHighlights().filter(h=>h.id===a.id).sort((x,y)=>x.start-y.start)) {
    title.append(document.createTextNode(chars.slice(at,h.start).join('')),el('mark',chars.slice(h.start,h.end).join('')));at=h.end;
  }
  title.append(document.createTextNode(chars.slice(at).join('')));wrap.append(title);
  const controls=el('div',undefined,'highlight-controls');
  for(const [label,clear] of [['Highlight selected text',false],['Clear highlight',true]]) {
    const control=button(label,()=>editHighlight(a.id,clear));
    control.onmousedown=e=>e.preventDefault();controls.append(control);
  }
  wrap.append(controls);return wrap;
}
function earlierTaskSelection(aid, tid, selections) {
  const rows=assessment.payload.role.accountabilities, index=rows.findIndex(a=>a.id===aid);
  const item=selections.find(x=>x.type==='task' && x.onet_id===tid);
  return item && rows.slice(0,index).find(a=>item.accountability_ids.includes(a.id));
}
function activitySelectionIndex(choices, old) {
  const tasks=new Map(assessment.payload.tasks.map(t=>[t.id,t]));
  const groups=new Map(assessment.payload.role.accountabilities.map(a=>[a.id,[]]));
  for(const job of assessment.jobs) if(job.state==='complete') groups.get(job.meta.accountability_id)?.push(job);
  const first=new Map(), positions=new Map();
  for(const jobs of groups.values()){
    jobs.sort((x,y)=>tasks.get(x.meta.task_id).rank-tasks.get(y.meta.task_id).rank ||
      y.result.score-x.result.score || tasks.get(x.meta.task_id).number.localeCompare(tasks.get(y.meta.task_id).number));
    for(const {meta} of jobs){
      const key=pairKey(meta.accountability_id,meta.task_id), position=positions.size;
      positions.set(key,position);
      const choice=currentChoice(meta.accountability_id,meta.task_id,choices,old);
      if(choice.startsWith('dwa:')&&!first.has(choice))first.set(choice,{meta,position});
    }
  }
  return (aid,tid,did)=>{
    const selected=first.get('dwa:'+did);
    return selected && selected.position<positions.get(pairKey(aid,tid)) ? selected.meta : null;
  };
}
function currentChoice(aid, tid, choices, oldDrafts) {
  return choices[pairKey(aid, tid)] ?? (oldDrafts[tid]?.selected ? 'task' : '');
}
function choose(aid, tid, value, focusId) {
  const choices = pairChoices(); choices[pairKey(aid, tid)] = value;
  localStorage.setItem('accountability-choices-' + assessment.id, JSON.stringify(choices));
  renderResults();
  if (focusId) document.getElementById(focusId)?.focus({preventScroll:true});
}
function resolvedSelections() {
  if (!assessment) return [];
  const choices = pairChoices(), old = drafts(), output = new Map();
  for (const j of assessment.jobs.filter(j => j.state === 'complete')) {
    const aid = j.meta.accountability_id, tid = j.meta.task_id;
    const choice = currentChoice(aid, tid, choices, old);
    const task = assessment.payload.tasks.find(t => t.id === tid);
    if (!task || !aid) continue;
    let entry;
    if (choice === 'task') {
      const existing = cat.find(c => c.task_id === tid);
      entry = {type:'task', onet_id:tid, catalogue_id:existing?.id ?? null,
        label:old[tid]?.label ?? labelMap[tid] ?? existing?.label ?? task.text,
        notes:old[tid]?.notes ?? '', original:task.text,
        accountability_ids:[], assessed_accountability_ids:[], source_task_ids:[], assessed:true};
    } else if (choice.startsWith('dwa:')) {
      const dwa = (dwaLinks[tid] || []).find(d => 'dwa:' + d.id === choice);
      if (!dwa) continue;
      entry = {type:'activity', onet_id:dwa.id, catalogue_id:dwa.catalogue_id,
        label:old['dwa:'+dwa.id]?.label ?? dwa.label, notes:old['dwa:'+dwa.id]?.notes ?? '', original:dwa.original,
        accountability_ids:[], assessed_accountability_ids:[], source_task_ids:[], assessed:false};
    } else continue;
    const key = entry.type + ':' + entry.onet_id;
    if (!output.has(key)) output.set(key, entry);
    const saved = output.get(key);
    if (!saved.accountability_ids.includes(aid)) saved.accountability_ids.push(aid);
    if (!saved.source_task_ids.includes(tid)) saved.source_task_ids.push(tid);
    if(entry.assessed&&!saved.assessed_accountability_ids.includes(aid))saved.assessed_accountability_ids.push(aid);
  }
  for(const item of Object.values(manualDrafts())){
    const key=manualItemKey(item), draftKey=manualDraftKey(item);
    const entry={...item,label:old[draftKey]?.label??item.label,notes:old[draftKey]?.notes??item.notes??'',
      accountability_ids:[...item.accountability_ids],assessed_accountability_ids:[],source_task_ids:[],manual:true,assessed:false};
    if(!output.has(key))output.set(key,entry);
    else{
      const saved=output.get(key);saved.manual=true;saved.origins=item.origins;saved.dwas=item.dwas;
      for(const aid of item.accountability_ids)if(!saved.accountability_ids.includes(aid))saved.accountability_ids.push(aid);
    }
  }
  return [...output.values()];
}
function choiceControl(aid, tid, value, text, current) {
  const label = el('label', undefined, 'choice-control');
  const input = el('input'); input.type = 'checkbox';
  input.name = pairKey(aid, tid);
  input.id = 'choice-' + encodeURIComponent(pairKey(aid, tid) + value);
  input.value = value; input.checked = current === value;
  input.onchange = () => guard(() => choose(aid, tid, input.checked ? value : '', input.id));
  label.append(input, document.createTextNode(text));
  return label;
}
function appendWording(parent, label, original, notes='') {
  const changed = label.trim() !== original.trim();
  parent.append(el('p', label, 'option-wording' + (changed ? ' alternate-label' : '')));
  if (changed) parent.append(el('p', original, 'original-wording'));
  if (notes) parent.append(el('p', notes, 'label-notes'));
}
function openLabelEditor(key, label, original) {
  editingItem = {key, original};
  $('edit-original').textContent = original;
  $('edit-label').value = label;
  $('edit-notes').value = drafts()[key]?.notes || '';
  $('label-editor').showModal(); $('edit-label').focus();
}
function saveLabelEditor() {
  if (!editingItem) return;
  const label = $('edit-label').value.trim() || editingItem.original;
  saveDraft(editingItem.key, {label, notes:$('edit-notes').value.trim()});
  $('label-editor').close(); editingItem = null; renderResults();
}
function removeSelection(type, id, trialKey) {
  if(trialKey){const manual=manualDrafts();delete manual[trialKey];localStorage.setItem('accountability-manual-'+assessment.id,JSON.stringify(manual));renderResults();return;}
  const choices = pairChoices(), old = drafts();
  for (const j of assessment.jobs.filter(j=>j.state==='complete')) {
    const aid=j.meta.accountability_id, tid=j.meta.task_id;
    const current=currentChoice(aid,tid,choices,old);
    if ((type==='task' && tid===id && current==='task') || (type==='activity' && current==='dwa:'+id))
      choices[pairKey(aid,tid)]='none';
  }
  localStorage.setItem('accountability-choices-'+assessment.id,JSON.stringify(choices));
  const manual=manualDrafts();delete manual[type+':'+id];
  localStorage.setItem('accountability-manual-'+assessment.id,JSON.stringify(manual));
  renderResults();
}
function matchAnchor(aid,tid) { return 'match-'+encodeURIComponent(pairKey(aid,tid)); }
function jumpToMatch(aid,tid) {
  let node=document.getElementById(matchAnchor(aid,tid));
  if(!node){$('threshold').value='0';renderResults();node=document.getElementById(matchAnchor(aid,tid));}
  node?.scrollIntoView({behavior:'smooth',block:'center'});
  node?.focus({preventScroll:true});
}
function renderSelectionPanel(selected) {
  $('selected-count').textContent='Selected '+selected.length;
  const list=$('selected-list'); list.replaceChildren();
  if(!selected.length){list.append(el('p','Your task and activity choices will appear here for a final review.','muted'));return;}
  const groups=new Map();
  for(const item of selected){
    const linked=(item.type==='activity' ? (dwaLinks[item.source_task_ids[0]]||[]).find(d=>d.id===item.onet_id) : (dwaLinks[item.onet_id]||[])[0]) || item.dwas?.[0];
    const key=linked?.id||'other';
    if(!groups.has(key))groups.set(key,{title:linked?.original||'Other tasks',items:[]});
    groups.get(key).items.push(item);
  }
  for(const group of groups.values()){
    const box=el('div',undefined,'selection-group'); box.append(el('h3',group.title));
    for(const item of group.items){
      const card=el('div',undefined,'selected-item');
      const remove=button('×',()=>removeSelection(item.type,item.onet_id,item.trial_key),'remove-selection');
      remove.setAttribute('aria-label','Remove '+item.label+' from all accountabilities');
      remove.title='Remove this selection from all accountabilities';
      card.append(remove,el('p',item.label,'selected-wording'+(item.original && item.label.trim()!==item.original.trim()?' alternate-label':'')));
      card.append(el('small',(item.type==='task'?'Task ':'DWA ')+item.onet_id+(item.type==='activity'?' · not scored':'')));
      if(item.manual)card.append(el('p',item.assessed?'Includes manual additions':'Manual selection · not scored','muted'));
      const links=el('details');links.append(el('summary','Link / check · '+item.accountability_ids.length));
      for(const aid of item.accountability_ids){
        const a=assessment.payload.role.accountabilities.find(a=>a.id===aid);
        const tid=item.source_task_ids.find(t=>currentChoice(aid,t,pairChoices(),drafts())===(item.type==='task'?'task':'dwa:'+item.onet_id));
        links.append(el('p',a?.text||aid,'muted'));
        if(tid)links.append(button('View match',()=>jumpToMatch(aid,tid)));
      }
      if(!item.accountability_ids.length)links.append(el('p','Role-level selection. No accountability linked yet.','muted'));
      if(item.origins?.length)links.append(el('p','Added from: '+item.origins.join('; '),'muted'));
      const manual=manualDrafts()[item.type+':'+item.onet_id];
      if(manual)links.append(button('Edit manual links / wording',()=>openManualAssignment(manual)));
      card.append(links);box.append(card);
    }
    list.append(box);
  }
}
function scoringCoverage(jobs) {
  const counts = {};
  for (const job of jobs) counts[job.state] = (counts[job.state] || 0) + 1;
  const completed = counts.complete || 0;
  const remaining = jobs.length - completed;
  const states = Object.entries(counts).filter(([state]) => state !== 'complete')
    .map(([state, count]) => count + ' ' + state).join(' · ');
  return {completed, total: jobs.length, remaining,
    text: completed + '/' + jobs.length + ' comparisons returned scores' + (states ? ' · ' + states : '')};
}

function renderResults() {
  if (!assessment) return;
  $('labels').disabled = assessment.kind !== 'assessment';
  $('compare').disabled = assessment.kind !== 'assessment';
  $('results-panel').hidden = false;
  $('results').replaceChildren();
    if (assessment.payload.authorized_retries?.some(r => r.prior_billing_unknown)) {
      $('results').append(el('p', 'This trial includes an authorised retry of unresolved comparisons. Displayed token-priced usage excludes any unconfirmed charges from the earlier attempts.', 'muted'));
    }
    const coverage = scoringCoverage(assessment.jobs);
    if (coverage.remaining) $('results').append(el('p',
      'Assessment incomplete: ' + coverage.text + '. Missing scores are not rejected matches. Changing the score filter cannot reveal comparisons without a returned score. Uncertain requests are not automatically retried.', 'review-intro'));
  const old = drafts(), choices = pairChoices(), threshold = Number($('threshold').value);
  $('purpose-note').textContent=assessment.payload.role.accountabilities.some(a=>a.id==='PURPOSE')?'Primary purpose is included as a separately scored matching row.':'This saved run predates purpose matching. Its primary purpose was context only; new runs include it as a separate matching row.';
  const selected = resolvedSelections();
  renderSelectionPanel(selected);
  if (reviewSetupRun !== assessment.id) {
    if ($('setup-panel')) $('setup-panel').open=false;
    reviewSetupRun=assessment.id;
  }
  const tasksCount = selected.filter(x => x.type === 'task').length;
  const activitiesCount = selected.filter(x => x.type === 'activity').length;
  $('choice-summary').textContent = tasksCount + ' tasks · ' + activitiesCount + ' broader activities selected in this trial. Selections are retained when you change the score filter.';
    if(typeof renderCommonItems==='function')renderCommonItems();
    if(typeof renderManualSelections==='function')renderManualSelections();
  const priorActivityFor=activitySelectionIndex(choices,old);
  const taskMap=new Map(assessment.payload.tasks.map(t=>[t.id,t]));
  for (const a of assessment.payload.role.accountabilities) {
    const section = el('section', undefined, 'accountability-group');
    const heading = el('div', undefined, 'accountability-heading');
      const allJobs = assessment.jobs.filter(j => j.meta.accountability_id === a.id);
      const rowCoverage = scoringCoverage(allJobs);
      const jobs = allJobs.filter(j => j.state === 'complete' && j.result.score >= threshold);
    jobs.sort((x,y) => taskMap.get(x.meta.task_id).rank - taskMap.get(y.meta.task_id).rank || y.result.score - x.result.score || taskMap.get(x.meta.task_id).number.localeCompare(taskMap.get(y.meta.task_id).number));
    heading.append(accountabilityTitle(a), el('span', jobs.length + (jobs.length === 1 ? ' match' : ' matches'), 'match-count'));
    section.append(heading);
      section.append(el('p', rowCoverage.text, 'muted'));
      if (!jobs.length) section.append(el('p', rowCoverage.completed === 0
        ? 'No scores returned for this statement yet. Its task matches cannot be evaluated from this run.'
        : rowCoverage.remaining
          ? 'No matches at this threshold among the returned scores. Other comparisons are unresolved.'
          : 'All comparisons returned scores; none meet this threshold.', 'muted'));
    for (const j of jobs) {
      const t = taskMap.get(j.meta.task_id), existing = cat.find(c => c.task_id === t.id);
      const label = old[t.id]?.label ?? labelMap[t.id] ?? existing?.label ?? t.text;
      const current = currentChoice(a.id, t.id, choices, old), dwas = dwaLinks[t.id] || [];
      const row = el('article', undefined, 'comparison-row');
      row.id=matchAnchor(a.id,t.id); row.tabIndex=-1;
      row.setAttribute('aria-label', 'Task ' + t.number + ' and linked broader activities');
      const grid = el('div', undefined, 'comparison-grid');
      const taskSide = el('div', undefined, 'comparison-side task-side' + (current === 'task' ? ' chosen' : ''));
      const earlier=earlierTaskSelection(a.id,t.id,selected);
      if(earlier) {
        taskSide.classList.add('already-selected');
        const notice=el('div',undefined,'duplicate-notice');
        notice.append(el('span','Already selected above'),button('View selection',()=>jumpToMatch(earlier.id,t.id)));
        taskSide.append(notice);
      }
      const taskHeading = el('div', undefined, 'option-heading');
      taskHeading.append(el('span', 'TASK ' + t.number, 'eyebrow'), el('span', j.result.score + '/5 match', 'score'));
      taskSide.append(taskHeading);
      appendWording(taskSide,label,t.text,old[t.id]?.notes);
      taskSide.append(el('p','O*NET task '+t.id+(existing?' · Catalogue '+existing.id:''),'item-id'));
      taskSide.append(el('p', existing ? (existing.retired ? 'Retired catalogue item · trial only' : 'In your catalogue') : 'New catalogue candidate', 'catalogue-status'));
      if (j.meta.baseline_score !== undefined) taskSide.append(el('p', j.meta.baseline_model + ': ' + j.meta.baseline_score + '/5', 'muted'));
      taskSide.append(choiceControl(a.id, t.id, 'task', 'Use task', current));
      taskSide.append(button('Edit label / notes',()=>openLabelEditor(t.id,label,t.text)));
      const source=el('details',undefined,'wording-details');source.append(el('summary','Source occupations'),el('p',t.sources.join(' · '),'muted'));taskSide.append(source);
      const dwaSide = el('div', undefined, 'comparison-side dwa-side');
      const dwaHeading = el('div', undefined, 'option-heading');
      dwaHeading.append(el('span', 'LINKED BROADER ' + (dwas.length === 1 ? 'ACTIVITY' : 'ACTIVITIES'), 'eyebrow'), el('span', 'Not scored', 'unscored'));
      dwaSide.append(dwaHeading);
      if (!dwas.length) dwaSide.append(el('p', 'No linked DWA in the loaded O*NET reference.', 'muted'));
      for (const dwa of dwas) {
        const option = el('div', undefined, 'dwa-option' + (current === 'dwa:' + dwa.id ? ' chosen' : ''));
        const priorActivity=priorActivityFor(a.id,t.id,dwa.id);
        if(priorActivity) {
          option.classList.add('already-selected');
          const notice=el('div',undefined,'duplicate-notice');
          notice.append(el('span','Already selected above'),button('View selection',()=>jumpToMatch(priorActivity.accountability_id,priorActivity.task_id)));
          option.append(notice);
        }
        const label=old['dwa:'+dwa.id]?.label ?? dwa.label;
        appendWording(option,label,dwa.original,old['dwa:'+dwa.id]?.notes);
        option.append(el('p','DWA '+dwa.id+(dwa.catalogue_id?' · Catalogue '+dwa.catalogue_id:''),'item-id'));
        option.append(el('p', dwa.catalogue_id ? (dwa.retired ? 'Retired catalogue item · trial only' : 'In your catalogue') : 'New catalogue candidate', 'catalogue-status'));
        option.append(choiceControl(a.id, t.id, 'dwa:' + dwa.id, 'Use broader activity', current));
        option.append(button('Edit label / notes',()=>openLabelEditor('dwa:'+dwa.id,label,dwa.original))); dwaSide.append(option);
      }
      grid.append(taskSide, dwaSide); row.append(grid);
      section.append(row);
    }
    $('results').append(section);
  }
}
