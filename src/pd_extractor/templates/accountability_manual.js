/* Read-only picker; assignments live solely in per-trial browser storage. */
let manualOwner=null, manualOrigin='Catalogue search', manualEditing=null;
let manualReferences=[], manualOffset=0, manualQuery='', manualSource='catalogue', manualGeneration=0;
let commonItems=null, commonLoading=false;
const commonOpen={interpersonal:true,leadership:true};
function renderCommonItems(){
  const section=el('section',undefined,'manual-selected');
  section.append(el('h3','Always consider'),el('p','Your catalogue’s interpersonal and leadership items. Select those relevant to this role; these items are not AI scored.','muted'));
  $('results').append(section);
  if(!commonItems){
    section.append(el('p','Loading interpersonal and leadership items…','muted'));
    if(!commonLoading){commonLoading=true;api('manual/common').then(data=>{commonItems=data;renderResults();}).catch(e=>{section.append(el('p',e.message,'error'));}).finally(()=>{commonLoading=false;});}
    return;
  }
  const selected=resolvedSelections();
  for(const group of ['interpersonal','leadership']){
    const title=group==='interpersonal'?'Interpersonal work':'Leadership work';
    const details=el('details');details.open=commonOpen[group];details.ontoggle=()=>{commonOpen[group]=details.open;};
    details.append(el('summary',title+' · '+commonItems[group].length));
    for(const item of commonItems[group]){
      const existing=selected.find(x=>manualItemKey(x)===manualItemKey(item));
      const row=el('article',undefined,'manual-item');
      const cb=el('input');cb.type='checkbox';cb.checked=!!existing;cb.setAttribute('aria-label','Select '+item.label);
      cb.onchange=()=>{if(cb.checked)storeManualItem(item,[],title);else removeSelection(item.type,item.onet_id,item.trial_key);renderResults();};
      row.append(cb);
      const draft=drafts()[manualDraftKey(item)]||{};
      appendWording(row,draft.label??item.label,item.original,draft.notes??item.notes);
      row.append(el('p',(item.type==='task'?'Task ':'DWA ')+item.onet_id+' · Catalogue '+item.catalogue_id,'item-id'));
      row.append(button('Edit label / notes / links',()=>openManualAssignment(item,title)));
      details.append(row);
    }
    section.append(details);
  }
}
async function openManualPicker(mode='search'){
  if(!assessment)return;
  if(manualOwner!==assessment.id){
    manualOwner=assessment.id;$('manual-query').value='';$('manual-results').replaceChildren();
    $('reference-filter').value='';$('reference-results').replaceChildren();
    const response=await api('manual/references');
    manualReferences=response.roles.filter(r=>r.pd_id!==assessment.payload.role.id);
    $('reference-snapshot').textContent='Completed-role snapshot: '+new Date(response.as_of).toLocaleString();
    referenceOptions();
  }
  setManualTab(mode);$('manual-picker').showModal();
}
function setManualTab(mode){
  $('manual-search-pane').hidden=mode!=='search';$('manual-reference-pane').hidden=mode!=='references';
  $('manual-search-tab').setAttribute('aria-pressed',String(mode==='search'));
  $('manual-reference-tab').setAttribute('aria-pressed',String(mode==='references'));
}
function referenceOptions(){
  const q=$('reference-filter').value.trim().toLowerCase();
  for(const id of ['reference-one','reference-two']){
    const select=$(id),old=select.value;select.replaceChildren();
    const none=el('option','Choose a completed role');none.value='';select.append(none);
    for(const r of manualReferences.filter(r=>(r.number+' '+r.title).toLowerCase().includes(q)||r.id===old)){
      const opt=el('option',r.number+' · '+r.title+' · '+r.count+' selections');opt.value=r.id;select.append(opt);
    }
    select.value=old;
  }
}
function manualItemCard(item, origin){
  const card=el('article',undefined,'manual-item');
  const existing=resolvedSelections().find(x=>manualItemKey(x)===manualItemKey(item));
  appendWording(card,item.label,item.original);
  card.append(el('p',(item.type==='task'?'Task ':'DWA ')+item.onet_id+(item.catalogue_id?' · Catalogue '+item.catalogue_id:' · New catalogue candidate'),'item-id'));
  if(item.retired)card.append(el('p','Retired catalogue item. Adding here is a trial choice only; it will not restore the catalogue entry.','notice'));
  if(origin.startsWith('Reference'))card.append(el('p',origin,'muted'));
  if(existing)card.append(el('p','Already selected in this trial. Additional manual links will merge with it.','muted'));
  card.append(button(existing?'Review / add manual links':'Add to trial',()=>openManualAssignment(item,origin)));
  return card;
}
async function searchManual(source='catalogue',more=false){
  const query=$('manual-query').value.trim();
  const generation=++manualGeneration,owner=assessment.id;
  if(!more){manualOffset=0;manualQuery=query;manualSource=source;$('manual-results').replaceChildren();}
  else if(query!==manualQuery||source!==manualSource)return;
  $('manual-more').hidden=true;
  if(!query){$('manual-status').textContent='Enter wording, a label or an identifier.';return;}
  $('manual-status').textContent='Searching…';
  const response=await api('manual/search?q='+encodeURIComponent(query)+'&source='+source+'&offset='+manualOffset);
  if(generation!==manualGeneration||owner!==assessment.id)return;
  for(const item of response.items)$('manual-results').append(manualItemCard(item,source==='onet'?'Full O*NET search':'Catalogue search'));
  manualOffset+=response.items.length;
  $('manual-status').textContent='Showing '+manualOffset+' of '+response.total+' matches in '+(source==='onet'?'the full O*NET list.':'your catalogue.');
  $('manual-more').hidden=!response.more;
}
async function showReferenceItems(){
  const ids=[...new Set([$('reference-one').value,$('reference-two').value].filter(Boolean))];
  if(!ids.length){$('reference-status').textContent='Choose one or two completed reference roles.';return;}
  const owner=assessment.id;
  $('reference-status').textContent='Loading selected work items…';
  const roles=await Promise.all(ids.map(id=>api('manual/references/'+encodeURIComponent(id))));
  if(owner!==assessment.id)return;
  const items=new Map();$('reference-results').replaceChildren();
  for(const r of roles){
    const details=el('details',undefined,'reference-evidence');details.append(el('summary',r.number+' · '+r.title+' — source role evidence'));
    for(const e of r.source.evidence||[])details.append(el('p',e.text,'muted'));
    $('reference-results').append(details);
    for(const x of r.items){const key=x.type+':'+x.onet_id;if(!items.has(key))items.set(key,{item:x,roles:[]});items.get(key).roles.push(r.number+' · '+r.title);}
  }
  for(const {item,roles} of items.values())$('reference-results').append(manualItemCard(item,'Reference roles: '+roles.join('; ')));
  const missing=roles.reduce((n,r)=>n+r.missing_items,0);
  $('reference-status').textContent=items.size+' distinct work items from '+roles.length+' reference role(s). Choose the relevant items; reference scores and links are not copied.'+(missing?' '+missing+' unavailable catalogue entries omitted.':'');
}
function openManualAssignment(item,origin){
  const key=manualItemKey(item),previous=manualDrafts()[key];
  manualEditing={...item};manualOrigin=origin||previous?.origins?.[0]||'Manual selection';
  const draftKey=manualDraftKey(item);
  $('manual-item-title').textContent=(item.type==='task'?'Task ':'DWA ')+item.onet_id;
  $('manual-original').textContent=item.original;
  $('manual-label').value=drafts()[draftKey]?.label??previous?.label??item.label;
  $('manual-notes').value=drafts()[draftKey]?.notes??previous?.notes??item.notes??'';
  $('manual-links').replaceChildren();
  for(const a of assessment.payload.role.accountabilities){
    const label=el('label',undefined,'manual-link');const cb=el('input');cb.type='checkbox';cb.value=a.id;cb.checked=previous?.accountability_ids?.includes(a.id)||false;
    label.append(cb,document.createTextNode(a.text));$('manual-links').append(label);
  }
  $('manual-assignment').showModal();
}
function saveManualAssignment(){
  if(!manualEditing)return;
  const item={...manualEditing,label:$('manual-label').value.trim()||manualEditing.original,notes:$('manual-notes').value.trim()};
  const aids=[...$('manual-links').querySelectorAll('input:checked')].map(x=>x.value);
  storeManualItem(item,aids,manualOrigin);
  saveDraft(manualDraftKey(item),{label:item.label,notes:item.notes});
  $('manual-assignment').close();renderResults();say('Added to this trial only. No catalogue or saved role was changed.');
}
function renderManualSelections(){
  const commonKeys=new Set(Object.values(commonItems||{}).flat().map(x=>manualItemKey(x)));
  const items=Object.values(manualDrafts()).filter(x=>!commonKeys.has(manualItemKey(x)));if(!items.length)return;
  const section=el('section',undefined,'manual-selected');
  section.append(el('h3','Manual additions · '+items.length),el('p','These choices are retained independently of the score filter. Manual accountability links have not been scored.','muted'));
  for(const item of items){
    const key=manualDraftKey(item),draft=drafts()[key]||{};
    const row=el('div',undefined,'manual-item');appendWording(row,draft.label??item.label,item.original,draft.notes??item.notes);
    row.append(el('p',(item.type==='task'?'Task ':'DWA ')+item.onet_id+' · '+item.accountability_ids.length+' manual accountability links','item-id'));
    row.append(button('Edit label / notes / links',()=>openManualAssignment(item)));
    section.append(row);
  }
  $('results').append(section);
}
