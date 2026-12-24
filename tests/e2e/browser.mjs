// Drives the web app in headless Chrome over the DevTools protocol and prints what the page showed as JSON.
// Usage: node browser.mjs <page url> <chrome executable> <viewport width>
// Run by tests/test_e2e.py, which checks the output against the server and the model.
import { spawn } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const [url, chromePath, widthArg] = process.argv.slice(2);
const width = Number(widthArg);
const PRESETS = ['p-collude', 'p-late2', 'p-late3', 'p-deal', 'p-near', 'p-fixed'];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const profile = mkdtempSync(join(tmpdir(), 'crucible-e2e-'));
const chrome = spawn(chromePath, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
  '--no-first-run', '--no-default-browser-check', '--disable-extensions', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
let chromeExit = null;   // set if Chrome stops (or cannot start) before we are done
let chromeErr = '';      // the tail of Chrome's stderr, for the error message
chrome.on('exit', (code, signal) => { chromeExit = signal || code; });
chrome.on('error', (e) => { chromeExit = e.code || e.message; });
chrome.stderr.on('data', (d) => { chromeErr = (chromeErr + d).slice(-1500); });

// Chrome writes the port on the first line of this file once it listens. A cold CI runner can take well over
// 10 s, and the file can be seen before its first line is complete, so wait for a whole number.
async function devToolsPort() {
  const portFile = join(profile, 'DevToolsActivePort');
  for (let i = 0; i < 240 && chromeExit === null; i++) {   // up to 30 s
    if (existsSync(portFile)) {
      const lines = readFileSync(portFile, 'utf8').split('\n');
      if (lines.length > 1 && /^\d+$/.test(lines[0].trim())) return lines[0].trim();
    }
    await sleep(125);
  }
  const why = chromeExit === null ? 'within 30 s' : `before it exited (${chromeExit})`;
  throw new Error(`Chrome did not open its DevTools port ${why}\n${chromeErr}`);
}

async function main() {
  const port = await devToolsPort();
  const target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find((t) => t.type === 'page');
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.addEventListener('open', resolve); ws.addEventListener('error', reject); });

  let id = 0;
  const waiting = new Map();
  const problems = [];          // console errors, uncaught exceptions, CSP reports
  const runRequests = new Map(); // requestId -> request body
  const runs = [];               // { request, response } for every /api/run the page made
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    waiting.set(++id, (d) => (d.error ? reject(new Error(`${method}: ${d.error.message}`)) : resolve(d.result)));
    ws.send(JSON.stringify({ id, method, params }));
  });
  ws.addEventListener('message', async (m) => {
    const d = JSON.parse(m.data);
    if (d.id) { waiting.get(d.id)(d); waiting.delete(d.id); return; }
    if (d.method === 'Runtime.exceptionThrown') problems.push(`exception: ${d.params.exceptionDetails.exception?.description || d.params.exceptionDetails.text}`);
    if (d.method === 'Runtime.consoleAPICalled' && ['error', 'warning'].includes(d.params.type)) problems.push(`console.${d.params.type}: ${d.params.args.map((a) => a.value ?? a.description).join(' ')}`);
    if (d.method === 'Log.entryAdded' && ['error', 'warning'].includes(d.params.entry.level)) problems.push(`log: ${d.params.entry.text}`);
    if (d.method === 'Network.requestWillBeSent' && d.params.request.url.endsWith('/api/run')) runRequests.set(d.params.requestId, d.params.request.postData);
    if (d.method === 'Network.loadingFinished' && runRequests.has(d.params.requestId)) {
      const body = await send('Network.getResponseBody', { requestId: d.params.requestId });
      runs.push({ request: JSON.parse(runRequests.get(d.params.requestId)), response: JSON.parse(body.body) });
    }
  });
  const evaluate = async (expression) => {
    const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(`page script failed: ${r.exceptionDetails.text}`);
    return r.result.value;
  };
  const until = async (expression, what, ms = 30000) => {
    for (let t = 0; t < ms; t += 100) { if (await evaluate(expression)) return; await sleep(100); }
    throw new Error(`timed out waiting for ${what}`);
  };

  await send('Runtime.enable'); await send('Log.enable'); await send('Network.enable'); await send('Page.enable');
  await send('Emulation.setDeviceMetricsOverride', { width, height: 900, deviceScaleFactor: 1, mobile: width < 600 });
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
  await send('Page.navigate', { url });
  await until(`document.getElementById('stats')?.getAttribute('aria-busy') === 'false'`, 'the example runs to load');

  const out = { width, problems, runs, presets: {} };
  out.stats = await evaluate(`Object.fromEntries(['stat-weak','stat-hard','stat-seeds','stat-attacks']
    .map((i) => [i, document.getElementById(i).textContent]))`);
  out.statsError = await evaluate(`document.getElementById('stats-err')?.textContent || ''`);

  for (const preset of PRESETS) {
    const before = runs.length;
    await evaluate(`document.getElementById('${preset}').click()`);
    await until(`!document.getElementById('run').disabled`, `${preset} to finish`);
    for (let t = 0; t < 5000 && runs.length === before; t += 50) await sleep(50);   // the response body is read after the page has it
    out.presets[preset] = await evaluate(`({
      runIndex: ${runs.length - 1}, newRuns: ${runs.length - before},
      headline: document.getElementById('headline').textContent,
      paid: document.getElementById('c-paid').textContent,
      command: document.getElementById('cmd').textContent,
      error: document.getElementById('sim-err').textContent,
      rows: [...document.querySelectorAll('#results details')].map((d) => ({
        group: d.dataset.group, verdict: d.querySelector('.verdict').textContent })),
      lines: document.querySelectorAll('#charts .ln').length,
    })`);
  }
  // The judge and the owner tools, one after the other: the server runs two jobs at a time.
  const text = (sel) => `document.querySelector('${sel}')?.textContent || ''`;
  out.judge = {};
  for (const id of ['j-weak', 'j-hard']) {
    await evaluate(`document.getElementById('${id}').click()`);
    await until(`document.getElementById('judge-out').getAttribute('aria-busy') === 'false' && !document.getElementById('judge-run').disabled`, id);
    out.judge[id] = await evaluate(`({ cells: [...document.querySelectorAll('.cell')].map((c) => c.textContent).join(''),
      headline: ${text('#judge-out .headline')}, pay: [...document.querySelectorAll('.led-n .vh')].map((n) => n.textContent),
      error: ${text('#judge-err')} })`);
  }
  out.tools = {};
  for (const [kind, shown] of [['price', '.price-n .vh'], ['fix', '#fix-out .headline']]) {
    await evaluate(`document.getElementById('${kind}-run').click()`);
    await until(`!document.getElementById('${kind}-run').disabled`, `${kind} to finish`, 90000);
    out.tools[kind] = await evaluate(`({ shown: ${text(shown)}, error: ${text(`#${kind}-err`)},
      rows: document.querySelectorAll('#${kind}-out tbody tr').length })`);
  }
  await evaluate(`(() => { const [a, b] = [document.getElementById('fix-before'), document.getElementById('fix-after')]; b.value = a.value; document.getElementById('fix-run').click(); })()`);
  out.tools.same = await evaluate(`({ error: ${text('#fix-err')}, invalid: document.getElementById('fix-after').getAttribute('aria-invalid') })`);
  // The picture story, the money chart, the role tabs, and "Run it" on every attack card.
  out.story = await evaluate(`[...document.querySelectorAll('.shot-btn')].map((b, i) => { b.click();
    return [...document.querySelectorAll('.shot')].map((s) => s.classList.contains('on')).indexOf(true) === i
      && document.querySelectorAll('.shot.on').length === 1 && b.getAttribute('aria-current') === 'true'; })`);
  await evaluate(`document.getElementById('story-play').click()`);
  out.playing = await evaluate(`({ button: ${text('#story-play')}, first: document.querySelector('.shot').classList.contains('on') })`);
  await evaluate(`document.getElementById('story-play').click()`);
  out.money = await evaluate(`[...document.querySelectorAll('.pay-said')].map((p) => [...p.querySelectorAll('b')].map((b) => b.textContent))`);
  out.roles = await evaluate(`['owner', 'miner', 'validator'].map((r) => { document.getElementById('role-' + r).click();
    return [...document.querySelectorAll('.role')].filter((p) => !p.hidden).map((p) => p.id).join(); })`);
  out.tries = {};
  for (const key of await evaluate(`[...document.querySelectorAll('[data-try]')].map((b) => b.dataset.try)`)) {
    await evaluate(`document.getElementById('headline').textContent = ''; document.getElementById('judge-out').replaceChildren(); document.querySelector('[data-try="${key}"]').click()`);
    await until(`(${text('#headline')} || ${text('#judge-out .headline')}) && !document.getElementById('run').disabled && !document.getElementById('judge-run').disabled`, `the ${key} card`);
    out.tries[key] = await evaluate(`({ said: ${text('#headline')} || ${text('#judge-out .headline')}, error: ${text('#sim-err')} + ${text('#judge-err')},
      race: [...document.querySelectorAll('.race-n')].map((n) => n.textContent), epoch: ${text('#o-race')} })`);
  }
  out.scene = await evaluate(`({ caption: ${text('#scene-cap')}, live: document.getElementById('scene').classList.contains('live') })`);
  out.unseen = await evaluate(`document.querySelectorAll('.reveal').length`);
  out.overflow = await evaluate('document.documentElement.scrollWidth - document.documentElement.clientWidth');
  ws.close();
  return out;
}

let code = 0;
try {
  process.stdout.write(JSON.stringify(await main()));
} catch (e) {
  process.stderr.write(String(e && e.stack || e));
  code = 1;
} finally {
  chrome.kill();
  await sleep(300);
  try { rmSync(profile, { recursive: true, force: true }); } catch { /* Chrome may still hold a file; the OS temp folder is cleaned later */ }
}
process.exit(code);
