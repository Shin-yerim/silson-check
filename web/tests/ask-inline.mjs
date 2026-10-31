// Run after npm run build: node tests/ask-inline.mjs [--live-api]
// 결과 화면 되묻기(askPatch.js 정책) E2E. 격리된 headless Chrome과 합성 API 응답으로 돌아요(LLM·API 서버 없음).
// --live-api: 이 저장소의 FastAPI를 임시 포트에 띄워 예시 Q05로 확인해요. use_llm=false만 허용하고 OpenAI 키를 비워요.
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, writeFile, mkdtemp, rm, mkdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, extname } from 'node:path';
import { spawn } from 'node:child_process';
import { INLINE_ASKS } from '../src/lib/askPatch.js';

const meta = {
  llm_available: false, cause: { disease: '질병', injury: '상해' }, treatment: { eswt: '체외충격파', manual_therapy: '도수치료' },
  disease: { calcific_tendinitis: '석회성 건염', simple_fatigue: '단순 피로' }, body_part: { shoulder: '어깨', knee: '무릎' },
  facility: { clinic: '의원', hospital: '병원' }, coverage: { three_nonbenefit: '3대비급여' }, answer_layer: {},
};
const version = { doc_id: 'TEST', product_name: 'Synthetic (26.07)', version_label: '26.07', generation: 5 };
const cov = { code: 'three_nonbenefit', printed_name: null, annual_limit_krw: 3500000, outpatient_cap_krw: null, outpatient_cap_basis: null };
const exampleCert = { insurer: 'KB손해보험', product_name: version.product_name, contract_date: '2026-07-29', rejoin_date: null, coverages: [cov], source: 'form', masked: true };
const examples = [
  { item_id: 'Q05', question: '예시 질문 Q05', input: { question: '예시 질문 Q05', certificate: exampleCert, visit: { visit_date: '2026-09-10', visit_type: 'outpatient', treatment: 'eswt', cause: 'disease', body_parts: ['shoulder'], disease: null, disease_text: null, severity: 'non_severe', facility_type: null, cost_krw: 120000, billing_category: 'nonbenefit', receipt: null, items: null }, history: [], pii_masked: true, filled_from_text: [] } },
  { item_id: 'Q30', question: '예시 질문 Q30', input: { question: '예시 질문 Q30', certificate: { insurer: 'KB손해보험', product_name: null, contract_date: '2019-05-10', rejoin_date: null, coverages: null, source: 'form', masked: true }, visit: { treatment: 'manual_therapy', items: null }, history: null, pii_masked: true, filled_from_text: [] } },
];
let uploadCoverages = null;
let requests = [], plan = [];
const mk = (amount, asks) => ({
  amount_krw: amount, amount_status: amount == null ? 'needs_input' : 'computed', status_text: amount == null ? '정보가 더 필요해요' : '계산했어요',
  doc_id: 'TEST', disclaimer: '합성 테스트', layers: [], used_llm: false, asks: asks.map((code) => ({ code, text: `Q:${code}` })),
});

