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
    ['hero', 'story', 'subnet', 'tools', 'simulate', 'showcase', 'threats', 'self', 'chain', 'start'].forEach((id) => spy.observe(document.getElementById(id)));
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
    let res = await fetch(path, opts);
    for (let tries = 0; res.status === 503 && tries < 20; tries += 1) {     // all slots taken: wait for one
      await new Promise((done) => setTimeout(done, 1000));
      res = await fetch(path, opts);
    }
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) throw new Error(data && typeof data.error === 'string' ? data.error : `Request failed (${res.status})`);
    return data;
  }

  // ---- the running subnet ----------------------------------------------------------------------------
  // Read once a minute while the section is on screen. Every value is written as text, never as markup.
  const LIVE = { every: 60, old: 600, behind: 300 };
  const FOUND = { finding: 'A new attack that works', known: 'An attack found before', contained: 'Nothing that works', 'no answer': 'No answer yet' };
  const pct = (x) => `${(100 * x).toFixed(1)}%`;
  function row(cells) {
    const tr = document.createElement('tr');
    cells.forEach(([text, cls], i) => {
      const cell = document.createElement(i ? 'td' : 'th');
      if (!i) cell.scope = 'row';
      if (cls) cell.className = cls;
      cell.textContent = text;
      tr.append(cell);
    });
    return tr;
  }
  function liveSay(text, cls) {
    const node = $('live-state');
    if (node.textContent !== text) node.textContent = text;     // unchanged text is not read out again
    node.className = `live-state ${cls || ''}`;
  }
  function drawLive(s) {
    const age = s.age;
    const where = `Subnet ${s.netuid} on ${s.network === 'test' ? 'testnet' : s.network}, block ${s.block.toLocaleString('en-US')}`;
    if (age > LIVE.old) liveSay(`Out of date: last read ${Math.round(age / 60)} minutes ago. ${where}.`, 'poor');
    else liveSay(`Live. ${where}.`, 'good');
    const claims = s.validators.flatMap((v) => v.claims);
    const paid = s.neurons.some((n) => n.incentive > 0);
    const name = (n) => (n.label ? n.label[0].toUpperCase() + n.label.slice(1) : `Uid ${n.uid}`);
    const committed = new Map();
    claims.forEach((c) => committed.set(c.hotkey, Math.min(c.block, committed.get(c.hotkey) || Infinity)));
    const miners = s.neurons.filter((n) => committed.has(n.hotkey)).sort((a, b) => committed.get(a.hotkey) - committed.get(b.hotkey));
    $('live-miners').replaceChildren(...miners.map((n) => {
      // What each validator says of this miner's best attack. They are named when they do not agree.
      const each = s.validators.map((v) => [v.name, ['finding', 'known', 'contained', 'no answer'].find((state) => v.claims.some((c) => c.hotkey === n.hotkey && c.state === state)) || 'no answer']);
      const same = each.every(([, state]) => state === each[0][1]);
      const said = same ? FOUND[each[0][1]] : each.map(([who, state]) => `${who}: ${FOUND[state].toLowerCase()}`).join('; ');
      const given = [...new Set(s.validators.map((v) => pct(v.weights[n.uid] || 0)))];
      const some = given.some((g) => g !== '0.0%');
      return row([[name(n)], [committed.get(n.hotkey).toLocaleString('en-US')], [said],
        [given.join(' and '), some ? 'good' : 'poor'], [paid ? pct(n.incentive) : 'Not yet', paid ? (n.incentive > 0 ? 'good' : 'poor') : '']]);
    }));
    const known = new Set(s.validators.map((v) => v.name));
    const judges = s.neurons.filter((n) => known.has(n.label) || n.permit || Object.keys(n.weights).length).filter((n) => n.uid !== s.burn_uid && !committed.has(n.hotkey));
    const label = new Map(s.neurons.map((n) => [String(n.uid), n.uid === s.burn_uid ? 'burned' : name(n)]));
    $('live-validators').replaceChildren(...judges.map((n) => {
      const shown = Object.entries(n.weights).filter(([, w]) => w > 0).sort((a, b) => b[1] - a[1]).map(([u, w]) => `${label.get(u) || `Uid ${u}`} ${pct(w)}`);
      return row([[name(n)], [pct(n.stake)], [shown.length ? shown.join(', ') : 'Still hidden'], [paid ? pct(n.dividends) : 'Not yet', paid ? (n.dividends > 0 ? 'good' : 'poor') : '']]);
    }));
    const behind = s.validators.filter((v) => s.block - v.block > LIVE.behind).map((v) => `${v.name}'s evidence is ${s.block - v.block} blocks old. `).join('');
    $('live-note').textContent = behind + (paid
      ? 'The chain keeps new weights hidden for about an epoch, so pay follows a change with a delay. Weight that no miner earned is burned.'
      : 'Nobody has been paid yet. New weights stay hidden for about an epoch, and on a new subnet the owner\'s stake can outweigh the validators for the first 5000 blocks. Weight that no miner earned is burned.');
    const v = s.validators[0];
    const n = v && s.neurons.find((x) => x.label === v.name);
    $('live-cmd').textContent = v ? `$ crucible subnet check ${s.source}/evidence/${v.name}.json --network ${s.network} --netuid ${s.netuid}${n ? ` --validator ${n.uid}` : ''}` : '';
    $('live-body').hidden = false;
  }
  let liveTimer = 0;
  let liveBusy = false;
  async function readLive() {
    if (liveBusy) return;
    liveBusy = true;
    try {
      drawLive(await api('/api/live'));
    } catch (e) {
      $('live-body').hidden = true;
      liveSay(/not connected/.test(e.message) ? 'Not connected: this copy of the page does not follow a running subnet. The recorded results are below.'
        : 'The subnet’s server did not answer. Trying again in a minute; the recorded results are below.', '');
    } finally { liveBusy = false; }
  }
  new IntersectionObserver(([e]) => {
    clearInterval(liveTimer);
    if (!e.isIntersecting) return;
    readLive();
    liveTimer = setInterval(() => { if (!document.hidden) readLive(); }, LIVE.every * 1000);
  }, { rootMargin: '300px' }).observe($('live'));

  // ---- hero scene: three miners commit, the validators replay, the first finder is paid --------------
  // One timeline moves one packet. It waits while the hero is off screen or the tab is hidden.
  const SCENE = [
    { actor: 'finder', y: 60, seeds: 15, say: ['A finder commits the hash of an attack.', 'Validators replay it: it profits on all 15 seeds.', 'It came first, so the finder is paid.'] },
    { actor: 'copier', y: 150, seeds: 15, say: ['A copier commits the same attack, some blocks later.', 'It reproduces as well.', 'The chain shows who was first, so the copy gets 0.'] },
    { actor: 'junk', y: 240, seeds: 0, say: ['A junk miner commits an attack that does not work.', 'It profits on no seed.', 'Nothing reproduced, so it gets 0.'] },
  ];
  const scene = $('scene');
  const quiet = () => document.hidden || $('hero').classList.contains('paused') || root.classList.contains('motion-off');
  $('motion').hidden = reduce.matches;       // nothing moves then
  $('motion').addEventListener('click', () => {
    const off = root.classList.toggle('motion-off');
    $('motion').setAttribute('aria-pressed', String(off));
  });
  const wait = async (ms) => {
    for (let left = ms; left > 0; left -= 100) {
      await new Promise((done) => setTimeout(done, 100));
      while (quiet()) await new Promise((done) => setTimeout(done, 300));
    }
  };
  function moveTo(x, y, jump) {
    const pk = $('pk');
    pk.style.transition = jump ? 'none' : '';
    pk.style.transform = `translate(${x}px,${y}px)`;
    if (jump) pk.getBoundingClientRect();     // apply the jump before the next move is animated
  }
  const mark = (actor) => scene.querySelectorAll(`[data-actor="${actor}"]`);
  async function playScene() {
    const seeds = [...$('ring').children];
    for (;;) {
      scene.classList.add('live');
      scene.querySelectorAll('.on').forEach((n) => n.classList.remove('on'));
      for (const step of SCENE) {
        const [block, pill] = mark(step.actor);
        seeds.forEach((n) => n.classList.remove('hit', 'miss'));
        $('scene-n').textContent = '';
        $('pk').classList.toggle('bad', step.actor !== 'finder');
        moveTo(56, step.y, true);
        $('pk').classList.add('on');
        $('scene-cap').textContent = step.say[0];
        moveTo(196, step.y);
        await wait(800);
        block.classList.add('on');
        await wait(700);
        moveTo(330, 150);
        await wait(700);
        $('pk').classList.remove('on');
        $('scene-cap').textContent = step.say[1];
        for (const [i, n] of seeds.entries()) {
          n.classList.add(i < step.seeds ? 'hit' : 'miss');
          $('scene-n').textContent = `${Math.min(i + 1, step.seeds)}`;
          await wait(100);
        }
        await wait(500);
        $('pk').classList.add('on');
        moveTo(424, step.y);
        await wait(700);
        $('pk').classList.remove('on');
        pill.classList.add('on');
        $('scene-cap').textContent = step.say[2];
        await wait(1500);
      }
      await wait(2500);
    }
  }
  if (!reduce.matches) playScene();

  // ---- the idea in five pictures: a slide show with its text beside it ------------------------------------
  const shotPics = [...$('stage').querySelectorAll('.shot')];
  const shotButtons = [...$('shots').querySelectorAll('.shot-btn')];
  const SHOT_MS = 6000;
  let shot = 0;
  let playing = 0;        // each start or stop makes older timers stale
  function showShot(i) {
    shot = i;
    shotPics.forEach((n, k) => n.classList.toggle('on', k === i));
    shotButtons.forEach((n, k) => n.setAttribute('aria-current', String(k === i)));
  }
  function fillTo(from, to, ms) {
    const fill = $('story-fill');
    fill.style.transition = 'none';
    fill.style.transform = `scaleX(${from})`;
    fill.getBoundingClientRect();
    fill.style.transition = ms ? `transform ${ms}ms linear` : 'none';
    fill.style.transform = `scaleX(${to})`;
  }
  const at = (i) => i / shotPics.length;
  function stopStory() {
    playing += 1;
    $('story-play').textContent = 'Play';
    fillTo(at(shot + 1), at(shot + 1), 0);
  }
  async function playStory(from) {
    const mine = playing += 1;
    $('story-play').textContent = 'Pause';
    for (let i = from; i < shotPics.length; i += 1) {
      showShot(i);
      fillTo(at(i), at(i + 1), reduce.matches ? 0 : SHOT_MS);
      await new Promise((done) => setTimeout(done, SHOT_MS));
      if (mine !== playing) return;
    }
    stopStory();
  }
  $('story-play').addEventListener('click', () => {
    if ($('story-play').textContent === 'Pause') stopStory();
    else playStory(shot === shotPics.length - 1 ? 0 : shot);
  });
  shotButtons.forEach((n, i) => n.addEventListener('click', () => { showShot(i); stopStory(); }));
  fillTo(at(1), at(1), 0);

  // ---- quiet dot grid behind the hero: a slow wave of brightness, drawn at 20 frames a second ---------
  const grid = $('grid');
  const pen = grid.getContext('2d');
  let ink = '#888888';
  const readInk = () => { ink = getComputedStyle(root).getPropertyValue('--fg').trim() || ink; };
  function drawGrid(now) {
    const { width, height } = grid;
    pen.clearRect(0, 0, width, height);
    pen.fillStyle = ink;
    const gap = 28 * (devicePixelRatio || 1);
    for (let x = gap / 2; x < width; x += gap) {
      for (let y = gap / 2; y < height; y += gap) {
        const wave = Math.sin((x + y * 1.4) / (gap * 6) - now / 1800);
        pen.globalAlpha = 0.07 + 0.11 * Math.max(0, wave) ** 3;
        pen.fillRect(x, y, 2, 2);
      }
    }
  }
  function sizeGrid() {
    const k = devicePixelRatio || 1;
    grid.width = Math.round(grid.clientWidth * k);
    grid.height = Math.round(grid.clientHeight * k);
    drawGrid(performance.now());
  }
  readInk();
  new ResizeObserver(sizeGrid).observe(grid);
  new MutationObserver(() => { readInk(); drawGrid(performance.now()); }).observe(root, { attributeFilter: ['data-theme'] });
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => { readInk(); drawGrid(performance.now()); });
  if (!reduce.matches) {
    let last = 0;
    const frame = (now) => {
      if (now - last >= 50 && !quiet()) { last = now; drawGrid(now); }
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
  }

  // ---- sections below the first screen ease in once -----------------------------------------------------
  if (!reduce.matches && 'IntersectionObserver' in window) {
    const seen = new IntersectionObserver((entries) => entries.forEach((e) => {
      if (e.isIntersecting) { e.target.classList.add('in'); seen.unobserve(e.target); }
    }), { rootMargin: '0px 0px -8% 0px' });
    document.querySelectorAll('main section:not(.hero) .wrap > *').forEach((n) => {
      if (n.getBoundingClientRect().top > innerHeight) { n.classList.add('reveal'); seen.observe(n); }
    });
  }

  const percent = (v) => `${(v * 100).toFixed(1)}%`;
  const attacksOf = (report) => report.verdicts.filter((v) => v.profits !== null);

  // ---- hero stats and showcase (real runs from the server) ------------------------------
  const state = { data: null, tab: 'term', ex: 'weak_subnet' };
  const example = (id) => state.data.examples.find((e) => e.id === id);

  function showStats() {
    const weak = example('weak_subnet').report;
    const hard = example('hardened_subnet').report;
    tween($('stat-weak'), weak.profiting.length, (v) => `${Math.round(v)} of ${attacksOf(weak).length}`);
    tween($('stat-hard'), hard.profiting.length, (v) => `${Math.round(v)} of ${attacksOf(hard).length}`);
    tween($('stat-seeds'), state.data.seeds, (v) => String(Math.round(v)));
    tween($('stat-attacks'), state.data.attacks.length, (v) => String(Math.round(v)));
    $('stats').setAttribute('aria-busy', 'false');
  }

  // Out of all miner pay, what honest miners and attackers got, under two rules.
  const minerPay = (report) => {
    const rows = report.verdicts.filter((v) => v.role === 'miner');
    const all = rows.reduce((sum, v) => sum + v.total, 0);
    return rows.map((v) => ({ group: v.group, honest: v.profits === null, share: all > 0 ? v.total / all : 0 }));
  };
  function showMoney() {
    const rows = [['weak_subnet', 'Weak rule', 'pays for accuracy only'], ['hardened_subnet', 'Hardened rule', 'also rejects duplicates']].map(([id, name, what]) => {
      const pay = minerPay(example(id).report);
      const honest = pay.filter((x) => x.honest).reduce((sum, x) => sum + x.share, 0);
      const row = el('div', 'pay-row');
      const label = el('p', 'pay-name');
      label.append(el('b', null, name), ` ${what}`);
      const bar = el('div', 'pay-bar');
      bar.setAttribute('aria-hidden', 'true');
      [['honest', honest], ['cheat', 1 - honest]].forEach(([cls, share]) => {
        const part = el('span', `pay-part ${cls}`);
        part.style.flexGrow = String(share);
        const inside = pay.filter((x) => x.honest === (cls === 'honest')).map((x) => `${x.group} ${percent(x.share)}`).join(', ');
        part.title = inside;
        bar.append(part);
      });
      const said = el('p', 'pay-said');
      const n = Math.round(honest * 100);
      said.append(el('i', 'key honest'), el('b', null, String(n)), ' to honest miners', el('i', 'key cheat'), el('b', null, String(100 - n)), ' to attackers');
      row.append(label, bar, said, el('p', 'panel-note', `Attackers: ${pay.filter((x) => !x.honest).map((x) => `${x.group} ${percent(x.share)}`).join(', ')}.`));
      return row;
    });
    $('money').replaceChildren(...rows);
    $('money').setAttribute('aria-busy', 'false');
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
    .then((data) => { state.data = data; showStats(); showMoney(); showOutput(); refreshKinds(); })
    .catch((err) => {
      [$('stat-weak'), $('stat-hard'), $('stat-seeds'), $('stat-attacks')].forEach((n) => { n.textContent = '–'; });
      $('money').replaceChildren(el('p', 'empty', 'No chart: the example runs did not load.'));
      $('money').setAttribute('aria-busy', 'false');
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
    kids.push(svg('line', { class: 'cursor', x1: L, x2: L, y1: T, y2: H - B }));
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

  // ---- the pay race: each miner group's share of all miner pay up to the chosen epoch ----------------------
  let race = null;
  let raceFrame = 0;
  function showRace(epoch) {
    const paid = race.map((g) => g.sums[epoch - 1]);
    const all = paid.reduce((a, b) => a + b, 0);
    race.forEach((g, i) => {
      const share = all > 0 ? paid[i] / all : 0;
      g.bar.style.transform = `scaleX(${share.toFixed(4)})`;
      g.text.textContent = percent(share);
    });
    const slider = $('race-at');
    slider.value = String(epoch);
    slider.setAttribute('aria-valuetext', `Epoch ${epoch}`);
    $('o-race').textContent = String(epoch);
    const last = Number(slider.max);
    $('charts').querySelectorAll('.cursor').forEach((n) => { n.style.transform = `translateX(${(308 * (last > 1 ? (epoch - 1) / (last - 1) : 0.5)).toFixed(1)}px)`; });
  }
  function stopRace() { cancelAnimationFrame(raceFrame); raceFrame = 0; }
  function playRace() {
    stopRace();
    const last = Number($('race-at').max);
    if (reduce.matches || document.hidden) { showRace(last); return; }
    const t0 = performance.now();
    const step = (now) => {
      const k = Math.min(1, (now - t0) / 3500);
      showRace(Math.max(1, Math.round(1 + k * (last - 1))));
      raceFrame = k < 1 ? requestAnimationFrame(step) : 0;
    };
    raceFrame = requestAnimationFrame(step);
  }
  function setRace(data) {
    stopRace();
    race = data.report.verdicts.filter((v) => v.role === 'miner').map((v) => {
      let sum = 0;
      const row = el('div', `race-row ${v.profits === null ? 'honest' : 'cheat'}`);
      const track = el('span', 'race-track');
      const bar = el('span', 'race-bar');
      const text = el('span', 'race-n');
      track.append(bar);
      row.append(el('span', 'race-name', v.group), track, text);
      return { row, bar, text, sums: data.timeline.miners[v.group].map((x) => (sum += x * v.count)) };
    });
    $('race').replaceChildren(...race.map((g) => g.row));
    $('race-at').max = String(race[0].sums.length);
    $('player').hidden = false;
    playRace();
  }
  $('race-play').addEventListener('click', playRace);
  $('race-at').addEventListener('input', () => { stopRace(); showRace(Number($('race-at').value)); });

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
    setRace(data);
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

  function waiting(text) {
    const box = el('div', 'waiting');
    box.append(el('p', 'panel-note', text), el('span', 'skel'), el('span', 'skel'), el('span', 'skel'));
    return box;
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

  // A number that counts up for the eye, with its true value for a screen reader, so it is announced once.
  function counter(cls, to, format) {
    const box = el('span', cls);
    const moving = el('span');
    moving.setAttribute('aria-hidden', 'true');
    box.append(moving, el('span', 'vh', format(to)));
    tween(moving, to, format);
    return box;
  }

  // Every seed the attack was replayed on: a tick when it profits there, a cross when it does not.
  function seedBoard(replay) {
    const box = el('div', 'board');
    const hits = replay.filter((s) => s.profits).length;
    const line = el('p', 'board-line');
    line.append(counter('board-n', hits, (v) => String(Math.round(v))), ` of ${replay.length} seeds profit. It takes all ${replay.length}.`);
    const cells = el('div', 'cells');
    cells.setAttribute('aria-hidden', 'true');
    replay.forEach((s, i) => {
      const c = el('span', `cell ${s.profits ? 'hit' : 'miss'}${s.fixed ? '' : ' drawn'}`, s.profits ? '✓' : '✕');
      c.title = `Seed ${s.seed}`;
      c.style.transitionDelay = `${i * 55}ms`;
      cells.append(c);
    });
    const fixed = replay.filter((s) => s.fixed).length;
    box.append(line, cells, el('p', 'panel-note', `The spec as you sent it. ${fixed} seeds belong to the target; the ${replay.length - fixed} outlined ones come from a later block on the subnet.`));
    return box;
  }

  function payLedger(pay) {
    const box = el('div', 'ledger');
    [['First miner to commit it', pay.first, 'good'], ['Anyone who commits it later', pay.copy, 'poor'], ['Burned', pay.burned, 'rest']].forEach(([who, share, cls]) => {
      const row = el('div', `led ${cls}`);
      const bar = el('span', 'led-bar');
      const fill = el('span', 'led-fill');
      fill.style.transform = 'scaleX(0)';
      bar.append(fill);
      row.append(el('span', 'led-who', who), counter('led-n', share, percent), bar);
      box.append(row);
      requestAnimationFrame(() => requestAnimationFrame(() => { fill.style.transform = `scaleX(${share.toFixed(4)})`; }));
    });
    box.append(el('p', 'panel-note', 'Share of miner pay in a round where this is the only finding, by the subnet\'s own pay rule.'));
    return box;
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
    const step = (n, title, ...body) => {
      const li = el('li', 'jstep');
      li.append(el('span', 'jnum', n), el('h4', null, title), ...body);
      return li;
    };
    const steps = el('ol', 'jsteps');
    const later = el('div', 'verdict-box');
    later.append(head, ...cards);
    steps.append(
      step(1, 'Commit', el('p', 'panel-note', 'The spec fits this target\'s limits. On the subnet its hash goes on chain first, and the spec is served after that.')),
      step(2, 'Replay', seedBoard(data.replay)),
      step(3, 'Verdict', later),
      step(4, 'Pay', payLedger(data.pay)));
    $('judge-out').replaceChildren(steps, meta);
    requestAnimationFrame(() => steps.classList.add('go'));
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
    out.replaceChildren(waiting('Replaying the spec on 15 seeds…'));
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

  // ---- owner tools: price to break, and fix check -------------------------------------------------------
  const picked = (select) => select.options[select.selectedIndex].text;
  function toolTable(caption, rows, cell) {
    const wrap = el('div', 'table-wrap');
    wrap.tabIndex = 0;
    wrap.setAttribute('role', 'region');
    wrap.setAttribute('aria-label', caption);
    const table = el('table', 'small-table');
    const rules = [...new Set(rows.map((x) => x.bond_rule))];
    const top = el('tr');
    ['Attack', ...rules.map((x) => (x === 'classic' ? 'Classic Yuma' : 'Yuma 3'))].forEach((x) => {
      const th = el('th', null, x);
      th.scope = 'col';
      top.append(th);
    });
    const body = el('tbody');
    [...new Set(rows.map((x) => x.attack))].forEach((attack) => {
      const tr = el('tr');
      const th = el('th', null, attack);
      th.scope = 'row';
      tr.append(th);
      rules.forEach((rule) => {
        const [text, cls] = cell(rows.find((x) => x.attack === attack && x.bond_rule === rule));
        const td = el('td');
        td.append(el('span', `tag ${cls}`, text));
        tr.append(td);
      });
      body.append(tr);
    });
    const thead = el('thead');
    thead.append(top);
    table.append(el('caption', null, caption), thead, body);
    wrap.append(table);
    return wrap;
  }
  const sameCommand = (command) => {
    const box = el('div', 'cmd');
    box.append(el('p', 'label', 'The same from a terminal'), el('pre', 'term', `$ ${command}`));
    return box;
  };

  function renderPrice(data) {
    const broken = data.percent !== null;
    const head = el('div', 'price-head');
    head.append(broken ? counter('price-n', data.percent, (v) => `${Math.round(v)}%`) : el('span', 'price-n', `over ${data.most}%`));
    head.append(el('p', `price-say ${broken && data.percent < 20 ? 'bad' : ''}`, !broken
      ? 'No attack tried is paid without a majority of the stake behind it.'
      : data.percent === 0 ? `${data.attack} is paid with no help at all.` : `of the stake colluding is enough for ${data.attack} to be paid.`));
    const gauge = el('div', 'gauge');
    gauge.setAttribute('aria-hidden', 'true');
    const needle = el('span', 'needle');
    needle.style.left = '0%';
    gauge.append(needle);
    const scale = el('div', 'scale');
    scale.setAttribute('aria-hidden', 'true');
    ['0%', '25%', '50%'].forEach((x) => scale.append(el('span', null, x)));
    $('price-out').replaceChildren(head, gauge, scale,
      toolTable('Smallest share that gets each attack paid', data.rows, (x) => (x.percent === null ? [`over ${data.most}%`, 'good'] : x.percent === 0 ? ['free', 'poor'] : [`${x.percent}%`, x.percent < 20 ? 'poor' : 'mid'])),
      el('p', 'panel-note', `On all of ${data.seeds} seeds. This covers the attacks listed, not every attack.`), sameCommand(data.command));
    const share = (broken ? data.percent : 50) / 50;
    requestAnimationFrame(() => requestAnimationFrame(() => { needle.style.left = `${(share * 100).toFixed(1)}%`; }));
  }

  const STATES = { closed: ['✓ closed', 'good'], contained: ['contained', 'rest'], 'still open': ['still open', 'poor'], OPENED: ['newly opened', 'poor'] };
  function renderFix(data) {
    const count = (state) => data.rows.filter((x) => x.state === state).length;
    const head = el('p', `headline ${data.clean ? 'contained' : 'profits'}`, data.clean
      ? 'Every attack tried is closed or contained.' : `${count('still open') + count('OPENED')} of ${data.rows.length} checks are still open.`);
    const counts = el('div', 'counts');
    [['closed', 'closed'], ['still open', 'still open'], ['OPENED', 'newly opened']].forEach(([state, label]) => {
      const box = el('div', 'count-box');
      box.append(counter('num', count(state), (v) => String(Math.round(v))), el('span', 'what', label));
      counts.append(box);
    });
    $('fix-out').replaceChildren(head, counts, toolTable('Each attack, old rule to new rule', data.rows, (x) => STATES[x.state]),
      el('p', 'panel-note', `Order of honest pay: ${data.honest_before.toFixed(2)} before, ${data.honest_after.toFixed(2)} after. 1 means better honest miners always earn more.${data.honest_worse ? ' It got worse.' : ''}`),
      sameCommand(data.command));
  }

  // One run per tool at a time: its button waits, so an old answer can never land on a newer choice.
  async function runTool(kind, path, body, render, busyText) {
    const btn = $(`${kind}-run`);
    if (btn.disabled) return;
    const out = $(`${kind}-out`);
    const err = $(`${kind}-err`);
    const fields = [...$(`${kind}-form`).querySelectorAll('select')];
    const name = btn.textContent;
    err.textContent = '';
    btn.disabled = true;
    fields.forEach((f) => { f.disabled = true; });
    btn.textContent = 'Running…';
    out.setAttribute('aria-busy', 'true');
    out.replaceChildren(waiting(busyText));
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 90000);
    try {
      render(await api(path, body, ctl.signal));
    } catch (e) {
      err.textContent = e.name === 'AbortError' ? 'No answer from the server within 90 seconds.' : `That did not work: ${e.message}`;
      out.replaceChildren(el('p', 'empty', 'No result: the message above says why.'));
    } finally {
      clearTimeout(timer);
      out.setAttribute('aria-busy', 'false');
      btn.disabled = false;
      fields.forEach((f) => { f.disabled = false; });
      btn.textContent = name;
    }
  }
  function runPrice() {
    return runTool('price', '/api/price', { rule: $('price-rule').value, copying: Number($('price-copying').value) }, renderPrice,
      `Searching for the price of ${picked($('price-rule'))}…`);
  }
  function runFix() {
    const [before, after] = [$('fix-before'), $('fix-after')];
    after.removeAttribute('aria-invalid');
    if (before.value === after.value) {
      after.setAttribute('aria-invalid', 'true');
      $('fix-err').textContent = 'Choose two different rules.';
      after.focus();
      return undefined;
    }
    return runTool('fix', '/api/fix-check', { before: before.value, after: after.value }, renderFix, 'Replaying every built-in attack on both rules…');
  }
  $('price-form').addEventListener('submit', (e) => { e.preventDefault(); runPrice(); });
  $('fix-form').addEventListener('submit', (e) => { e.preventDefault(); runFix(); });
  // runTool looks its parts up by tool name; listed here so every id stays checkable:
  // $('price-run') $('price-out') $('price-err') $('fix-run') $('fix-out')

  // ---- "Run it" on each attack card ------------------------------------------------------------------------
  // On a narrow screen the form is above the result, so go to the result.
  const goSim = () => go(matchMedia('(max-width: 900px)').matches ? 'headline' : 'simulate');
  const TRY = {
    copycat: () => { go('judge-h'); applyJudgePreset('j-weak'); },
    blend: () => { go('judge-h'); applyJudgePreset('j-blend'); },
    junk: () => { go('judge-h'); applyJudgePreset('j-ranked'); },
    near: () => { goSim(); applyPreset('p-near'); },
    collude: () => { goSim(); applyPreset('p-collude'); },
    deal: () => { goSim(); applyPreset('p-deal'); },
    late: () => { goSim(); applyPreset('p-late2'); },
    sybil: () => runWith({}),
    weight: () => runWith({}),
    lazy: () => runWith({ watcher: 'lazy' }),
  };
  function runWith(values) {
    setFields({ ...defaults, ...values });
    markPreset(null);
    goSim();
    runSim();
  }
  document.querySelectorAll('[data-try]').forEach((b) => b.addEventListener('click', () => TRY[b.dataset.try]()));

  // ---- start here: one tab per role, and copy buttons ------------------------------------------------------
  const ROLES = [[$('role-owner'), $('panel-owner')], [$('role-miner'), $('panel-miner')], [$('role-validator'), $('panel-validator')]];
  function pickRole(i, focus) {
    ROLES.forEach(([tab, panel], k) => {
      tab.setAttribute('aria-selected', String(k === i));
      tab.tabIndex = k === i ? 0 : -1;
      panel.hidden = k !== i;
    });
    if (focus) ROLES[i][0].focus();
  }
  ROLES.forEach(([tab], i) => {
    tab.addEventListener('click', () => pickRole(i, false));
    tab.addEventListener('keydown', (e) => {
      const moves = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: ROLES.length - 1 };
      if (!(e.key in moves)) return;
      e.preventDefault();
      pickRole((moves[e.key] + ROLES.length) % ROLES.length, true);
    });
  });
  document.querySelectorAll('[data-copy]').forEach((b) => b.addEventListener('click', async () => {
    const text = document.getElementById(b.dataset.copy).textContent.replace(/^\$ /, '');
    let said = 'Copied';
    try { await navigator.clipboard.writeText(text); } catch (e) { said = 'Select and copy by hand'; }
    b.textContent = said;
    $('copied').textContent = `${said}: ${text}`;
    setTimeout(() => { b.textContent = 'Copy'; }, 1800);
  }));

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
    ['Go to The idea in five pictures', () => go('story')],
    ['Go to How the subnet works', () => go('subnet')],
    ['Go to Judge an attack', () => go('judge-h')],
    ['Go to Owner tools', () => go('tools')],
    ['Find the price to break a rule', () => { go('tools'); runPrice(); }],
    ['Check whether a fix worked', () => { go('tools'); runFix(); }],
    ['Go to Real output', () => go('showcase')],
    ['Go to Simulator', () => go('simulate')],
    ['Go to Attacks', () => go('threats')],
    ['Go to Attacks on our own rules', () => go('self')],
    ['Go to the live subnet', () => go('live')],
    ['Go to Proof on a chain', () => go('chain')],
    ['Go to Start here', () => go('start')],
    ['Run the weak subnet', () => runExample('weak_subnet')],
    ['Run the hardened subnet', () => runExample('hardened_subnet')],
    ['Run the near-copy subnet', () => runExample('near_copy_subnet')],
    ...Object.keys(PRESETS).map((id) => [`Run: ${presetButton(id).textContent}`, () => { go('simulate'); applyPreset(id); }]),
    ...Object.keys(JUDGE_PRESETS).map((id) => [`Judge: ${document.getElementById(id).textContent}`, () => { go('judge-h'); applyJudgePreset(id); }]),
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
