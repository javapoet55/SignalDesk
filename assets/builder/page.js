(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  document.querySelectorAll('svg:not([viewBox])').forEach(icon => {
    icon.setAttribute('viewBox', '0 0 24 24');
    icon.setAttribute('aria-hidden', 'true');
  });
  const initial = JSON.parse($('initial').textContent);
  const strategies = new Map(Object.entries(initial.strategies));
  const example = 'Keep my original BUY signal. Filter for stocks priced from $5 to $100 with relative volume above 2×, RSI above 50, and a close above the 200-day SMA. Require at least 500,000 shares in average daily volume.';
  const first = 'Find stocks priced from $5 to $100 with 30-day relative volume above 2× and RSI (14) above 50.';
  let mode, rules = [], revision = 0, preview, job;
  const historyKey = 'signaldesk-builder-prompts';
  const node = (tag, text) => {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    return el;
  };
  const button = (text, fn) => Object.assign(node('button', text), {onclick: fn});
  const option = (parent, value, text) => parent.add(new Option(text, value));
  const base = () => mode === 'upload' ? initial.upload : mode === 'existing' ? $('base').value : '';
  const validBase = () => mode === 'create' || strategies.has(base());
  const state = () => ({
    mode, base: base(), version: strategies.get(base())?.version, rules, match: $('match').value,
    prompt: $('prompt').value, scan: $('scan').value
  });
  function notice(message = '', error = false) {
    $('notice').hidden = !message;
    $('notice').className = error ? 'error' : '';
    $('notice').textContent = message;
  }
  function dialog(title, text) {
    $('dialogTitle').textContent = title;
    $('content').textContent = text;
    $('saveForm').hidden = true;
    if (!$('modal').open) $('modal').showModal();
  }
  $('dismiss').onclick = () => $('modal').close();
  function fail(error) {
    if ($('modal').open) dialog('Unable to complete request', error.message);
    else notice(error.message, true);
  }
  async function api(payload) {
    const response = await fetch('/strategies/builder/action', {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)
    });
    if (!response.headers.get('content-type')?.includes('application/json')) {
      throw Error('Request unsuccessful. Check your connection and sign-in.');
    }
    const data = await response.json();
    if (!response.ok) throw Error(data.error || 'Request failed.');
    return data;
  }
  async function request(action, fields = {}) {
    let data = await api({action, ...fields});
    const key = data.job;
    if (!key && !data.pending) return data;
    for (let i = 0; ; i++) {
      if (i > 900) throw Error('Request timed out. Check run history or try again.');
      await new Promise(resolve => setTimeout(resolve, Math.min(350 + i * 100, 2200)));
      data = await api(key ? {action:'poll', job:key} : {action, ...fields});
      if (!data.pending) return {...data, job:key};
    }
  }
  function reset(message = 'Run a preview to see how each rule changes the results.') {
    revision++;
    preview = job = null;
    $('date').textContent = 'Daily close';
    $('count').textContent = '';
    $('report').hidden = $('view').hidden = true;
    $('refresh').disabled = false;
    const empty = node('p', message);
    empty.className = 'empty';
    $('table').replaceChildren(empty);
    tabs('steps');
  }
  function changed() {
    reset();
    $('summary').textContent = 'Rules edited manually. Run a preview to check the updated filters.';
    notice();
  }
  function selectMode(next, restore = null) {
    mode = next;
    document.querySelectorAll('[data-mode]').forEach(b => b.setAttribute('aria-pressed', b.dataset.mode === mode));
    $('existing').hidden = mode !== 'existing';
    $('uploadForm').hidden = mode !== 'upload';
    const name = base(), info = strategies.get(name);
    $('crumb').textContent = name || (mode === 'create' ? 'New strategy' : 'Choose a strategy');
    $('filename').textContent = name ? name + '.py' : 'Python strategy';
    $('uploaded').hidden = !info;
    $('uploadHint').hidden = !!info;
    $('choose').querySelector('span').textContent = info ? 'Replace file' : 'Choose file';
    $('tools').hidden = $('locked').hidden = !info;
    $('locked').querySelector('strong').textContent = info?.title || '';
    $('included').hidden = !info?.filters;
    $('included').open = !!info?.filters;
    $('included').querySelector('div').replaceChildren(...(info?.filters || []).map(text => node('p', text)));
    $('promptLabel').textContent = mode === 'create' ? 'Describe your strategy' : 'Additional entry rules';
    $('prompt').value = restore?.prompt ?? (mode === 'create' ? first : example);
    $('update').querySelector('span').textContent = mode === 'create' ? 'Create rules' : 'Update rules';
    $('summary').textContent = info ? 'Your original BUY signal stays locked. Add filters in plain English or edit rules directly.'
      : mode === 'create' ? 'Start with a daily scan. Describe your entry rules or add them manually.' : 'Choose a strategy to preserve its original BUY signal.';
    $('match').value = restore?.match || 'all';
    rules = restore?.rules || [];
    if (restore?.scan) $('scan').value = restore.scan;
    reset('Add entry rules to preview matching and excluded stocks.');
    drawRules();
    notice();
  }
  for (const [name, info] of strategies) option($('base'), name, info.title + ' · ' + name);
  if (!strategies.size) option($('base'), '', 'No strategies yet. Upload a Python file.');
  for (const date of initial.scans) option($('scan'), date, 'Close · ' + date.replace('_', ' '));
  document.querySelectorAll('[data-mode]').forEach(b => b.onclick = () => {
    if (b.dataset.mode === mode) return;
    if (!rules.length || confirm('Discard these draft rules and change your starting point?')) selectMode(b.dataset.mode);
  });
  $('base').onchange = () => selectMode('existing', state());
  $('choose').onclick = () => $('file').click();
  $('file').onchange = () => {
    if (!$('file').files.length) return;
    if (!rules.length || confirm('Import this file as a new base and reset draft rules?')) $('uploadForm').requestSubmit();
    else $('file').value = '';
  };
  $('expand').onclick = () => {
    const open = $('editor').classList.toggle('expanded');
    $('expand').setAttribute('aria-label', open ? 'Collapse instructions' : 'Expand instructions');
    $('expand').querySelector('use').setAttribute('href', open ? '#shrink' : '#expand');
    $('prompt').focus();
  };
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !$('modal').open && $('editor').classList.contains('expanded')) $('expand').click();
  });
  $('prompts').onclick = () => {
    dialog('Saved prompts', 'Stored only in this browser.');
    try {
      const saved = JSON.parse(localStorage.getItem(historyKey) || '[]');
      const save = button('Save current prompt', () => {
        const value = $('prompt').value.trim();
        if (value) {
          try { localStorage.setItem(historyKey, JSON.stringify([value, ...saved.filter(p => p !== value)].slice(0, 30))); }
          catch { return dialog('Saved prompts', 'Browser storage is unavailable.'); }
          $('prompts').click();
        }
      });
      save.className = 'primary';
      $('content').append(save);
      for (const text of [...new Set([...saved, example, first])]) {
        const row = node('div');
        row.className = 'row';
        row.append(button(text, () => { $('prompt').value = text; $('modal').close(); }));
        if (saved.includes(text)) row.append(button('Remove', () => {
          localStorage.setItem(historyKey, JSON.stringify(saved.filter(p => p !== text)));
          $('prompts').click();
        }));
        $('content').append(row);
      }
    } catch { dialog('Saved prompts', 'Browser storage is unavailable.'); }
  };
  function editMetric(index) {
    const rule = rules[index];
    dialog(rule ? 'Edit indicator' : 'Add rule', '');
    const select = node('select'), period = node('input');
    const label = node('label', 'Indicator'), sessions = node('label', 'Trading sessions');
    label.append(select);
    sessions.append(period);
    for (const [value, title] of Object.entries(initial.metrics)) option(select, value, title + (value === 'sma' ? ' vs SMA' : ''));
    Object.assign(period, {type:'number', min:1, max:252, step:1, required:true});
    select.onchange = () => {
      sessions.hidden = ['price','volume'].includes(select.value);
      period.value = ({sma:200, rvol:30, avgvol:30, rsi:14})[select.value] || 1;
    };
    select.value = rule?.metric || 'price';
    select.onchange();
    if (rule) period.value = rule.period;
    const apply = button('Apply', () => {
      if (!period.reportValidity()) return;
      const metric = select.value;
      rules[index] = {metric, period:period.valueAsNumber, value:rule?.value || 0, upper:rule?.upper || 0,
        op:metric === 'sma' && rule?.op === 'between' ? 'gt' : rule?.op || 'gt'};
      $('modal').close();
      changed();
      drawRules();
    });
    apply.className = 'primary';
    $('content').append(label, sessions, apply);
  }
  $('add').onclick = () => editMetric(rules.length);
  $('match').onchange = changed;
  $('scan').onchange = () => reset();
  function drawRules() {
    $('rules').replaceChildren();
    $('add').disabled = rules.length >= 12;
    if (!rules.length) {
      const empty = node('p', 'Your entry rules will appear here. Use Add rule to start manually.');
      empty.className = 'empty';
      $('rules').append(empty);
    }
    rules.forEach((r, i) => {
      const row = node('div'), op = node('select'), values = node('div');
      row.className = 'rule';
      const label = initial.metrics[r.metric] + (['sma','price','volume'].includes(r.metric) ? '' : ' (' + r.period + ')');
      const metric = button(label, () => editMetric(i));
      metric.title = 'Change indicator or period';
      for (const [key, title] of Object.entries(initial.ops)) {
        if (r.metric !== 'sma' || key !== 'between') option(op, key, title);
      }
      op.value = r.op;
      op.setAttribute('aria-label', label + ' comparison');
      op.onchange = () => {
        r.op = op.value;
        if (r.op === 'between' && r.upper < r.value) r.upper = r.value;
        changed();
        drawRules();
      };
      const field = key => {
        const input = node('input');
        input.inputMode = 'decimal';
        input.required = true;
        input.setAttribute('aria-label', label + ' ' + key);
        function format() {
          const value = r[key];
          input.value = value == null ? '' : (r.metric === 'price' ? '$' : '') +
            value.toLocaleString('en-US',{maximumSignificantDigits:15}) + (r.metric === 'rvol' ? '×' : '');
        }
        format();
        input.onfocus = () => { input.value = r[key] ?? ''; };
        input.oninput = () => {
          const value = input.value.replace(/[$,×]/g, '').trim();
          r[key] = value && Number.isFinite(Number(value)) ? Number(value) : null;
          changed();
        };
        input.onblur = format;
        return input;
      };
      if (r.metric === 'sma') values.append(button('SMA (' + r.period + ')', () => editMetric(i)));
      else {
        values.append(field('value'));
        if (r.op === 'between') values.append('–', field('upper'));
      }
      const remove = button('×', () => { rules.splice(i,1); changed(); drawRules(); });
      remove.setAttribute('aria-label', 'Remove ' + label);
      row.append(metric, op, values, remove);
      $('rules').append(row);
    });
  }
  function ready(requireRules = true) {
    if (!validBase()) notice('Choose or upload your base strategy first.', true);
    else if (requireRules && !rules.length) notice('Create or add at least one entry rule first.', true);
    else if (rules.some(r => r.value == null || (r.op === 'between' && r.upper == null))) notice('Complete all numeric thresholds.', true);
    else return true;
    return false;
  }
  $('update').onclick = async () => {
    if (!ready(false)) return;
    reset('Updating rules…');
    if ($('editor').classList.contains('expanded')) $('expand').click();
    const v = ++revision, prompt = $('prompt').value;
    $('update').disabled = true;
    notice('Interpreting your instructions…');
    try {
      const data = await request('generate', state());
      if (revision !== v) return;
      if (prompt !== $('prompt').value) return reset('Draft changed. Update rules again.');
      rules = data.rules;
      $('match').value = data.match;
      $('summary').textContent = data.summary;
      $('summary').title = data.model;
      drawRules();
      notice();
      await runPreview();
    } catch (error) {
      if (v === revision) { reset('Your previous rules are unchanged.'); fail(error); }
    }
    finally { $('update').disabled = false; }
  };
  async function showText(action, title, fields) {
    dialog(title, 'Loading…');
    try {
      const data = await request(action, fields);
      if (!$('modal').open || $('dialogTitle').textContent !== title) return;
      $('content').replaceChildren(node(action === 'code' ? 'pre' : 'p', data.text));
      if (data.filters) $('content').append(node('pre', JSON.stringify(data.filters, null, 2)));
      if (data.model) $('content').append(node('small', data.model));
    } catch (error) { fail(error); }
  }
  $('code').onclick = () => showText('code', 'Strategy source', state());
  $('explain').onclick = () => {
    if (confirm('Send this strategy’s Python source and saved filters to OpenAI for explanation? Check for secrets first.'))
      showText('explain', 'Explain with AI', {...state(), consent:true});
  };
  $('report').onclick = () => showText('report', 'AI screening report', {job});
  function tabs(view) {
    document.querySelectorAll('[data-view]').forEach(b => {
      const key = b.dataset.view;
      b.setAttribute('aria-pressed', view === key);
      if (key !== 'steps') b.textContent = (key === 'matches' ? 'Matching stocks' : 'Excluded') +
        (preview ? ' (' + preview[key].length + ')' : '');
    });
  }
  function render(view) {
    if (!preview) return;
    tabs(view);
    const table = node('table'), tr = table.createTHead().insertRow(), body = table.createTBody();
    const every = preview.match === 'all';
    const titles = {steps:['Condition', every ? 'Stocks remaining' : 'Cumulative matches', 'Count', every ? 'Removed' : 'Unmatched'],
      matches:['Stock', 'Signal date'], excluded:['Stock', 'Reason for exclusion']};
    titles[view].forEach(title => tr.append(node('th', title)));
    if (view === 'steps') {
      table.className = 'bars';
      preview.steps.forEach((step, i) => {
        const row = body.insertRow();
        row.insertCell().textContent = i ? step.condition : base() ? 'Original ' + strategies.get(base()).title : 'Scan universe';
        const track = node('div'), bar = node('div');
        track.className = 'track';
        bar.style.width = 100 * step.remaining / Math.max(1,preview.total) + '%';
        track.append(bar);
        row.insertCell().append(track);
        row.insertCell().textContent = step.remaining;
        row.insertCell().textContent = i ? (every && step.removed ? '−' : '') + step.removed : '—';
      });
    } else {
      for (const value of preview[view]) {
        const row = body.insertRow();
        row.insertCell().textContent = value.symbol || value;
        row.insertCell().textContent = value.reason || preview.asof;
      }
      if (!preview[view].length) body.insertRow().insertCell().textContent = 'No stocks in this group.';
    }
    $('table').replaceChildren(table);
    $('view').hidden = view === 'matches';
  }
  document.querySelectorAll('[data-view]').forEach(b => b.onclick = () => render(b.dataset.view));
  $('view').onclick = () => render('matches');
  async function runPreview() {
    if (!ready()) return;
    reset('Running your strategy on the selected scan…');
    const v = revision;
    $('refresh').disabled = true;
    notice();
    try {
      const data = await request('preview', state());
      if (revision !== v) return;
      preview = data;
      job = data.job;
      $('date').textContent = data.asof;
      $('count').textContent = '✓  ' + data.matches.length + ' of ' + data.total + ' signals match ' +
        (data.match === 'all' ? 'all rules' : 'at least one rule');
      $('report').hidden = false;
      render('steps');
    } catch (error) {
      if (v === revision) reset('Preview unavailable. ' + error.message);
    } finally { if (v === revision) $('refresh').disabled = false; }
  }
  $('refresh').onclick = runPreview;
  function save(run) {
    const saved = run && !rules.length && strategies.get(base())?.filters;
    if (!ready(!saved)) return;
    dialog(saved ? 'Backtest saved strategy' : run ? 'Save and backtest' : 'Save as new strategy',
      (saved ? 'Use the existing rules for ' + base() + '.' :
        'Save a separate strategy with the entry rules shown. Your original stays unchanged.') +
      (run ? ' This runs the selected scan at daily close and opens the results in VectorBT for backtest settings.' : ''));
    $('saveForm').hidden = false;
    $('newName').parentElement.hidden = !!saved;
    $('newName').value = (base() || 'daily_scan').slice(0,70) + '_filtered';
    $('draft').value = JSON.stringify(state());
    $('run').value = run ? 'yes' : 'no';
    $('submit').textContent = saved ? 'Continue to backtest' : run ? 'Save and backtest' : 'Save as new strategy';
    if (!saved) $('newName').select();
  }
  $('save').onclick = () => save(false);
  $('backtest').onclick = () => save(true);
  const restore = initial.restore;
  if (restore && strategies.has(restore.base)) {
    $('base').value = restore.base;
    if (restore.mode === 'upload') initial.upload = restore.base;
  } else if (strategies.has(initial.saved)) $('base').value = initial.saved;
  selectMode(restore?.mode || (initial.upload ? 'upload' : initial.saved ? 'existing' : 'create'), restore);
  if (initial.error) notice(initial.error, true);
  if (initial.saved && strategies.has(initial.saved)) {
    notice('Saved ' + initial.saved + '. ' + (initial.token ? 'Preparing your daily run for VectorBT…' : 'It is now available in Strategies.'));
    if (initial.token) request('backtest', {token:initial.token}).then(data => {
      location.assign('/vectorbt?rid=' + encodeURIComponent(data.run));
    }).catch(fail);
  }
})();
