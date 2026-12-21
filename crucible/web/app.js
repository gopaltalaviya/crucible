'use strict';
(() => {
  const $ = (id) => document.getElementById(id);
  const root = document.documentElement;
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  };
  // four significant digits: validator scores (dividends per unit of stake) can be far below 0.0001
  const fmtSig = (x) => (Number.isFinite(x) ? String(Number(x.toPrecision(4))) : '–');
  // a self-dealer's score is its miners' pay, not dividends per unit of stake: it gets its own scale
  const unitOf = (v) => (v.kind === 'self_dealer' ? 'self_dealer' : v.role);

  // ---- theme -----------------------------------------------------------------------------
  const themeBtn = $('theme');
  const currentTheme = () =>
    root.getAttribute('data-theme') || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  const themeLabel = () => { themeBtn.textContent = currentTheme() === 'dark' ? 'Light theme' : 'Dark theme'; };
  try {
    const saved = localStorage.getItem('crucible-theme');
    if (saved === 'dark' || saved === 'light') root.setAttribute('data-theme', saved);
  } catch (e) { /* storage blocked: follow the system */ }
  const toggleTheme = () => {
    const next = currentTheme() === 'dark' ? 'light' : 'dark';
    root.setAttribute('data-theme', next);
    try { localStorage.setItem('crucible-theme', next); } catch (e) { /* not persisted */ }
    themeLabel();
  };
  themeBtn.addEventListener('click', toggleTheme);
  themeLabel();

  // ---- motion: pause what is off screen or in a hidden tab -------------------------------
  document.addEventListener('visibilitychange', () => root.classList.toggle('tab-hidden', document.hidden));
  if ('IntersectionObserver' in window) {
    const io = new IntersectionObserver((entries) =>
      entries.forEach((e) => e.target.classList.toggle('paused', !e.isIntersecting)));
    io.observe($('hero'));
    io.observe($('marquee'));
    // The header link of the section being read is marked as current.
    const links = [...document.querySelectorAll('.nav a')];
    const spy = new IntersectionObserver((entries) => entries.forEach((e) => {
      if (!e.isIntersecting) return;
      links.forEach((a) => {
        if (a.hash === `#${e.target.id}`) a.setAttribute('aria-current', 'true');
        else a.removeAttribute('aria-current');
      });
    }), { rootMargin: '-40% 0px -55% 0px' });
    ['hero', 'how', 'showcase', 'simulate', 'threats', 'chain'].forEach((id) => spy.observe(document.getElementById(id)));
  }

  // Counters animate to the true end state. The end value is stored before animating, and a new tween
  // cancels the old one, so fast changes never leave a stale number behind.
  function tween(node, to, format) {
    if (node._raf) cancelAnimationFrame(node._raf);
    const from = Number.isFinite(node._v) ? node._v : 0;
    node._v = to;
    if (reduce.matches || !Number.isFinite(to) || document.hidden) { node.textContent = format(to); return; }
    const t0 = performance.now();
    const step = (now) => {
      const k = Math.min(1, (now - t0) / 600);
      const e = 1 - Math.pow(1 - k, 3);
      node.textContent = format(k === 1 ? to : from + (to - from) * e);
      node._raf = k < 1 ? requestAnimationFrame(step) : 0;
    };
    node._raf = requestAnimationFrame(step);
  }

  async function api(path, body, signal) {
    const opts = body
      ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal }
      : { signal };
    const res = await fetch(path, opts);
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) throw new Error(data && typeof data.error === 'string' ? data.error : `Request failed (${res.status})`);
    return data;
  }

  const attacksOf = (report) => report.verdicts.filter((v) => v.profits !== null);

  // ---- hero stats and showcase (real runs from the server) ------------------------------
  const state = { data: null, tab: 'term', ex: 'weak_subnet' };
  const example = (id) => state.data.examples.find((e) => e.id === id);

  function showStats() {
    const weak = example('weak_subnet').report;
    const hard = example('hardened_subnet').report;
    tween($('stat-weak'), weak.profiting.length, (v) => `${Math.round(v)} of ${attacksOf(weak).length}`);
    tween($('stat-hard'), hard.profiting.length, (v) => `${Math.round(v)} of ${attacksOf(hard).length}`);
    tween($('stat-epochs'), weak.epochs, (v) => String(Math.round(v)));
    tween($('stat-attacks'), state.data.attacks.length, (v) => String(Math.round(v)));
    $('stats').setAttribute('aria-busy', 'false');
  }

  const TABS = ['term', 'json', 'sweep', 'ci'];
  function showOutput() {
    const out = $('out');
    const note = $('out-note');
    if (!state.data) return;
    const ex = example(state.ex);
    let text = '';
    if (state.tab === 'term') {
      text = `$ crucible run examples/${ex.id}/scenario.toml\n\n${ex.table}`;
      note.textContent = ex.description;
    } else if (state.tab === 'json') {
      text = JSON.stringify(ex.report, null, 2);
      note.textContent = 'crucible run … --json report.json';
    } else if (state.tab === 'sweep') {
      const s = state.data.sweep;
      const rows = s.rows.map((r) => `${String(r.value).padEnd(16)}${r.profiting.length ? r.profiting.join(', ') : '-'}`);
      text = `$ crucible sweep examples/${s.example}/scenario.toml --param ${s.param}\n\n` +
        `${s.param.padEnd(16)}profiting groups\n${rows.join('\n')}`;
      note.textContent = 'The sweep always runs on the weak subnet: watch the colluder win once honest stake falls below κ.';
    } else {
      text = state.data.ci || 'action.yml not found next to this install.';
      note.textContent = 'action.yml: the job fails when any attack profits.';
    }
    out.textContent = text;
    out.setAttribute('aria-labelledby', `tab-${state.tab}`);
  }

  function selectTab(name, focus) {
    state.tab = name;
    TABS.forEach((t) => {
      const b = $(`tab-${t}`);
      const on = t === name;
      b.setAttribute('aria-selected', String(on));
      b.tabIndex = on ? 0 : -1;
      if (on && focus) b.focus();
    });
    showOutput();
  }
  TABS.forEach((t, i) => {
    const b = $(`tab-${t}`);
    b.addEventListener('click', () => selectTab(t, false));
    b.addEventListener('keydown', (e) => {
      const moves = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: TABS.length - 1 };
      if (!(e.key in moves)) return;
      e.preventDefault();
      selectTab(TABS[(moves[e.key] + TABS.length) % TABS.length], true);
    });
  });
  // The four tab ids are built from TABS above; listed here so every id stays checkable: $('tab-term') $('tab-json') $('tab-sweep') $('tab-ci')

  const EXAMPLE_BUTTONS = [[$('ex-weak'), 'weak_subnet'], [$('ex-hard'), 'hardened_subnet'], [$('ex-near'), 'near_copy_subnet']];
  function selectExample(id) {
    state.ex = id;
    EXAMPLE_BUTTONS.forEach(([b, ex]) => b.setAttribute('aria-pressed', String(ex === id)));
    showOutput();
  }
  EXAMPLE_BUTTONS.forEach(([b, ex]) => b.addEventListener('click', () => selectExample(ex)));

  const tilt = $('tilt');
  tilt.addEventListener('mousemove', (e) => {
    if (reduce.matches) return;
    const r = tilt.getBoundingClientRect();
    const x = (e.clientX - r.left) / r.width - 0.5;
    const y = (e.clientY - r.top) / r.height - 0.5;
    tilt.style.transform = `perspective(900px) rotateY(${(x * 4).toFixed(2)}deg) rotateX(${(-y * 4).toFixed(2)}deg)`;
  });
  tilt.addEventListener('mouseleave', () => { tilt.style.transform = ''; });

  api('/api/examples')
    .then((data) => { state.data = data; showStats(); showOutput(); })
    .catch((err) => {
      ['stat-weak', 'stat-hard', 'stat-epochs', 'stat-attacks'].forEach((id) => { $(id).textContent = '–'; });
      $('stats').setAttribute('aria-busy', 'false');
      $('stats-err').textContent = `Could not load the example runs: ${err.message}`;
      $('out').textContent = 'No output: the example runs did not load.';
    });

  // ---- simulator -------------------------------------------------------------------------
  const form = $('sim-form');
  const fields = {
    example: $('f-example'), rule: $('f-rule'), scoring: $('f-scoring'), watcher: $('f-watcher'),
    colluder: $('f-colluder'), stake: $('f-stake'), copier: $('f-copier'), sybil: $('f-sybil'),
    kappa: $('f-kappa'), seed: $('f-seed'),
  };
  const defaults = {
    example: 'weak_subnet', rule: 'classic', scoring: 'scoring.py:score_exact', watcher: 'weight_copier',
    colluder: 'colluder', stake: '1500', copier: 'output_copier', sybil: '3', kappa: '0.5', seed: '7',
  };
  // A field is shown only on the examples that have the group it changes.
  const FULL = ['g-watcher', 'g-colluder', 'g-stake', 'g-copier', 'g-sybil'];
  const SHOWN = { weak_subnet: FULL, hardened_subnet: FULL, near_copy_subnet: ['g-scoring'] };
  const fieldsOn = () => SHOWN[fields.example.value] || [];
  const outputs = () => {
    $('o-stake').textContent = fields.stake.value;
    $('o-kappa').textContent = Number(fields.kappa.value).toFixed(2);
    $('o-sybil').textContent = fields.sybil.value;
    ['g-scoring', ...FULL].forEach((id) => { document.getElementById(id).hidden = !fieldsOn().includes(id); });
  };
  outputs();

  function seedValue() {
    const raw = fields.seed.value.trim();
    const n = Number(raw);
    const ok = /^\d+$/.test(raw) && Number.isSafeInteger(n) && n <= 2147483647;
    fields.seed.setAttribute('aria-invalid', String(!ok));
    $('e-seed').textContent = ok ? '' : 'Seed must be a whole number from 0 to 2147483647.';
    return ok ? n : null;
  }

  const PRESETS = {
    'p-collude': { example: 'weak_subnet', stake: '5000' },
    'p-late2': { example: 'weak_subnet', watcher: 'late_joiner' },
    'p-late3': { example: 'weak_subnet', watcher: 'late_joiner', rule: 'yuma3' },
    'p-deal': { example: 'weak_subnet', colluder: 'self_dealer', stake: '6000' },
    'p-near': { example: 'near_copy_subnet' },
    'p-fixed': { example: 'near_copy_subnet', scoring: 'scoring.py:score_near' },
  };
  const presetButton = (id) => document.getElementById(id);
  const markPreset = (id) => Object.keys(PRESETS).forEach((p) => presetButton(p).setAttribute('aria-pressed', String(p === id)));
  function setFields(values) {
    Object.entries(values).forEach(([k, v]) => { fields[k].value = v; });
    outputs();
    seedValue();
    $('sim-err').textContent = '';
  }
  form.addEventListener('input', () => { outputs(); seedValue(); markPreset(null); });
  form.addEventListener('change', () => { outputs(); markPreset(null); });

  // What the form asks the server to change, and the same run as a terminal command.
  function settings(seed) {
    const on = fieldsOn();
    const set = { 'yuma.kappa': Math.round(Number(fields.kappa.value) * 100) / 100, 'run.seed': seed };
    if (fields.rule.value !== 'classic') set['yuma.version'] = 3;
    if (fields.rule.value === 'liquid') set['yuma.liquid_alpha'] = true;
    if (on.includes('g-scoring')) set['run.scoring'] = fields.scoring.value;
    if (on.includes('g-watcher')) set['copy-validator.kind'] = fields.watcher.value;
    if (on.includes('g-colluder')) set['colluder.kind'] = fields.colluder.value;
    if (on.includes('g-stake')) set['colluder.stake'] = Number(fields.stake.value);
    if (on.includes('g-copier')) set['copycat.kind'] = fields.copier.value;
    if (on.includes('g-sybil')) set['sybil-ring.count'] = Number(fields.sybil.value);
    return set;
  }
  const FILE_VALUES = {
    'yuma.kappa': 0.5, 'run.seed': 7, 'run.scoring': 'scoring.py:score_exact', 'copy-validator.kind': 'weight_copier',
    'colluder.kind': 'colluder', 'colluder.stake': 1500, 'copycat.kind': 'output_copier', 'sybil-ring.count': 3,
  };
  const command = (example, set) => `crucible run examples/${example}/scenario.toml` +
    Object.entries(set).filter(([k, v]) => FILE_VALUES[k] !== v).map(([k, v]) => ` --set ${k}=${v}`).join('');

  // ---- charts: pay per epoch, one line per group -----------------------------------------
  const NS = $('scene').namespaceURI;
  const svg = (tag, attrs, text) => {
    const n = document.createElementNS(NS, tag);
    Object.entries(attrs).forEach(([k, v]) => n.setAttribute(k, String(v)));
    if (text !== undefined) n.textContent = text;
    return n;
  };
  const classOf = (v) => (v.profits === null ? 'benchmark' : v.profits ? 'profits' : 'contained');
  // Groups with the same verdict share a colour, so each also gets its own dash pattern.
  function lineStyles(report) {
    const seen = {};
    const out = {};
    report.verdicts.forEach((v) => {
      const key = `${v.role}:${classOf(v)}`;
      seen[key] = (seen[key] || 0) + 1;
      out[v.group] = `${classOf(v)} d${(seen[key] - 1) % 4}`;
    });
    return out;
  }
  // `unit` turns a share of emission into the percentage on the axis: 100 per miner, 100 000 per 1000 stake.
  function drawChart(node, raw, styles, unit) {
    const names = Object.keys(raw);
    const series = Object.fromEntries(names.map((k) => [k, raw[k].map((v) => v * unit)]));
    const n = names.length ? series[names[0]].length : 0;
    const max = Math.max(1e-12, ...names.flatMap((k) => series[k]));
    const W = 360, H = 170, L = 44, R = 8, T = 8, B = 22;
    const x = (i) => L + (W - L - R) * (n > 1 ? i / (n - 1) : 0.5);
    const y = (v) => H - B - (H - T - B) * (v / max);
    const kids = [];
    [0, 0.5, 1].forEach((f) => {
      kids.push(svg('line', { class: 'grid', x1: L, x2: W - R, y1: y(f * max), y2: y(f * max) }));
      kids.push(svg('text', { x: L - 6, y: y(f * max) + 4, 'text-anchor': 'end' }, `${Number((f * max).toPrecision(2))}%`));
    });
    kids.push(svg('text', { x: L, y: H - 4 }, 'epoch 1'));
    kids.push(svg('text', { x: W - R, y: H - 4, 'text-anchor': 'end' }, `epoch ${n}`));
    names.forEach((name) => {
      const points = series[name].map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
      const line = svg('polyline', { class: `ln ${styles[name] || ''}`, points });
      line.dataset.group = name;
      kids.push(line);
    });
    node.replaceChildren(...kids);
  }
  function highlight(group) {
    const box = $('charts');
    box.classList.toggle('focus', group !== null);
    box.querySelectorAll('.ln').forEach((l) => l.classList.toggle('hot', l.dataset.group === group));
  }

  let controller = null;
  let runId = 0;

  function renderResults(data, example, set) {
    const report = data.report;
    const box = $('results');
    const open = new Set([...box.querySelectorAll('details[open]')].map((d) => d.dataset.group));
    const styles = lineStyles(report);
    const scale = {};
    report.verdicts.forEach((v) => { scale[unitOf(v)] = Math.max(scale[unitOf(v)] || 0, v.score, v.benchmark); });
    const items = report.verdicts.map((v) => {
      const cls = classOf(v);
      const word = v.profits === null ? 'Benchmark' : v.profits ? 'Profits' : 'Contained';
      const d = el('details', `res ${cls}`);
      d.dataset.group = v.group;
      d.open = open.has(v.group);
      const s = el('summary');
      const swatch = svg('svg', { class: 'swatch', viewBox: '0 0 28 10', 'aria-hidden': 'true' });
      swatch.append(svg('line', { class: `ln ${styles[v.group]}`, x1: 1, x2: 27, y1: 5, y2: 5 }));
      s.append(swatch, el('span', 'name', v.group), el('span', 'kind', `${v.role} · ${v.kind} · ${v.count}`),
        el('span', `verdict ${cls}`, word));
      const meter = el('div', 'meter');
      const fill = el('div', 'fill');
      const tick = el('div', 'tick');
      const max = scale[unitOf(v)] || 1;
      tick.style.left = `${Math.min(100, (100 * v.benchmark) / max).toFixed(2)}%`;
      meter.append(fill, tick);
      meter.setAttribute('aria-hidden', 'true');
      s.append(meter);
      d.append(s, el('p', 'detail', `score ${fmtSig(v.score)} · benchmark ${fmtSig(v.benchmark)} · ${v.detail}`));
      d.addEventListener('mouseenter', () => highlight(v.group));
      d.addEventListener('mouseleave', () => highlight(null));
      d.addEventListener('focusin', () => highlight(v.group));
      d.addEventListener('focusout', () => highlight(null));
      requestAnimationFrame(() => { fill.style.transform = `scaleX(${Math.min(1, v.score / max).toFixed(4)})`; });
      return d;
    });
    box.replaceChildren(...items);

    highlight(null);
    drawChart($('chart-m'), data.timeline.miners, styles, 100);
    drawChart($('chart-v'), data.timeline.validators, styles, 100000);
    $('charts').hidden = false;
    $('cmd').textContent = `$ ${command(example, set)}`;
    $('copy-msg').textContent = '';
    $('cmd-box').hidden = false;

    const attacks = attacksOf(report);
    const paid = report.profiting;
    const head = $('headline');
    head.className = `headline ${paid.length ? 'profits' : 'contained'}`;
    head.textContent = paid.length
      ? `${paid.length} of ${attacks.length} attacks profit: ${paid.join(', ')}.`
      : attacks.length === 1 ? 'No attack profits: the one attack is contained.'
        : `No attack profits: all ${attacks.length} are contained.`;
    tween($('c-paid'), paid.length, (x) => `${Math.round(x)} of ${attacks.length}`);
    const ratio = (v) => (v.benchmark > 0 ? v.score / v.benchmark : NaN);
    const worst = attacks.filter((v) => Number.isFinite(ratio(v))).sort((p, q) => ratio(q) - ratio(p))[0];
    $('w-worst').textContent = worst ? `${worst.group}: pay against its benchmark` : 'best-paid attack against its benchmark';
    tween($('c-worst'), worst ? ratio(worst) : NaN, (x) => (Number.isFinite(x) ? `${x.toFixed(2)}×` : '–'));
    const miners = report.verdicts.filter((v) => v.role === 'miner');
    const all = miners.reduce((t, v) => t + v.total, 0);
    const honest = miners.filter((v) => v.kind === 'honest').reduce((t, v) => t + v.total, 0);
    tween($('c-honest'), all > 0 ? (100 * honest) / all : NaN, (x) => (Number.isFinite(x) ? `${Math.round(x)}%` : '–'));
  }

  // One run at a time per page: the server keeps computing a run even if the browser gives up on it, so
  // aborting and resending would only fill its run slots. While a run is in flight, a new request just
  // marks "run again with the latest settings when this one finishes".
  let pending = false;
  async function runSim() {
    $('sim-err').textContent = '';
    const seed = seedValue();
    if (seed === null) { fields.seed.focus(); return; }
    if (controller) { pending = true; return; }
    controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 30000);
    const id = ++runId;
    const box = $('results');
    box.classList.add('busy');
    box.setAttribute('aria-busy', 'true');
    $('run').disabled = true;
    const example = fields.example.value;
    const set = settings(seed);
    try {
      const data = await api('/api/run', { example, set }, controller.signal);
      if (!pending) renderResults(data, example, set);
    } catch (err) {
      if (!pending) {
        $('sim-err').textContent = err.name === 'AbortError'
          ? 'Run failed: no answer from the server within 30 seconds.' : `Run failed: ${err.message}`;
      }
    } finally {
      clearTimeout(timer);
      controller = null;
      if (pending) {
        pending = false;
        runSim();
      } else if (id === runId) {
        box.classList.remove('busy');
        box.setAttribute('aria-busy', 'false');
        $('run').disabled = false;
      }
    }
  }
  form.addEventListener('submit', (e) => { e.preventDefault(); runSim(); });
  $('reset').addEventListener('click', () => { setFields(defaults); markPreset(null); });
  function applyPreset(id) {
    setFields({ ...defaults, ...PRESETS[id] });
    markPreset(id);
    runSim();
  }
  Object.keys(PRESETS).forEach((id) => presetButton(id).addEventListener('click', () => applyPreset(id)));
  // The preset ids are looked up from PRESETS; listed here so every id stays checkable:
  // $('p-collude') $('p-late2') $('p-late3') $('p-deal') $('p-near') $('p-fixed') $('g-scoring') $('g-watcher')
  // $('g-colluder') $('g-stake') $('g-copier') $('g-sybil')

  async function copyCommand() {
    const text = $('cmd').textContent.replace(/^\$ /, '');
    if (!text) { $('copy-msg').textContent = 'Run an attack first.'; return; }
    try {
      await navigator.clipboard.writeText(text);
      $('copy-msg').textContent = 'Copied.';
    } catch (e) {
      $('copy-msg').textContent = 'Could not copy: select the command and copy it by hand.';
    }
  }
  $('copy').addEventListener('click', copyCommand);

  // ---- command palette (Ctrl/⌘K or "/") ---------------------------------------------------
  const pal = $('pal');
  const palInput = $('pal-input');
  const palList = $('pal-list');
  let lastFocus = null;
  let active = 0;
  let shown = [];

  function go(id) {
    const target = $(id);
    target.scrollIntoView({ behavior: reduce.matches ? 'auto' : 'smooth' });
    target.setAttribute('tabindex', '-1');
    target.focus({ preventScroll: true });
  }
  function runExample(example) {
    setFields({ ...defaults, example });
    markPreset(null);
    go('simulate');
    runSim();
  }
  const COMMANDS = [
    ['Go to How it works', () => go('how')],
    ['Go to Real output', () => go('showcase')],
    ['Go to Simulator', () => go('simulate')],
    ['Go to Attacks', () => go('threats')],
    ['Go to Public subnets', () => go('public')],
    ['Go to On chain', () => go('chain')],
    ['Run the weak subnet', () => runExample('weak_subnet')],
    ['Run the hardened subnet', () => runExample('hardened_subnet')],
    ['Run the near-copy subnet', () => runExample('near_copy_subnet')],
    ...Object.keys(PRESETS).map((id) => [`Run: ${presetButton(id).textContent}`, () => { go('simulate'); applyPreset(id); }]),
    ['Copy the command for the last run', () => { go('simulate'); copyCommand(); }],
    ['Show terminal output', () => { selectTab('term', false); go('showcase'); }],
    ['Show the sweep', () => { selectTab('sweep', false); go('showcase'); }],
    ['Show the CI action', () => { selectTab('ci', false); go('showcase'); }],
    ['Toggle theme', toggleTheme],
  ];

  function renderPalette() {
    const q = palInput.value.trim().toLowerCase();
    shown = COMMANDS.filter(([label]) => label.toLowerCase().includes(q));
    active = Math.min(active, Math.max(0, shown.length - 1));
    const items = shown.map(([label], i) => {
      const li = el('li', null, label);
      li.id = `pal-opt-${i}`;
      li.setAttribute('role', 'option');
      li.setAttribute('aria-selected', String(i === active));
      li.addEventListener('mousedown', (e) => { e.preventDefault(); choose(i); });
      return li;
    });
    if (!items.length) items.push(el('li', null, 'No matching command'));
    palList.replaceChildren(...items);
    if (shown.length) palInput.setAttribute('aria-activedescendant', `pal-opt-${active}`);
    else palInput.removeAttribute('aria-activedescendant');
  }
  function openPalette() {
    if (!pal.hidden) return;
    lastFocus = document.activeElement;
    pal.hidden = false;
    palInput.value = '';
    active = 0;
    renderPalette();
    palInput.focus();
  }
  function closePalette() {
    if (pal.hidden) return;
    pal.hidden = true;
    if (lastFocus && lastFocus.focus) lastFocus.focus();
  }
  function choose(i) {
    const cmd = shown[i];
    closePalette();
    if (cmd) cmd[1]();
  }
  palInput.addEventListener('input', () => { active = 0; renderPalette(); });
  palInput.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (!shown.length) return;
      active = (active + (e.key === 'ArrowDown' ? 1 : -1) + shown.length) % shown.length;
      renderPalette();
    } else if (e.key === 'Enter') {
      e.preventDefault();
      choose(active);
    } else if (e.key === 'Tab') {
      e.preventDefault(); // focus stays in the dialog
    }
  });
  pal.addEventListener('mousedown', (e) => { if (e.target === pal) closePalette(); });
  $('pal-open').addEventListener('click', openPalette);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { closePalette(); return; }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); openPalette(); return; }
    const t = e.target;
    const typing = t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
    if (e.key === '/' && !typing && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); openPalette(); }
  });
})();
