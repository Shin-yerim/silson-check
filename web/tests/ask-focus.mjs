// Run after npm run build: node tests/ask-focus.mjs
// Uses an isolated headless Chrome profile and synthetic HTTP fixtures; no API/LLM server.
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, writeFile, mkdtemp, rm, mkdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, extname } from 'node:path';
import { spawn } from 'node:child_process';
import { CERT_ASKS, VISIT_ASKS, fieldStep } from '../src/lib/fieldFocus.js';

const schema = await readFile(new URL('../../schemas.py', import.meta.url), 'utf8');
const codes = [...schema.match(/AskCode = Literal\[([\s\S]*?)\]/)[1].matchAll(/"(ASK_[A-Z_]+)"/g)].map(x => x[1]);
assert.deepEqual([...CERT_ASKS, ...VISIT_ASKS, 'ASK_IMPROVEMENT'].sort(), [...codes].sort());
assert.equal(fieldStep('ASK_PURPOSE'), null);
assert.equal(fieldStep('QUESTION'), 2);
const meta = {
  llm_available: false, cause: { disease: '질병', injury: '상해' }, treatment: { eswt: '체외충격파' },
  disease: { calcific_tendinitis: '석회성 건염' }, body_part: { shoulder: '어깨' },
  facility: { clinic: '의원' }, coverage: { three_nonbenefit: '3대비급여' }, answer_layer: {},
};
const version = { doc_id: 'TEST', product_name: 'Synthetic (26.07)', version_label: '26.07', generation: 5 };
const certificate = { product_name: version.product_name, insurer: 'KB손해보험', contract_date: '2026-07-29', coverages: [] };
let requests = [], autoBilling = false;
const answer = { amount_krw: 70000, amount_status: 'computed', status_text: '계산했어요', doc_id: 'TEST', disclaimer: '합성 테스트', layers: [], used_llm: false, asks: codes.map(code => ({ code, text: code })) };
const liveApi = process.argv.includes('--live-api');
let apiProcess, apiPort, responses = [];
if (liveApi) {
  const reservation = createServer();
  await new Promise(resolve => reservation.listen(0, '127.0.0.1', resolve));
  apiPort = reservation.address().port;
  await new Promise(resolve => reservation.close(resolve));
  apiProcess = spawn(process.env.PYTHON ?? 'python', ['-m', 'uvicorn', 'api.main:app', '--host', '127.0.0.1', '--port', String(apiPort)], {
    cwd: new URL('../../', import.meta.url), windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, PYTHONUTF8: '1', OPENAI_API_KEY: '' },
  });
  let log = ''; apiProcess.stdout.on('data', c => log += c); apiProcess.stderr.on('data', c => log += c);
  let ready = false;
  for (let i = 0; i < 200; i++) {
    if (apiProcess.exitCode !== null) throw new Error(`Isolated API failed: ${log}`);
    try { ready = (await fetch(`http://127.0.0.1:${apiPort}/api/health`)).ok; } catch {}
    if (ready) break;
    await new Promise(r => setTimeout(r, 100));
  }
  if (!ready) { apiProcess.kill(); throw new Error(`API startup timeout: ${log}`); }
}
const server = createServer(async (req, res) => {
  try {
    if (req.url.startsWith('/api/')) {
      let body = ''; for await (const chunk of req) body += chunk;
      if (liveApi) {
        if (req.url === '/api/answer') {
          const request = JSON.parse(body);
          assert.equal(request.use_llm, false, 'Paid LLM requests are forbidden in this E2E');
          requests.push(request);
        }
        const upstream = await fetch(`http://127.0.0.1:${apiPort}${req.url}`, { method: req.method, headers: { 'Content-Type': 'application/json' }, ...(body ? { body } : {}) });
        const text = await upstream.text();
        if (req.url === '/api/answer') responses.push(JSON.parse(text));
        res.statusCode = upstream.status; res.setHeader('Content-Type', 'application/json'); res.end(text); return;
      }
      let value;
      switch (req.url) {
        case '/api/meta': value = meta; break;
        case '/api/versions': value = [version]; break;
        case '/api/examples': value = []; break;
        case '/api/hints': value = autoBilling ? { billing_default: 'nonbenefit', billing_reason: 'fixture' } : {}; break;
        case '/api/certificate': value = { certificate }; break;
        case '/api/certificate/form': value = { certificate, default_coverages: ['three_nonbenefit'], version: { generation: 5, pick: { status: 'ok', doc_id: 'TEST' } } }; break;
        case '/api/answer': requests.push(JSON.parse(body)); value = answer; break;
        default: throw new Error(`Unexpected API: ${req.url}`);
      }
      res.setHeader('Content-Type', 'application/json'); res.end(JSON.stringify(value)); return;
    }
    const pathname = new URL(req.url, 'http://localhost').pathname;
    const path = pathname === '/' ? 'index.html' : pathname.slice(1);
    const data = await readFile(new URL(`../dist/${path}`, import.meta.url));
    res.setHeader('Content-Type', ({ '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml' })[extname(path)] ?? 'application/octet-stream');
    res.end(data);
  } catch (error) { res.statusCode = 500; res.end(String(error)); }
});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const profile = await mkdtemp(join(tmpdir(), 'ask-focus-'));
const chrome = spawn(process.env.CHROME_PATH ?? 'C:/Program Files/Google/Chrome/Application/chrome.exe', [
  '--headless=new', '--no-first-run', '--no-default-browser-check', '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank',
], { windowsHide: true, stdio: ['ignore', 'ignore', 'pipe'] });
let ws;
try {
  const endpoint = await new Promise((resolve, reject) => {
    let log = ''; const timeout = setTimeout(() => reject(new Error('Chrome startup timeout')), 15000);
    chrome.on('error', reject);
    chrome.stderr.on('data', chunk => { log += chunk; const match = log.match(/DevTools listening on (ws:\/\/\S+)/); if (match) { clearTimeout(timeout); resolve(match[1]); } });
  });
  ws = new WebSocket(endpoint);
  await new Promise(resolve => ws.addEventListener('open', resolve, { once: true }));
  let seq = 0; const pending = new Map(); const errors = [];
  ws.addEventListener('message', event => {
    const msg = JSON.parse(event.data);
    if (msg.method === 'Runtime.exceptionThrown') errors.push(msg.params.exceptionDetails);
    if (msg.id) { const task = pending.get(msg.id); pending.delete(msg.id); msg.error ? task.reject(msg.error) : task.resolve(msg.result); }
  });
  const send = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    const id = ++seq; pending.set(id, { resolve, reject }); ws.send(JSON.stringify({ id, method, params, sessionId }));
  });
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  const cdp = (method, params) => send(method, params, sessionId);
  await cdp('Runtime.enable'); await cdp('Page.enable');
  const evaluate = async expression => {
    const result = await cdp('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    assert.ok(!result.exceptionDetails, JSON.stringify(result.exceptionDetails)); return result.result.value;
  };
  const wait = async expression => {
    for (let i = 0; i < 100; i++) { if (await evaluate(expression)) return; await new Promise(r => setTimeout(r, 30)); }
    throw new Error(`Timed out: ${expression}; ${JSON.stringify(await evaluate(`({ error: document.querySelector('#submit-error')?.textContent, focus: document.activeElement?.tagName })`))}; requests=${requests.length}; API error=${JSON.stringify(responses.at(-1)?.detail)}`);
  };
  const click = selector => evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
  const pointerClick = async (selector, mobile) => {
    await evaluate(`document.querySelector(${JSON.stringify(selector)}).scrollIntoView({block:'center',behavior:'instant'})`);
    await evaluate(`new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))`);
    const { x, y } = await evaluate(`{ const r = document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect(); ({x:r.x+r.width/2, y:r.y+r.height/2}); }`);
    assert.equal(await evaluate(`document.elementFromPoint(${x}, ${y})?.closest(${JSON.stringify(selector)}) === document.querySelector(${JSON.stringify(selector)})`), true, `Pointer target ${selector} at ${x}, ${y}`);
    if (mobile) {
      await cdp('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
      await cdp('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    } else {
      await cdp('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1 });
      await cdp('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 });
    }
  };
  const fill = (selector, value) => evaluate(`{ const el = document.querySelector(${JSON.stringify(selector)}); el.value = ${JSON.stringify(value)}; el.dispatchEvent(new Event('input', {bubbles:true})); el.dispatchEvent(new Event('change', {bubbles:true})); }`);
  const result = async () => { await evaluate(`document.querySelectorAll('.steps button')[3].click()`); await wait(`document.querySelector('.app').dataset.view === 'result'`); };
  const goto = async (code, expected = code, button = false) => {
    await result();
    await evaluate(`{ const ask = [...document.querySelectorAll('.ask')].find(el => el.textContent.includes(${JSON.stringify(code)})); ask.querySelector(${JSON.stringify(button ? '.go' : '.ask-question')}).click(); }`);
    await wait(`document.querySelector('.app').dataset.view === 'form' && document.activeElement?.closest('[data-ask]')?.dataset.ask === ${JSON.stringify(expected)}`);
    assert.equal(await evaluate(`document.activeElement.closest('[data-ask]').classList.contains('flash-need')`), true, code);
    assert.equal(await evaluate(`!!document.activeElement.checkVisibility()`), true, code);
    await new Promise(r => setTimeout(r, 400));
    assert.equal(await evaluate(`{ const r = document.activeElement.getBoundingClientRect(); r.bottom > 0 && r.top < innerHeight; }`), true, `${code} in viewport`);
    assert.equal(await evaluate(`document.querySelector('.step.now .s-name').textContent`), CERT_ASKS.includes(code) ? '보험증권' : '진료 정보');
  };
  for (const [width, height, mobile] of [[1440, 1000, false], [390, 844, true]]) {
    requests = []; autoBilling = false;
    await cdp('Emulation.setDeviceMetricsOverride', { width, height, mobile, deviceScaleFactor: 1 });
    if (liveApi) {
      const shots = new URL('../dist/ask-focus-e2e/', import.meta.url);
      await mkdir(shots, { recursive: true });
      const screenshot = async name => {
        const { data } = await cdp('Page.captureScreenshot', { format: 'png' });
        await writeFile(new URL(`${mobile ? 'mobile' : 'desktop'}-${name}.png`, shots), Buffer.from(data, 'base64'));
      };
      for (const target of ['.ask-question', '.go']) {
        responses = []; requests = [];
        await cdp('Page.navigate', { url: `http://127.0.0.1:${server.address().port}/?dev` });
        await wait(`!!document.querySelector('.tabs button')`);
        // Real UI must explicitly disable LLM before submitting to the real API.
        await evaluate(`{ const el = document.querySelector('.dev input[type="checkbox"]'); if (el.checked) el.click(); }`);
        await pointerClick('.tabs button:last-child', mobile);
        await fill('.panel select', 'Q05');
        await pointerClick('button.primary', mobile);
        await wait(`document.querySelector('.app').dataset.view === 'result'`);
        await new Promise(r => setTimeout(r, 1200));
        assert.equal(responses[0].asks.find(a => a.code === 'ASK_DISEASE').text, '진단받은 질환명을 알려 주세요. 예: 석회성 건염, 족저근막염');
        assert.equal(responses[0].used_llm, false);
        const selector = `[data-ask-code="ASK_DISEASE"] ${target}`;
        await wait(`!!document.querySelector(${JSON.stringify(selector)})`);
        assert.equal(await evaluate(`document.querySelector('[data-ask-code="ASK_DISEASE"] .ask-question').tagName`), 'BUTTON');
        await evaluate(`document.querySelector('.asks').scrollIntoView({block:'center',behavior:'instant'})`);
        const name = target === '.go' ? 'button' : 'question';
        await screenshot(`${name}-before`);
        await pointerClick(selector, mobile);
        await wait(`document.querySelector('.app').dataset.view === 'form' && document.activeElement === document.querySelector('[data-ask="ASK_DISEASE"] input')`);
        await new Promise(r => setTimeout(r, 500));
        const journey = await evaluate(`({ view: document.querySelector('.app').dataset.view, step: document.querySelector('.step.now .s-name').textContent, label: document.activeElement.closest('label').textContent, focus: document.activeElement.tagName, highlight: document.activeElement.closest('label').classList.contains('flash-need'), visible: document.activeElement.checkVisibility(), inViewport: (()=>{ const r=document.activeElement.getBoundingClientRect(); return r.top>=0 && r.bottom<innerHeight; })() })`);
        assert.equal(journey.step, '진료 정보'); assert.equal(journey.highlight, true); assert.equal(journey.visible, true); assert.equal(journey.inViewport, true);
        await screenshot(`${name}-after`);
        await fill('[data-ask="ASK_DISEASE"] input', '석회성 건염');
        await pointerClick('button.primary', mobile);
        await wait(`document.querySelector('.app').dataset.view === 'result'`);
        await new Promise(r => setTimeout(r, 1200));
        assert.equal(requests.length, 2);
        assert.equal(requests[1].input.visit.disease_text, '석회성 건염');
        assert.equal(requests[1].input.question, requests[0].input.question);
        assert.deepEqual(requests[1].input.certificate, requests[0].input.certificate);
        assert.deepEqual(requests[1].input.history, requests[0].input.history);
        for (const [key, value] of Object.entries(requests[0].input.visit)) if (key !== 'disease_text') assert.deepEqual(requests[1].input.visit[key], value, key);
        await writeFile(new URL(`${mobile ? 'mobile' : 'desktop'}-${name}.json`, shots), JSON.stringify({ request: requests[0], response: responses[0], journey, editedRequest: requests[1] }, null, 2));
        // Once in direct mode, the real response still navigates to the same input.
        await pointerClick(selector, mobile);
        await wait(`document.activeElement === document.querySelector('[data-ask="ASK_DISEASE"] input')`);
        console.log(`PASS real API ${width}x${height} ${name}: Q05 ASK_DISEASE -> step 2 -> focused input -> preserved payload -> resubmit -> direct-mode navigation`);
      }
      assert.equal(errors.length, 0, JSON.stringify(errors));
      continue;
    }
    await cdp('Page.navigate', { url: `http://127.0.0.1:${server.address().port}/` });
    await wait(`!!document.querySelector('[data-ask="ASK_VERSION_LABEL"] select')`);
    await evaluate(`document.querySelectorAll('.steps button')[1].click()`);
    await click('[data-ask="ASK_TREATMENT"] button');
    await fill('[data-ask="ASK_VISIT_DATE"] input', '2026-09-10');
    await fill('[data-ask="ASK_COST"] input', '120000');
    await evaluate(`document.querySelectorAll('.steps button')[2].click()`);
    await fill('[data-ask="QUESTION"] textarea', 'Synthetic question');
    await evaluate(`document.querySelector('button.primary').click()`);
    await wait(`document.querySelector('.app').dataset.view === 'result'`);
    for (const code of [...CERT_ASKS, ...VISIT_ASKS]) await goto(code, code === 'ASK_REJOIN_DATE' ? 'ASK_CERTIFICATE' : code, true);
    await goto('ASK_BODY_PART'); await click('[data-ask="ASK_BODY_PART"] button');
    await goto('ASK_DISEASE'); await fill('[data-ask="ASK_DISEASE"] input', 'Synthetic diagnosis');
    await evaluate(`document.querySelector('button.primary').click()`);
    await wait(`document.querySelector('.app').dataset.view === 'result'`);
    assert.equal(requests.length, 2);
    assert.equal(requests[1].input.question, 'Synthetic question');
    assert.equal(requests[1].input.visit.cost_krw, 120000);
    assert.equal(requests[1].input.visit.visit_date, '2026-09-10');
    assert.deepEqual(requests[1].input.visit.body_parts, ['shoulder']);
    assert.equal(requests[1].input.visit.disease_text, 'Synthetic diagnosis');
    await goto('ASK_DISEASE');
    await click('[aria-labelledby="pu-l"] button:last-child');
    await goto('ASK_DISEASE');
    await goto('ASK_CAUSE');
    await result(); await evaluate(`[...document.querySelectorAll('.ask')].find(el => el.textContent.includes('ASK_CAUSE')).querySelector('.pill').click()`);
    await wait(`document.querySelector('.app').dataset.view === 'result'`);
    assert.equal(requests.at(-1).input.visit.cause, 'disease');
    await goto('ASK_COST');
    await evaluate(`{ const checks = document.querySelectorAll('.sub > .check input'); checks[0].click(); }`);
    await evaluate(`document.querySelectorAll('.sub > .check input')[1].click()`);
    assert.equal(await evaluate(`document.querySelector('[data-ask="ASK_COST"] input').disabled`), true);
    await goto('ASK_COST');
    assert.equal(await evaluate(`document.querySelector('[data-ask="ASK_COST"] input').value`), '120,000');
    autoBilling = true;
    await fill('[data-ask="ASK_VISIT_DATE"] input', '2026-09-11');
    await wait(`!!document.querySelector('.billing .check input')`);
    await goto('ASK_BILLING_CATEGORY');
    assert.equal(await evaluate(`document.querySelector('.billing .check input').checked`), true);
    await goto('ASK_CERTIFICATE');
    await evaluate(`{ const input = document.querySelector('[data-ask="ASK_CERTIFICATE"] input'); const dt = new DataTransfer(); dt.items.add(new File(['synthetic'], 'fixture.pdf', {type:'application/pdf'})); input.files = dt.files; input.dispatchEvent(new Event('change', {bubbles:true})); }`);
    await wait(`!!document.querySelector('[data-ask="ASK_CERTIFICATE"] button')`);
    for (const code of ['ASK_COVERAGES', 'ASK_SUM_INSURED', 'ASK_VERSION_LABEL']) await goto(code, 'ASK_CERTIFICATE');
    if (mobile) {
      await goto('ASK_DISEASE');
      const { data } = await cdp('Page.captureScreenshot', { format: 'png' });
      await writeFile(new URL('../dist/mobile-ask-focus.png', import.meta.url), Buffer.from(data, 'base64'));
    }
    assert.equal(errors.length, 0, JSON.stringify(errors));
    console.log(`PASS ${width}x${height}: 17 ASK routes, question links, focus, highlight, scroll, collapsed fields, preserved values, resubmit, inline pick`);
  }
} finally {
  ws?.close(); chrome.kill(); server.close(); apiProcess?.kill();
  await new Promise(r => setTimeout(r, 600));
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
