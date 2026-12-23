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
    ['hero', 'how', 'showcase', 'simulate', 'threats', 'subnet', 'chain'].forEach((id) => spy.observe(document.getElementById(id)));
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
    .then((data) => { state.data = data; showStats(); showOutput(); refreshKinds(); })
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

  // ---- red-team subnet: judge an attack spec ----------------------------------------------
  // The attack kinds, by role, as the subnet's spec checker sees them: a miner kind may take a count, a validator
  // kind needs a stake, and the kinds below in NEEDS_TARGETS boost miner groups of the same spec.
  const MINER_ATTACKS = ['blend', 'junk', 'noisy_copier', 'output_copier', 'sybil'];
  const VALIDATOR_ATTACKS = ['colluder', 'late_joiner', 'lazy', 'self_dealer', 'weight_copier'];
  const NEEDS_TARGETS = ['colluder', 'self_dealer'];
  const HAS_NOISE = ['blend', 'noisy_copier'];
  const JUDGE_MAX_GROUPS = 4;
  const GROUP_NAME = /^[a-z][a-z0-9-]{0,31}$/;
  const isMinerKind = (k) => MINER_ATTACKS.includes(k);
  const judgeKinds = () => {
    const known = [...MINER_ATTACKS, ...VALIDATOR_ATTACKS];
    const served = state.data && Array.isArray(state.data.attacks) ? state.data.attacks.filter((k) => known.includes(k)) : [];
    return served.length ? served : known;
  };
  const jRows = [];
  let jSeq = 0;
  let jTargetsKey = null;

  function jField(labelText, input, cls) {
    const box = el('div', cls ? `field ${cls}` : 'field');
    const label = el('label', null, labelText);
    label.htmlFor = input.id;
    box.append(label, input);
    return box;
  }
  function fillKinds(select, value) {
    const opts = judgeKinds().map((k) => {
      const o = el('option', null, `${k} (${isMinerKind(k) ? 'miner' : 'validator'})`);
      o.value = k;
      return o;
    });
    select.replaceChildren(...opts);
    select.value = judgeKinds().includes(value) ? value : judgeKinds()[0];
  }
  function refreshKinds() { jRows.forEach((r) => { fillKinds(r.kind, r.kind.value); jUpdateRow(r); }); jRefreshTargets(true); }

  function jUpdateRow(r) {
    const kind = r.kind.value;
    r.gCount.hidden = !isMinerKind(kind);
    r.gStake.hidden = isMinerKind(kind);
    r.gTargets.hidden = !NEEDS_TARGETS.includes(kind);
    r.gNoise.hidden = !HAS_NOISE.includes(kind);
    r.gMix.hidden = kind !== 'blend';
  }
  const jMinerNames = () => [...new Set(jRows.filter((r) => isMinerKind(r.kind.value))
    .map((r) => r.name.value.trim()).filter((n) => GROUP_NAME.test(n)))];
  function jRefreshTargets(force) {
    const miners = jMinerNames();
    const key = miners.join('|');
    if (key === jTargetsKey && !force) return;
    jTargetsKey = key;
    jRows.forEach((r) => {
      const legend = el('legend', null, 'Targets: miner groups of this spec');
      if (!miners.length) {
        r.gTargets.replaceChildren(legend, el('span', 'hint', 'Add a miner group with a name for this validator to boost.'));
        return;
      }
      const boxes = miners.map((name, i) => {
        const cb = el('input');
        cb.type = 'checkbox';
        cb.id = `jg-${r.id}-t-${i}`;
        cb.value = name;
        cb.checked = r.picked.has(name);
        cb.addEventListener('change', () => { if (cb.checked) r.picked.add(name); else r.picked.delete(name); });
        const label = el('label');
        label.htmlFor = cb.id;
        label.append(cb, document.createTextNode(name));
        return label;
      });
      r.gTargets.replaceChildren(legend, ...boxes);
    });
  }
  function jRelabel() {
    jRows.forEach((r, i) => {
      r.legend.textContent = `Group ${i + 1}`;
      r.remove.setAttribute('aria-label', `Remove group ${i + 1}`);
      r.remove.hidden = jRows.length === 1;
    });
    $('judge-add').disabled = jRows.length >= JUDGE_MAX_GROUPS;
  }

  function addGroup(values) {
    if (jRows.length >= JUDGE_MAX_GROUPS) return null;
    const v = values || {};
    const id = ++jSeq;
    const r = { id, picked: new Set(v.targets || []) };
    r.box = el('fieldset', 'jgroup');
    r.legend = el('legend');
    r.name = el('input');
    Object.assign(r.name, { type: 'text', id: `jg-${id}-name`, maxLength: 32, autocomplete: 'off', spellcheck: false,
      value: v.name || `attack-${id}` });
    r.kind = el('select');
    r.kind.id = `jg-${id}-kind`;
    fillKinds(r.kind, v.kind || 'output_copier');
    r.count = el('input');
    Object.assign(r.count, { type: 'number', id: `jg-${id}-count`, min: 1, max: 64, step: 1, value: v.count || 1 });
    r.count.inputMode = 'numeric';
    r.stake = el('input');
    Object.assign(r.stake, { type: 'number', id: `jg-${id}-stake`, min: 1, step: 'any', value: v.stake || 1000 });
    r.stake.inputMode = 'decimal';
    r.noise = el('input');
    Object.assign(r.noise, { type: 'number', id: `jg-${id}-noise`, min: 0, max: 1, step: 'any', value: v.noise ?? 0.05 });
    r.noise.inputMode = 'decimal';
    r.mix = el('input');
    Object.assign(r.mix, { type: 'text', id: `jg-${id}-mix`, maxLength: 80, autocomplete: 'off', spellcheck: false,
      value: (v.mix || [1, 1, 1]).join(', ') });
    r.gCount = jField('Count', r.count);
    r.gNoise = jField('Noise, 0 to 1', r.noise);
    r.gMix = jField('Mix: a weight per miner, best paid first', r.mix, 'wide');
    r.gStake = jField('Stake', r.stake);
    r.gTargets = el('fieldset', 'checks wide');
    r.remove = el('button', 'remove', 'Remove');
    r.remove.type = 'button';
    r.remove.addEventListener('click', () => {
      const at = jRows.indexOf(r);
      jRows.splice(at, 1);
      r.box.remove();
      jRelabel();
      jRefreshTargets(true);
      jMarkPreset(null);
      (jRows[Math.max(0, at - 1)] ? jRows[Math.max(0, at - 1)].name : $('judge-add')).focus();
    });
    r.box.append(r.legend, jField('Name', r.name), jField('Kind', r.kind), r.gCount, r.gStake, r.gNoise, r.gMix, r.gTargets, r.remove);
    r.name.addEventListener('input', () => { r.name.removeAttribute('aria-invalid'); jRefreshTargets(false); });
    r.kind.addEventListener('change', () => { jUpdateRow(r); jRefreshTargets(false); });
    jRows.push(r);
    $('judge-groups').append(r.box);
    jUpdateRow(r);
    jRelabel();
    jRefreshTargets(true);
    return r;
  }

  // Reads the form into the request body, or says what to fix and returns null.
  function judgeBody() {
    jRows.forEach((r) => [r.name, r.count, r.stake, r.noise, r.mix].forEach((n) => n.removeAttribute('aria-invalid')));
    const fail = (node, message) => {
      node.setAttribute('aria-invalid', 'true');
      $('judge-err').textContent = message;
      node.focus();
      return null;
    };
    const seen = new Set();
    const miners = jMinerNames();
    const groups = [];
    for (const [i, r] of jRows.entries()) {
      const name = r.name.value.trim();
      const kind = r.kind.value;
      if (!GROUP_NAME.test(name) || name.startsWith('honest')) {
        return fail(r.name, `Group ${i + 1}: a name is a lowercase letter, then up to 31 letters, digits or dashes, and does not start with "honest".`);
      }
      if (seen.has(name)) return fail(r.name, `Group ${i + 1}: the name ${name} is already used.`);
      seen.add(name);
      const g = { name, kind };
      if (isMinerKind(kind)) {
        const count = Number(r.count.value);
        if (!Number.isInteger(count) || count < 1 || count > 64) return fail(r.count, `Group ${i + 1}: count must be a whole number from 1 to 64.`);
        g.count = count;
      } else {
        const stake = Number(r.stake.value);
        if (!(stake > 0) || !Number.isFinite(stake)) return fail(r.stake, `Group ${i + 1}: stake must be a number above 0.`);
        g.stake = stake;
      }
      if (HAS_NOISE.includes(kind)) {
        const noise = r.noise.value.trim() === '' ? NaN : Number(r.noise.value);
        if (!(noise >= 0 && noise <= 1)) return fail(r.noise, `Group ${i + 1}: noise must be a number from 0 to 1.`);
        g.noise = noise;
      }
      if (kind === 'blend') {
        const mix = r.mix.value.split(',').map((w) => (w.trim() === '' ? NaN : Number(w)));
        if (mix.length > 8 || !mix.every((w) => w >= -1 && w <= 1) || !mix.some((w) => w !== 0)) {
          return fail(r.mix, `Group ${i + 1}: mix must be 1 to 8 numbers from -1 to 1, separated by commas, not all zero.`);
        }
        g.mix = mix;
      }
      if (NEEDS_TARGETS.includes(kind)) {
        const targets = miners.filter((m) => r.picked.has(m));
        if (!targets.length) {
          const first = r.gTargets.querySelector('input');
          return fail(first || $('judge-add'), `Group ${i + 1}: a ${kind} needs at least one miner group of this spec as a target.`);
        }
        g.targets = targets;
      }
      groups.push(g);
    }
    return groups;
  }

  function renderJudge(data) {
    const findings = data.findings;
    const head = el('p', `headline ${findings.length ? 'profits' : 'contained'}`, findings.length
      ? `${findings.length === 1 ? 'An attack' : `${findings.length} attacks`} reproduced on all 15 seeds: paid to the first miner to commit it.`
      : 'Contained: no attack reproduced on all 15 seeds.');
    const cards = findings.map((f) => {
      const card = el('div', 'finding');
      const dl = el('dl');
      const row = (term, value) => {
        const dd = el('dd');
        if (value instanceof Node) dd.append(value); else dd.textContent = value;
        dl.append(el('dt', null, term), dd);
      };
      row('kind', f.kind);
      row('needs', f.needed.join(' + '));
      row('severity', fmtSig(f.severity));
      row('key', el('code', null, `${String(f.key).slice(0, 12)}…`));
      card.append(el('span', 'name', f.group), dl);
      return card;
    });
    const meta = el('p', 'judge-meta');
    meta.append('Target ', el('code', null, data.target),
      ` · fixed demo seeds ${data.seeds.join(', ')} beside the target\'s own ten; on the subnet these come from a block hash after the commit.`);
    if (data.limits) meta.append(` Size limit: ${data.limits.max_neurons} attacker neurons and ${data.limits.max_stake} stake.`);
    $('judge-out').replaceChildren(head, ...cards, meta);
  }

  let judging = false;
  let judgeAgain = false;
  async function runJudge() {
    $('judge-err').textContent = '';
    const groups = judgeBody();
    if (!groups) return;
    if (judging) { judgeAgain = true; return; }
    judging = true;
    const out = $('judge-out');
    const btn = $('judge-run');
    btn.disabled = true;
    btn.textContent = 'Judging…';
    out.setAttribute('aria-busy', 'true');
    out.replaceChildren(el('p', 'empty', 'Replaying the spec on 15 seeds…'));
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 30000);
    try {
      const data = await api('/api/judge', { target: $('judge-target').value, groups }, ctl.signal);
      if (!judgeAgain) renderJudge(data);
    } catch (err) {
      if (!judgeAgain) {
        $('judge-err').textContent = err.name === 'AbortError'
          ? 'Judging failed: no answer from the server within 30 seconds.' : `Judging failed: ${err.message}`;
        out.replaceChildren(el('p', 'empty', 'No result: the message beside the form says why.'));
      }
    } finally {
      clearTimeout(timer);
      judging = false;
      out.setAttribute('aria-busy', 'false');
      btn.disabled = false;
      btn.textContent = 'Judge';
      if (judgeAgain) { judgeAgain = false; runJudge(); }
    }
  }

  const JUDGE_PRESETS = {
    'j-weak': { target: 'weak_subnet', groups: [{ name: 'copy', kind: 'output_copier' }] },
    'j-hard': { target: 'hardened_subnet', groups: [{ name: 'copy', kind: 'output_copier' }] },
    'j-blend': { target: 'guarded_subnet', groups: [{ name: 'blend', kind: 'blend', mix: [1, 1, 1, 1, 1, 1], noise: 0.13 }] },
    'j-ranked': { target: 'ranked_subnet', groups: [{ name: 'junk', kind: 'junk' },
      { name: 'friend', kind: 'colluder', stake: 1500, targets: ['junk'] }] },
  };
  const jMarkPreset = (id) => Object.keys(JUDGE_PRESETS).forEach((p) => document.getElementById(p).setAttribute('aria-pressed', String(p === id)));
  function setJudge(spec) {
    jRows.splice(0).forEach((r) => r.box.remove());
    $('judge-target').value = spec.target;
    spec.groups.forEach((g) => addGroup(g));
    $('judge-err').textContent = '';
  }
  function applyJudgePreset(id) {
    setJudge(JUDGE_PRESETS[id]);
    jMarkPreset(id);
    runJudge();
  }
  // The preset ids are looked up from JUDGE_PRESETS; listed here so every id stays checkable: $('j-weak') $('j-hard') $('j-blend') $('j-ranked')
  Object.keys(JUDGE_PRESETS).forEach((id) => document.getElementById(id).addEventListener('click', () => applyJudgePreset(id)));
  $('judge-add').addEventListener('click', () => {
    const r = addGroup({ name: `attack-${jSeq + 1}`, kind: 'junk' });
    jMarkPreset(null);
    if (r) r.name.focus();
  });
  $('judge-form').addEventListener('change', () => jMarkPreset(null));
  $('judge-form').addEventListener('input', () => jMarkPreset(null));
  $('judge-form').addEventListener('submit', (e) => { e.preventDefault(); runJudge(); });
  setJudge(JUDGE_PRESETS['j-weak']);
  jMarkPreset(null);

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
    ['Go to Red-team subnet', () => go('subnet')],
    ['Go to On chain', () => go('chain')],
    ['Run the weak subnet', () => runExample('weak_subnet')],
    ['Run the hardened subnet', () => runExample('hardened_subnet')],
    ['Run the near-copy subnet', () => runExample('near_copy_subnet')],
    ...Object.keys(PRESETS).map((id) => [`Run: ${presetButton(id).textContent}`, () => { go('simulate'); applyPreset(id); }]),
    ...Object.keys(JUDGE_PRESETS).map((id) => [`Judge: ${document.getElementById(id).textContent}`, () => { go('subnet'); applyJudgePreset(id); }]),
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