const liveApi = process.argv.includes('--live-api');
let apiProcess, apiPort, responses = [];
if (liveApi) {
  const reservation = createServer();
  await new Promise((resolve) => reservation.listen(0, '127.0.0.1', resolve));
  apiPort = reservation.address().port;
  await new Promise((resolve) => reservation.close(resolve));
  apiProcess = spawn(process.env.PYTHON ?? 'python', ['-m', 'uvicorn', 'api.main:app', '--host', '127.0.0.1', '--port', String(apiPort)], {
    cwd: new URL('../../', import.meta.url), windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, PYTHONUTF8: '1', OPENAI_API_KEY: '' },
  });
  let log = ''; apiProcess.stdout.on('data', (c) => (log += c)); apiProcess.stderr.on('data', (c) => (log += c));
  let ready = false;
  for (let i = 0; i < 300; i++) {
    if (apiProcess.exitCode !== null) throw new Error(`Isolated API failed: ${log}`);
    try { ready = (await fetch(`http://127.0.0.1:${apiPort}/api/health`)).ok; } catch {}
    if (ready) break;
    await new Promise((r) => setTimeout(r, 100));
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
      let value, status = 200;
      switch (req.url) {
        case '/api/meta': value = meta; break;
        case '/api/versions': value = [version]; break;
        case '/api/examples': value = examples; break;
        case '/api/hints': value = {}; break;
        case '/api/certificate': value = { certificate: { ...exampleCert, source: 'upload', coverages: uploadCoverages } }; break;
        case '/api/certificate/form': {
          const f = JSON.parse(body);
          const cert = f.read ? { ...f.read, product_name: f.read.product_name ?? f.product_name, contract_date: f.read.contract_date ?? f.contract_date }
            : f.product_name || f.contract_date ? { insurer: 'KB손해보험', product_name: f.product_name, contract_date: f.contract_date, rejoin_date: null, coverages: [cov], source: 'form', masked: true } : null;
          value = cert ? { certificate: cert, default_coverages: ['three_nonbenefit'], version: { generation: 5, pick: cert.product_name ? { status: 'ok', doc_id: 'TEST' } : { status: 'ask' } } }
            : { certificate: null, version: null, default_coverages: [] };
          break;
        }
        case '/api/answer': {
          requests.push(JSON.parse(body));
          const step = plan.shift() ?? { body: mk(1000, []) };
          if (step.delay) await new Promise((r) => setTimeout(r, step.delay));
          status = step.status ?? 200; value = step.body; break;
        }
        default: throw new Error(`Unexpected API: ${req.url}`);
      }
      res.statusCode = status; res.setHeader('Content-Type', 'application/json'); res.end(JSON.stringify(value)); return;
    }
    const pathname = new URL(req.url, 'http://localhost').pathname;
    const path = pathname === '/' ? 'index.html' : pathname.slice(1);
    const data = await readFile(new URL(`../dist/${path}`, import.meta.url));
    res.setHeader('Content-Type', ({ '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml' })[extname(path)] ?? 'application/octet-stream');
    res.end(data);
  } catch (error) { res.statusCode = 500; res.end(String(error)); }
});
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const profile = await mkdtemp(join(tmpdir(), 'ask-inline-'));
const chrome = spawn(process.env.CHROME_PATH ?? 'C:/Program Files/Google/Chrome/Application/chrome.exe', [
  '--headless=new', '--no-first-run', '--no-default-browser-check', '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank',
], { windowsHide: true, stdio: ['ignore', 'ignore', 'pipe'] });
let ws;
try {
  const endpoint = await new Promise((resolve, reject) => {
    let log = ''; const timeout = setTimeout(() => reject(new Error('Chrome startup timeout')), 15000);
    chrome.on('error', reject);
    chrome.stderr.on('data', (chunk) => { log += chunk; const match = log.match(/DevTools listening on (ws:\/\/\S+)/); if (match) { clearTimeout(timeout); resolve(match[1]); } });
  });
  ws = new WebSocket(endpoint);
  await new Promise((resolve) => ws.addEventListener('open', resolve, { once: true }));
  let seq = 0; const pending = new Map(); const errors = [];
  ws.addEventListener('message', (event) => {
    const msg = JSON.parse(event.data);
    if (msg.method === 'Runtime.exceptionThrown') errors.push(msg.params.exceptionDetails);
    if (msg.id) { const task = pending.get(msg.id); pending.delete(msg.id); msg.error ? task.reject(msg.error) : task.resolve(msg.result); }
  });
  // CDP 호출이 멈추면 테스트가 끝나지 않으니 10초 안에 실패로 돌려요.
  const send = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    const id = ++seq;
    const timer = setTimeout(() => { pending.delete(id); reject(new Error(`CDP timeout: ${method} ${JSON.stringify(params).slice(0, 200)}`)); }, 10000);
    pending.set(id, { resolve: (v) => { clearTimeout(timer); resolve(v); }, reject: (e) => { clearTimeout(timer); reject(e); } });
    ws.send(JSON.stringify({ id, method, params, sessionId }));
  });
  const stepLog = (s) => process.env.E2E_VERBOSE && console.error(`  · ${s}`);
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  const cdp = (method, params) => send(method, params, sessionId);
  await cdp('Runtime.enable'); await cdp('Page.enable');
  const evaluate = async (expression) => {
    const result = await cdp('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    assert.ok(!result.exceptionDetails, `${expression}\n${JSON.stringify(result.exceptionDetails)}`); return result.result.value;
  };
  const J = JSON.stringify;
  const wait = async (expression, label = expression) => {
    for (let i = 0; i < 150; i++) { if (await evaluate(expression)) return; await new Promise((r) => setTimeout(r, 30)); }
    throw new Error(`Timed out: ${label}; requests=${requests.length}; errors=${J(errors)}`);
  };
  const pause = (ms) => new Promise((r) => setTimeout(r, ms));
  const click = (selector) => evaluate(`document.querySelector(${J(selector)}).click()`);
  const exists = (selector) => evaluate(`!!document.querySelector(${J(selector)})`);
  const text = (selector) => evaluate(`document.querySelector(${J(selector)})?.textContent ?? ''`);
  const value = (selector) => evaluate(`document.querySelector(${J(selector)}).value`);
  const fill = (selector, v) => evaluate(`{ const el = document.querySelector(${J(selector)}); el.value = ${J(v)}; el.dispatchEvent(new Event('input', {bubbles:true})); el.dispatchEvent(new Event('change', {bubbles:true})); }`);
  const key = async (k, code, vk, txt) => {
    await cdp('Input.dispatchKeyEvent', { type: 'keyDown', key: k, code, windowsVirtualKeyCode: vk, ...(txt ? { text: txt } : {}) });
    await cdp('Input.dispatchKeyEvent', { type: 'keyUp', key: k, code, windowsVirtualKeyCode: vk });
  };
  const pointerClick = async (selector, mobile) => {
    await evaluate(`document.querySelector(${J(selector)}).scrollIntoView({block:'center',behavior:'instant'})`);
    await evaluate(`new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))`);
    const { x, y } = await evaluate(`{ const r = document.querySelector(${J(selector)}).getBoundingClientRect(); ({x:r.x+r.width/2, y:r.y+r.height/2}); }`);
    assert.equal(await evaluate(`document.elementFromPoint(${x}, ${y})?.closest(${J(selector)}) === document.querySelector(${J(selector)})`), true, `Pointer target ${selector} at ${x}, ${y}`);
    if (mobile) {
      await cdp('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
      await cdp('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    } else {
      await cdp('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1 });
      await cdp('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 });
    }
  };
  const view = () => evaluate(`document.querySelector('.app').dataset.view`);
  const card = (code) => `.asks [data-ask-code="${code}"]`;
  const verdict = () => text('.verdict');
  // 영수증이 옮겨 가고 결론이 떠오르는 움직임이 끝난 뒤 누르게 해요(사람도 그 뒤에 눌러요).
  const settle = () => wait(`document.getAnimations().every(a => a.playState !== 'running' || a.effect?.getTiming().iterations === Infinity)`, 'animations settle');
  const toResult = async () => { await wait(`document.querySelector('.app').dataset.view === 'result'`, 'result view'); await settle(); };
  const toForm = async () => { await wait(`document.querySelector('.app').dataset.view === 'form'`, 'form view'); await settle(); };
  const stepName = () => text('.step.now .s-name');
  const pressRecalc = async (mobile) => pointerClick('.asks button.recalc', mobile);

  for (const [width, height, mobile] of [[1440, 1000, false], [390, 844, true]]) {
    requests = []; plan = []; responses = []; uploadCoverages = null;
    await cdp('Emulation.setDeviceMetricsOverride', { width, height, mobile, deviceScaleFactor: 1 });
    const tag = `${width}x${height}`;

    if (liveApi) {
      const shots = new URL('../dist/ask-inline-e2e/', import.meta.url);
      await mkdir(shots, { recursive: true });
      const shot = async (name) => writeFile(new URL(`${mobile ? 'mobile' : 'desktop'}-${name}.png`, shots), Buffer.from((await cdp('Page.captureScreenshot', { format: 'png' })).data, 'base64'));
      await cdp('Page.navigate', { url: `http://127.0.0.1:${server.address().port}/?dev` });
      await wait(`!!document.querySelector('.tabs button')`);
      await evaluate(`{ const el = document.querySelector('.dev input[type="checkbox"]'); if (el.checked) el.click(); }`);
      await pointerClick('.tabs button:last-child', mobile);
      await fill('.panel select', 'Q05');
      await pointerClick('button.primary', mobile);
      await toResult();
      await wait(`!!document.querySelector(${J(card('ASK_DISEASE'))})`, 'Q05 ASK_DISEASE card');
      assert.equal(responses[0].used_llm, false);
      assert.ok(responses[0].asks.some((a) => a.code === 'ASK_DISEASE'));
      await evaluate(`document.querySelector('.asks').scrollIntoView({block:'center',behavior:'instant'})`);
      await shot('cards');
      await fill(`${card('ASK_DISEASE')} input[type="text"]`, '석회성 건염');
      await pressRecalc(mobile);
      for (let i = 0; i < 300 && responses.length < 2; i++) await pause(50);
      await wait(`!document.querySelector('.result[aria-busy="true"]')`);
      await pause(300);
      assert.equal(requests.length, 2);
      assert.equal(await view(), 'result');
      assert.equal(requests[1].input.visit.disease_text, '석회성 건염');
      for (const [k, v] of Object.entries(requests[0].input.visit)) if (k !== 'disease_text') assert.deepEqual(requests[1].input.visit[k], v, k);
      assert.deepEqual(requests[1].input.certificate, requests[0].input.certificate);
      assert.deepEqual(requests[1].input.history, requests[0].input.history);
      assert.match(await text('.note.source'), /예시 Q05/);
      await shot('after');
      await writeFile(new URL(`${mobile ? 'mobile' : 'desktop'}.json`, shots), J({ requests, responses }, null, 2));
      assert.equal(errors.length, 0, J(errors));
      console.log(`PASS real API ${tag}: Q05 inline ASK_DISEASE -> recalculated in place, example fields preserved, use_llm=false`);
      continue;
    }

    await cdp('Page.navigate', { url: `http://127.0.0.1:${server.address().port}/` });
    await wait(`!!document.querySelector('[data-ask="ASK_VERSION_LABEL"] select')`);
    // 결함 3: 상품을 대신 고르지 않아요.
    stepLog("결함 3: 상품을 대신 고르지 않아요.");
    await pause(400);
    assert.equal(await value('[data-ask="ASK_VERSION_LABEL"] select'), '');

    // 직접 입력: 치료·진료일·질문만 적고 계산(증권 미선택)
    stepLog("직접 입력: 치료·진료일·질문만 적고 계산(증권 미선택)");
    await evaluate(`document.querySelectorAll('.steps button')[1].click()`);
    await click('[data-ask="ASK_TREATMENT"] button');
    await fill('[data-ask="ASK_VISIT_DATE"] input', '2026-09-10');
    await evaluate(`document.querySelectorAll('.steps button')[2].click()`);
    await fill('[data-ask="QUESTION"] textarea', 'Synthetic question');
    plan.push({ body: mk(null, [...INLINE_ASKS, 'ASK_HISTORY', 'ASK_CERTIFICATE', 'ASK_IMPROVEMENT']) });
    await pointerClick('button.primary', mobile);
    await toResult();
    assert.equal(requests[0].input.certificate, null, '증권을 고르지 않았으면 null');

    // 카드 구성: 바로 입력 10개, 이동 버튼은 이동형 2개에만, 질문 문장 링크 없음
    stepLog("카드 구성: 바로 입력 10개, 이동 버튼은 이동형 2개에만, 질문 문장 링크 없음");
    assert.equal(await evaluate(`document.querySelectorAll('.asks fieldset.card').length`), 10);
    assert.equal(await evaluate(`document.querySelectorAll('.asks .go').length`), 2);
    assert.equal(await evaluate(`document.querySelectorAll('.asks fieldset.card .go, .ask-question').length`), 0);
    assert.equal(await value(`${card('ASK_VISIT_DATE')} input`), '2026-09-10', '이번 입력이 카드에 미리 채워져요');

    // 고르기만으로는 API를 부르지 않아요. ASK_IMPROVEMENT는 안내만 바꿔요.
    stepLog("고르기만으로는 API를 부르지 않아요. ASK_IMPROVEMENT는 안내만 바꿔요.");
    await click(`${card('ASK_CAUSE')} input[value="injury"]`);
    await click(`${card('ASK_IMPROVEMENT')} .pill`);
    await wait(`!!document.querySelector('.ask-result')`);
    await pause(300);
    assert.equal(requests.length, 1);

    // 키보드: 라디오 방향키
    stepLog("키보드: 라디오 방향키");
    await evaluate(`document.querySelector(${J(card('ASK_VISIT_TYPE') + ' input[value="outpatient"]')}).focus()`);
    await key('ArrowRight', 'ArrowRight', 39);
    assert.equal(await evaluate(`document.querySelector(${J(card('ASK_VISIT_TYPE') + ' input:checked')})?.value`), 'inpatient');
    await key('ArrowLeft', 'ArrowLeft', 37);
    assert.equal(await evaluate(`document.querySelector(${J(card('ASK_VISIT_TYPE') + ' input:checked')})?.value`), 'outpatient');

    // 입력 검증 실패: 결과 화면에 머물고 그 칸에 오류와 포커스
    stepLog("입력 검증 실패: 결과 화면에 머물고 그 칸에 오류와 포커스");
    await fill(`${card('ASK_COST')} input`, '0');
    await pressRecalc(mobile);
    await wait(`!!document.querySelector(${J(card('ASK_COST') + ' .ask-err')})`, 'cost error');
    assert.equal(await evaluate(`document.activeElement === document.querySelector(${J(card('ASK_COST') + ' input')})`), true);
    assert.equal(await evaluate(`document.querySelector(${J(card('ASK_COST') + ' input')}).getAttribute('aria-invalid')`), 'true');
    assert.equal(await view(), 'result');
    assert.equal(requests.length, 1);

    // 여러 되묻기를 한 번에: 날짜·금액·부위·질환명·고르기 → Enter로 제출, 계산 중 표시, 같은 자리에서 갱신
    stepLog("여러 되묻기를 한 번에: 날짜·금액·부위·질환명·고르기 → Enter로 제출, 계산 중 표시, 같은 자리에서 갱신");
    await fill(`${card('ASK_VISIT_DATE')} input`, '2026-09-12');
    await click(`${card('ASK_BODY_PART')} .pill`);
    await fill(`${card('ASK_DISEASE')} input[type="text"]`, 'Synthetic diagnosis');
    await click(`${card('ASK_SEVERITY')} input[value="severe"]`);
    await click(`${card('ASK_FACILITY_TYPE')} input[value="clinic"]`);
    await click(`${card('ASK_BILLING_CATEGORY')} input[value="nonbenefit"]`);
    await fill(`${card('ASK_COST')} input`, '50000');
    assert.equal(await value(`${card('ASK_COST')} input`), (50000).toLocaleString('ko-KR'));
    plan.push({ delay: 500, body: mk(70000, ['ASK_DISEASE']) });
    await evaluate(`document.querySelector(${J(card('ASK_COST') + ' input')}).focus()`);
    await key('Enter', 'Enter', 13, '\r');
    await wait(`document.querySelector('.asks button.recalc')?.textContent.includes('다시 계산하고 있어요')`, 'busy label');
    assert.equal(await evaluate(`document.querySelector('.asks fieldset.group').disabled`), true);
    assert.equal(await exists('.result[aria-busy="true"]'), true);
    await wait(`document.querySelector('.verdict')?.textContent.includes('70,000')`, 'recalculated amount');
    assert.equal(await view(), 'result');
    assert.equal(requests.length, 2);
    const v1 = requests[1].input.visit;
    assert.equal(v1.cost_krw, 50000); assert.equal(v1.visit_date, '2026-09-12'); assert.deepEqual(v1.body_parts, ['shoulder']);
    assert.equal(v1.disease_text, 'Synthetic diagnosis'); assert.equal(v1.cause, 'injury'); assert.equal(v1.severity, 'severe');
    assert.equal(v1.facility_type, 'clinic'); assert.equal(v1.billing_category, 'nonbenefit'); assert.equal(v1.visit_type, 'outpatient');
    assert.equal(requests[1].input.question, 'Synthetic question');
    assert.equal(requests[1].input.certificate, null);
    assert.equal(await evaluate(`document.activeElement?.classList.contains('verdict')`), true, '새 결론으로 포커스');

    // 재계산 실패: 결과와 적은 값은 그대로, 오류와 '다시 시도'
    stepLog("재계산 실패: 결과와 적은 값은 그대로, 오류와 '다시 시도'");
    plan.push({ status: 500, body: { detail: '합성 실패' } });
    await fill(`${card('ASK_DISEASE')} input[type="text"]`, 'Second diagnosis');
    await pressRecalc(mobile);
    await wait(`document.querySelector('.asks .note.error')?.textContent.includes('합성 실패')`, 'recalc error');
    assert.match(await verdict(), /70,000/);
    assert.equal(await value(`${card('ASK_DISEASE')} input[type="text"]`), 'Second diagnosis');
    assert.equal(await view(), 'result');
    plan.push({ body: mk(80000, ['ASK_COST', 'ASK_HISTORY', 'ASK_CERTIFICATE']) });
    await click('.asks .note.error button.link');
    await wait(`document.querySelector('.verdict')?.textContent.includes('80,000')`, 'retry success');
    assert.equal(requests.at(-1).input.visit.disease_text, 'Second diagnosis');

    // 입력 단계로 이동(ASK_HISTORY): 결과 카드에 적은 값이 입력 칸에 남고, 계산하면 결과로 돌아와요
    stepLog("입력 단계로 이동(ASK_HISTORY): 결과 카드에 적은 값이 입력 칸에 남고, 계산하면 결과로 돌아와요");
    const before = requests.length;
    await fill(`${card('ASK_COST')} input`, '77000');
    await pointerClick(`${card('ASK_HISTORY')} .go`, mobile);
    await toForm();
    await wait(`document.activeElement?.closest('[data-ask]')?.dataset.ask === 'ASK_HISTORY'`, 'history focus');
    assert.equal(await stepName(), '진료 정보');
    assert.equal(await value('[data-ask="ASK_COST"] input'), (77000).toLocaleString('ko-KR'));
    assert.equal(await value('[data-ask="ASK_DISEASE"] input'), 'Second diagnosis');
    assert.equal(requests.length, before, '이동만으로는 계산하지 않아요');
    await fill('[data-ask="ASK_HISTORY"] input[type="date"]', '2026-08-01');
    plan.push({ body: mk(null, ['ASK_CERTIFICATE', 'ASK_COVERAGES', 'ASK_CONTRACT_DATE']) });
    await pointerClick('button.primary', mobile);
    await toResult();
    assert.equal(requests.at(-1).input.visit.cost_krw, 77000);
    assert.equal(requests.at(-1).input.history.length, 1);

    // 증권: coverages null인 증권 → 화면이 깨지지 않고 '알 수 없어요'
    stepLog("증권: coverages null인 증권 → 화면이 깨지지 않고 '알 수 없어요'");
    await pointerClick(`${card('ASK_CERTIFICATE')} .go`, mobile);
    await toForm();
    assert.equal(await stepName(), '보험증권');
    const upload = () => evaluate(`{ const input = document.querySelector('[data-ask="ASK_CERTIFICATE"] input[type="file"]'); const dt = new DataTransfer(); dt.items.add(new File(['synthetic'], 'fixture.pdf', {type:'application/pdf'})); input.files = dt.files; input.dispatchEvent(new Event('change', {bubbles:true})); }`);
    await upload();
    await wait(`!!document.querySelector('.read')`, 'read certificate');
    assert.match(await text('.read'), /담보는 알 수 없어요/);
    assert.match(await text('.read'), /올린 파일은 저장하지 않아요/);
    await pause(400);
    plan.push({ body: mk(null, ['ASK_COVERAGES', 'ASK_CONTRACT_DATE']) });
    await pointerClick('button.primary', mobile);
    await toResult();
    assert.equal(requests.at(-1).input.certificate.coverages, null);
    // 결함 5: 증권 칸으로 가면 요약에 커서가 가고, Enter로 증권이 지워지지 않아요
    stepLog("결함 5: 증권 칸으로 가면 요약에 커서가 가고, Enter로 증권이 지워지지 않아요");
    await pointerClick(`${card('ASK_COVERAGES')} .go`, mobile);
    await toForm();
    await wait(`document.activeElement?.classList.contains('read')`, 'focus on certificate summary');
    await key('Enter', 'Enter', 13, '\r');
    await pause(200);
    assert.equal(await exists('.read'), true);
    // 지운 뒤 되돌리기, 빈 담보([])는 '담보가 없어요'
    stepLog("지운 뒤 되돌리기, 빈 담보([])는 '담보가 없어요'");
    await click('.read-head button.link');
    await wait(`!!document.querySelector('.upload .note button.link')`, 'undo');
    await click('.upload .note button.link');
    await wait(`!!document.querySelector('.read')`, 'restored');
    await click('.read-head button.link');
    uploadCoverages = [];
    await upload();
    await wait(`document.querySelector('.read')?.textContent.includes('담보가 없어요')`, 'empty coverages');
    // ASK_CONTRACT_DATE: 접힌 칸을 펼쳐 가입일로
    stepLog("ASK_CONTRACT_DATE: 접힌 칸을 펼쳐 가입일로");
    await evaluate(`document.querySelectorAll('.steps button')[3].click()`);
    await toResult();
    await pointerClick(`${card('ASK_CONTRACT_DATE')} .go`, mobile);
    await wait(`document.activeElement?.closest('[data-ask]')?.dataset.ask === 'ASK_CONTRACT_DATE'`, 'contract date focus');
    assert.equal(await evaluate(`document.querySelector('details.more').open`), true);

    // 예시 질문: 사본으로 다시 계산, 직접 입력 칸은 그대로
    stepLog("예시 질문: 사본으로 다시 계산, 직접 입력 칸은 그대로");
    const directCost = await value('[data-ask="ASK_COST"] input');
    await click('.tabs button:last-child');
    await fill('.panel select', 'Q05');
    plan.push({ body: mk(null, ['ASK_DISEASE', 'ASK_HISTORY']) });
    await pointerClick('button.primary', mobile);
    await toResult();
    assert.deepEqual(requests.at(-1).input, examples[0].input);
    assert.equal(requests.at(-1).auto_item_billing, false);
    assert.match(await text('.note.source'), /예시 Q05의 합성 입력/);
    await fill(`${card('ASK_DISEASE')} input[type="text"]`, 'Example diagnosis');
    plan.push({ body: mk(90000, ['ASK_HISTORY']) });
    await pressRecalc(mobile);
    await wait(`document.querySelector('.verdict')?.textContent.includes('90,000')`, 'example recalculated');
    const ex = requests.at(-1).input;
    assert.equal(ex.visit.disease_text, 'Example diagnosis');
    assert.equal(ex.visit.items, null);
    assert.deepEqual({ ...ex, visit: { ...ex.visit, disease_text: null } }, examples[0].input);
    assert.match(await text('.note.source'), /결과 화면에서 고친 값 반영/);
    assert.equal(await value('[data-ask="ASK_COST"] input'), directCost, '직접 입력 칸은 그대로');

    // 결함 4: 예시를 입력 칸으로 옮기기 전에 확인(취소하면 그대로)
    stepLog("결함 4: 예시를 입력 칸으로 옮기기 전에 확인(취소하면 그대로)");
    await pointerClick(`${card('ASK_HISTORY')} .go`, mobile);
    await wait(`!!document.querySelector('.asks .confirm')`, 'import confirm');
    assert.equal(await evaluate(`document.activeElement?.textContent`), '바꾸고 이동하기');
    await click('.asks .confirm .pill:last-child');
    await wait(`!document.querySelector('.asks .confirm')`);
    assert.equal(await view(), 'result');
    assert.equal(await value('[data-ask="ASK_COST"] input'), directCost);
    await pointerClick(`${card('ASK_HISTORY')} .go`, mobile);
    await wait(`!!document.querySelector('.asks .confirm')`);
    await click('.asks .confirm .pill');
    await toForm();
    await wait(`document.activeElement?.closest('[data-ask]')?.dataset.ask === 'ASK_HISTORY'`, 'imported history focus');
    assert.equal(await value('[data-ask="ASK_COST"] input'), (120000).toLocaleString('ko-KR'));
    assert.equal(await value('[data-ask="ASK_DISEASE"] input'), 'Example diagnosis');
    assert.equal(await evaluate(`document.querySelector('.tabs button.active').textContent`), '직접 입력');
    await evaluate(`document.querySelectorAll('.steps button')[0].click()`);
    await wait(`!!document.querySelector('.read')`);
    assert.match(await text('.read'), /예시 Q05의 증권 값/);
    assert.doesNotMatch(await text('.read'), /올린 파일/);

    // Q30: 상품명 없음·coverages null인 예시 증권도 깨지지 않고, 상품을 대신 고르지 않아요
    stepLog("Q30: 상품명 없음·coverages null인 예시 증권도 깨지지 않고, 상품을 대신 고르지 않아요");
    await click('.tabs button:last-child');
    await fill('.panel select', 'Q30');
    plan.push({ body: mk(null, ['ASK_CONTRACT_DATE']) });
    await pointerClick('button.primary', mobile);
    await toResult();
    await pointerClick(`${card('ASK_CONTRACT_DATE')} .go`, mobile);
    await wait(`!!document.querySelector('.asks .confirm') || document.querySelector('.app').dataset.view === 'form'`);
    if (await exists('.asks .confirm')) await click('.asks .confirm .pill');
    await toForm();
    await wait(`document.querySelector('.read')?.textContent.includes('담보는 알 수 없어요')`, 'Q30 certificate');
    await pause(400);
    assert.equal(await value('[data-ask="ASK_VERSION_LABEL"] select'), '');

    if (mobile) await writeFile(new URL('../dist/mobile-ask-inline.png', import.meta.url), Buffer.from((await cdp('Page.captureScreenshot', { format: 'png' })).data, 'base64'));
    assert.equal(errors.length, 0, J(errors));
    console.log(`PASS ${tag}: 10 inline cards, no auto-call on pick, info-only improvement, keyboard radios/Enter, validation focus, multi-ask recalc in place, busy state, failure+retry, goto keeps values, coverages null/[], certificate Enter-safe+undo, no auto product, example copy vs direct form, import confirm`);
  }
} finally {
  ws?.close(); chrome.kill(); server.close(); apiProcess?.kill();
  await new Promise((r) => setTimeout(r, 600));
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
