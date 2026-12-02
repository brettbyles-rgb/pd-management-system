/* Enabled only by the isolated database-copy integration harness. */
let sharedBaseline=null,sharedPlan=null,sharedRequest=null,sharedOwner=null,sharedSaveId=null;
const sharedPanel=el('section',undefined,'wide');
sharedPanel.style.cssText='border:2px solid #c27803;padding:20px;margin:20px 0;background:#fffaf0';
sharedPanel.append(el('h2','Shared save rehearsal — isolated database copy'),el('p','This screen and the current screen below share a local copy. Supabase is unchanged. Paid scoring is disabled here.'));
const currentLink=el('a','Open current screen on this copy');currentLink.href='/work-item-review';currentLink.target='_blank';sharedPanel.append(currentLink);
const transfer=el('input');transfer.type='file';transfer.accept='.json';transfer.setAttribute('aria-label','Import downloaded trial selections');
const transferDetails=el('details');transferDetails.append(el('summary','Import old prototype choices (optional)'),el('p','Only needed for unsaved choices from the original local prototype. Choose its downloaded results JSON.'),transfer);sharedPanel.append(transferDetails);
let sharedBusy=false;
const keepBoth=new Map(),omitOverlap=new Set();
async function sharedAction(action){
 if(sharedBusy)return;
 sharedBusy=true;
 sharedLoad.disabled=sharedPreview.disabled=sharedApply.disabled=true;
 try{await action();}
 catch(error){sharedStatus.textContent=error.message;}
 finally{sharedBusy=false;sharedLoad.disabled=sharedPreview.disabled=false;sharedApply.disabled=!sharedPlan?.ready;}
}
const sharedLoad=button('Load saved selections',()=>sharedAction(loadShared));
const sharedPreview=button('Preview save to copy',()=>sharedAction(previewShared));
const sharedApply=button('Save reviewed changes to copy',()=>sharedAction(applyShared));sharedApply.disabled=true;
const savedList=el('div'),previewList=el('div'),sharedStatus=el('p');sharedStatus.setAttribute('role','status');
const completionChoice=el('input');completionChoice.type='checkbox';
const completionLabel=el('label');completionLabel.append(completionChoice,document.createTextNode(' Mark review complete'));
completionChoice.onchange=()=>{completionChoice.dataset.edited='yes';invalidateShared('Save status changed. Click Preview save.');};
sharedPanel.append(completionLabel);
sharedPanel.append(sharedLoad,sharedPreview,sharedApply,sharedStatus,savedList,previewList);
$('results-panel').before(sharedPanel);
const renderBeforeShared=renderResults;
function invalidateShared(message){
 sharedPlan=null;sharedApply.disabled=true;sharedStatus.textContent=message;
}
renderResults=function(){renderBeforeShared();if(assessment&&sharedOwner!==assessment.id){completionChoice.checked=false;delete completionChoice.dataset.edited;sharedOwner=assessment.id;sharedBaseline=null;sharedRequest=null;savedList.replaceChildren();previewList.replaceChildren();invalidateShared('Click Preview save to review your choices.');}
 else if(sharedPlan && JSON.stringify({...sharedPayload(),classifications:sharedRequest.classifications})!==JSON.stringify(sharedRequest)){
  invalidateShared('Your selections changed. Click Preview save to review them.');
 }};
