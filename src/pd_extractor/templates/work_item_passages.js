let passageGroups = [];
let passageOwner = '';
let passageLoad = null;
let passageProblem = '';

const jumpToPassages = document.createElement('a');
jumpToPassages.href = '#suggestions';
jumpToPassages.textContent = 'View passage suggestions';
jumpToPassages.hidden = true;
$('status').after(jumpToPassages);

function updateRolePicker() {
    const hasRole = Boolean($('roles').value);
    if (!hasRole && !$('roles').options.length) {
        $('roles').add(new Option(roles.length ? 'No matching roles — clear the search' : 'No roles available', ''));
    }
    $('open').disabled = !hasRole || busy || saving;
}

function passageChoice(item, score) {
    const id = esc(item.id), label = esc(item.label), on = selected.has(item.id);
    return `<div class="item passage-choice ${on ? 'chosen' : ''}">
      <button type="button" data-pick="${id}" aria-label="Select ${label}" aria-pressed="${on}">✓</button>
      <button type="button" data-hide="${id}" aria-label="Dismiss ${label} for this role">×</button>
      <strong>${label}</strong> ${score ? '<span class="score">'+score+'/3</span>' : ''}
      <button type="button" data-edit="${id}">Edit label</button></div>`;
}

function renderPassages() {
    const owner = state.review_id + ':' + state.catalogue.revision;
    if (passageOwner !== owner) {
        passageOwner = owner;
        passageGroups = [];
        passageProblem = '';
        passageLoad = api(`work-items/${state.review_id}/passages`, {}).then(groups => {
            if (owner === passageOwner) passageGroups = groups;
        }).catch(error => {
            if (owner === passageOwner) passageProblem = error.message;
        }).finally(() => { if (owner === passageOwner) render(); });
    }
    const items = new Map(state.catalogue.items.map(item => [item.id,item]));
    $('fallback').innerHTML = '';
    $('suggestLinks').hidden = true;
    if (state.copied_from) $('savedSummary').textContent = 'Selections copied from '+state.copied_from.pd_number+'.';
    $('suggestions').innerHTML = passageGroups.map(group => {
        const matches = group.batches.flatMap(batch => Object.entries(batch.matches))
            .filter(([id]) => items.has(id) && !hiddenItems.has(id))
            .sort(([a,x],[b,y]) => y-x || items.get(a).label.localeCompare(items.get(b).label));
        const waiting = group.batches.some(batch => batch.state !== 'complete');
        return `<section class="passage"><h3>${esc(group.heading)}</h3><p data-text="${esc(group.source_id)}" data-start="${group.start}">${highlighted(group)}</p>
            ${matches.map(([id,score]) => passageChoice(items.get(id),score)).join('') ||
              (waiting ? '<small>Awaiting scores</small>' : '<small>No matches scored 2 or 3.</small>')}</section>`;
    }).join('') || esc(passageProblem || 'Loading passages…');
    const batches = passageGroups.flatMap(group => group.batches);
    jumpToPassages.hidden = referenceFocus || !passageGroups.length;
    $('resume').hidden = !passageProblem && passageGroups.length > 0 && batches.every(b => b.state === 'complete');
    $('resume').disabled = busy;
    $('resume').textContent = batches.some(b => b.state === 'failed') ? 'Retry failed batches' : 'Continue passage scoring';
    for (const button of $('officialResults').querySelectorAll('[data-pick]')) {
        const on = selected.has(button.dataset.pick);
        button.setAttribute('aria-pressed', String(on));
        button.closest('.item').classList.toggle('chosen',on);
    }
}

async function runPassages(retryFailed = false) {
    if (!state || busy) return;
    busy = true;
    const rid = state.review_id;
    try {
        if (passageProblem) passageOwner = '';
        render();
        await passageLoad;
        if (passageProblem) throw Error(passageProblem);
        const owner = passageOwner;
        const batches = passageGroups.flatMap(group => group.batches);
        for (const batch of batches) {
            if (owner !== passageOwner) break;
            if (batch.state === 'complete' || (batch.state === 'failed' && !retryFailed)) continue;
            let update;
            try {
                update = await api(`work-items/${rid}/passage-step`, {batch:batch.id, retry:retryFailed && batch.state==='failed'});
            } catch (error) {
                if (owner === passageOwner) passageOwner = '';
                throw error;
            }
            if (owner !== passageOwner) break;
            Object.assign(batch,update);
            render();
            message('Passage scoring · '+batches.filter(b=>b.state==='complete').length+' of '+batches.length+' batches complete.');
        }
        if (owner === passageOwner) message(batches.every(b=>b.state==='complete')
            ? 'Passage suggestions ready. Tick the work items to keep.'
            : 'Some batches are incomplete. Available suggestions and manual selections can be saved.');
    } finally {
        busy = false;
        render();
    }
}

document.addEventListener('click', event => {
    const id = event.target.dataset.pick;
    if (!id || !state) return;
    if (selected.has(id)) {
        selected.delete(id);
        delete links[id];
    } else {
        selected.add(id);
        hiddenItems.delete(id);
        checked.delete(id);
        delete decisions[id];
        origins[id] = event.target.closest('#results,#officialResults') ? 'search'
            : event.target.closest('#interpersonal,#leadership') ? 'common' : 'suggestion';
    }
    changed();
    render();
});
const passageStyle = document.createElement('style');
passageStyle.textContent = '.passage{border-top:1px solid #ccd8de;padding:10px 0}.passage>p{line-height:1.45}.passage-choice button{padding:4px 7px}.passage-choice.chosen{background:#e5f4e8}.passage-choice [aria-pressed=true]{background:#245e3b;color:white}';
document.head.append(passageStyle);
$('bold').textContent = 'Highlight selected text (H)';
$('bold').setAttribute('aria-keyshortcuts', 'H');
document.addEventListener('keydown', event => {
    if (event.key.toLowerCase() !== 'h' || event.ctrlKey || event.altKey || event.metaKey ||
        event.shiftKey || event.repeat || event.isComposing ||
        event.target.closest('input, textarea, select, [contenteditable], dialog') || !highlightSelection()) return;
    event.preventDefault();
    $('bold').click();
});
$('resume').onclick = () => runPassages(true).catch(error => message(error.message));