transfer.onchange=()=>guard(async()=>{
 const file=transfer.files[0];if(!file)return;
 const imported=JSON.parse(await file.text());
 const rid=imported.run?.kind==='assessment'?imported.run.id:imported.run?.payload?.parent;
 if(!rid)throw Error('Choose a downloaded assessment trial.');
 const trial=await api('runs/'+rid);
 if(trial.kind!=='assessment')throw Error('This file does not identify an assessment run.');
 for(const [prefix,value] of [['accountability-trial-',imported.trial_choices],['accountability-choices-',imported.accountability_choices],['accountability-manual-',imported.manual_selections],['accountability-highlights-',imported.highlights]]){
   if(value!==undefined)localStorage.setItem(prefix+rid,JSON.stringify(value));
 }
 await adopt(trial);sharedStatus.textContent='Trial choices imported into this isolated browser copy. Supabase is unchanged.';
});
async function loadShared(){
 if(!assessment)throw Error('Open an assessment trial first.');
 const owner=assessment.id;
 const loaded=await api('shared/'+assessment.payload.role.id);
 if(assessment.id!==owner)return;
 sharedBaseline=loaded;sharedPlan=null;sharedRequest=null;sharedApply.disabled=true;
 keepBoth.clear();omitOverlap.clear();
 if(!completionChoice.dataset.edited)completionChoice.checked=loaded.state==='complete';
 let highlights=trialHighlights();
 for(const h of loaded.metadata.highlights)highlights=changeHighlightRanges(highlights,h,false);
 localStorage.setItem('accountability-highlights-'+assessment.id,JSON.stringify(highlights));
 renderResults();
 savedList.replaceChildren(el('h3',loaded.selected.length+' existing selections — retained by default'));
 if(loaded.metadata.notes)savedList.append(el('p','Saved role notes: '+loaded.metadata.notes,'muted'));
 for(const id of loaded.selected){
  const item=loaded.catalogue.items.find(x=>x.id===id),row=el('label',undefined,'manual-link'),cb=el('input');
  cb.type='checkbox';cb.value=id;cb.onchange=()=>invalidateShared('Removal choices changed. Click Preview save.');
  row.append(cb,document.createTextNode('Explicitly remove '+id+' · '+(item?.label||'Unavailable item')));savedList.append(row);
 }
 sharedStatus.textContent='Loaded revision '+loaded.revision+'. Existing wording, notes, highlights and selections will be preserved unless shown as a change in the preview.';
}
function sharedPayload(){
 if(!assessment||!sharedBaseline)throw Error('Load saved selections first.');
 const selections=resolvedSelections().map(item=>{
   const copy={...item};const key=manualDraftKey(item);
   // An unedited blank from the prototype is not an instruction to erase catalogue notes.
   if(!Object.hasOwn(drafts()[key]||{},'notes'))delete copy.notes;
   // Loading a current baseline must not silently restore an older cached label.
   const matches=sharedBaseline.catalogue.items.filter(x=>x.type===copy.type&&x.onet_id===copy.onet_id);
   const current=matches.find(x=>x.id===copy.catalogue_id)||(matches.length===1?matches[0]:null);
   if(current&&!Object.hasOwn(drafts()[key]||{},'label')&&current.label!==current.original_wording)copy.label=current.label;
   return copy;
 });
 const kept=selections.filter(x=>!omitOverlap.has(x.catalogue_id)&&!sharedBaseline.catalogue.items.some(i=>omitOverlap.has(i.id)&&!x.catalogue_id&&i.type===x.type&&i.onet_id===x.onet_id));
 const removals=new Set([...savedList.querySelectorAll('input:checked')].map(x=>x.value));
 for(const id of omitOverlap)if(sharedBaseline.selected.includes(id))removals.add(id);
 return {baseline:sharedBaseline.baseline,trial_id:assessment.id,role:assessment.payload.role,selections:kept,save_state:completionChoice.checked?'complete':'draft',
   keep_both:[...keepBoth.values()].filter(o=>![o.task_id,o.activity_id].some(id=>omitOverlap.has(id)||removals.has(id))),remove_ids:[...removals],highlights:trialHighlights(),
   classifications:Object.fromEntries([...previewList.querySelectorAll('select[data-key]')].map(s=>[s.dataset.key,s.value]).filter(([,v])=>v))};
}
async function previewShared(){
 sharedPlan=null;
 if(!sharedBaseline)await loadShared();
 sharedStatus.textContent='Checking your selections…';
 const p=sharedPayload(),owner=assessment.id;
 const plan=await api('shared/'+assessment.payload.role.id+'/preview',p);
 if(owner!==assessment.id)return;
 sharedRequest=p;sharedPlan=plan;sharedSaveId=crypto.randomUUID();previewList.replaceChildren(el('h3','Review changes before saving'));
 previewList.append(el('p',plan.retained_ids.length+' existing selections retained; '+plan.remove_ids.length+' explicitly removed. '+(p.save_state==='complete'?'Requested status: complete, subject to the usual review checks.':'Requested status: draft.')));
 for(const pair of plan.overlap_choices||[]){
  const row=el('div',undefined,'manual-item');
  row.append(el('strong','Overlapping selections'),el('p','Task: '+pair.task),el('p','Activity: '+pair.activity));
  for(const [label,omit] of [['Keep both',null],['Keep task only',pair.activity_id],['Keep activity only',pair.task_id]]){
   row.append(button(label,()=>sharedAction(async()=>{
    if(omit)omitOverlap.add(omit);
    else keepBoth.set(JSON.stringify([pair.task_id,pair.activity_id]),{task_id:pair.task_id,activity_id:pair.activity_id,note:''});
    await previewShared();
   })));
  }
  previewList.append(row);
 }
 for(const op of plan.operations){
  const row=el('div',undefined,'manual-item');row.append(el('strong',(op.catalogue_id?'Reuse '+op.catalogue_id:'Add to catalogue')+' · '+op.label));
  if(op.catalogue_id&&op.previous_label!==op.label)row.append(el('p','Shared wording changes from: '+op.previous_label));
  if(op.notes!==(op.previous_notes||''))row.append(el('p','Shared notes change from: '+(op.previous_notes||'(blank)')+' → '+(op.notes||'(blank)')));
  if(!op.catalogue_id && op.classifications.length===1){
   row.append(el('p','Filed under: '+op.classifications[0].dwa_name));
  }else if(!op.catalogue_id && !op.classifications.length){
   row.append(el('p','O*NET lists no linked activity. Deselect this item to save the other selections.'));
  }else if(!op.catalogue_id){
   const select=el('select');select.dataset.key=op.key;select.setAttribute('aria-label','Activity for '+op.label);const blank=el('option','Choose a linked activity');blank.value='';select.append(blank);
   for(const h of op.classifications){const option=el('option',h.dwa_name+' · '+h.dwa_id);option.value=h.dwa_id;select.append(option);}
   select.value=op.dwa_id||'';select.onchange=()=>invalidateShared('Activity selected. Click Preview save again.');row.append(select);
  }
  previewList.append(row);
 }
 const missing=plan.operations.filter(op=>!op.catalogue_id&&!op.dwa_id);
 sharedStatus.textContent=plan.ready?'Ready. Click Save reviewed changes.':missing.map(op=>op.label+' — '+(op.classifications.length?'choose a linked activity below.':'no official activity is available. This item blocks the save.')).join(' ');
 sharedApply.disabled=!plan.ready;
 if(plan.overlap_choices?.length)sharedStatus.textContent='Choose which overlapping selections to keep below.';
}
async function applyShared(){
 if(!sharedPlan||!sharedRequest)throw Error('Preview the save first.');
 const current=sharedPayload();
 // Single-classification defaults are included only in the preview, not the original request.
 const effective={...current,classifications:sharedRequest.classifications};
 if(JSON.stringify(effective)!==JSON.stringify(sharedRequest))throw Error('Trial choices changed. Preview again before saving.');
 sharedApply.disabled=true;
 let result;
 try{result=await api('shared/'+assessment.payload.role.id+'/apply',{...sharedRequest,preview_hash:sharedPlan.preview_hash,request_id:sharedSaveId});}
 catch(error){sharedApply.disabled=false;throw error;}
 await loadShared();sharedStatus.textContent='Saved to the isolated copy as '+result.state+', revision '+result.revision+'. Open the current screen and Load saved roles to verify the same selections.';
 if(result.state==='draft' && result.reconciliation && effective.save_state==='complete'){
  const conflicts=result.reconciliation.conflicts.length;
  sharedStatus.textContent+=' '+(conflicts?conflicts+' overlapping selection(s). Open the current assignment screen to resolve them and click Complete review.':'Open the current assignment screen to finish the outstanding review checks.');
 }
}
