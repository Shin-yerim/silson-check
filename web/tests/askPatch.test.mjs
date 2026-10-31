// node --test tests/  (web/에서). 결과 화면 되묻기 정책과 입력 덮어쓰기 규칙. 브라우저·API 없이 돌아요.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { INLINE_ASKS, GOTO_ASKS, INFO_ASKS, ASK_FIELDS, askKind, buildPatch, applyPatch, initialValues } from '../src/lib/askPatch.js';

const schema = await readFile(new URL('../../schemas.py', import.meta.url), 'utf8');
const codes = [...schema.match(/AskCode = Literal\[([\s\S]*?)\]/)[1].matchAll(/"(ASK_[A-Z_]+)"/g)].map((x) => x[1]);
const visitFields = [...schema.match(/class VisitInfo\(Record\):([\s\S]*?)\nclass /)[1].matchAll(/^ {4}(\w+):/gm)].map((x) => x[1]);

test('정책이 schemas.py AskCode를 빠짐없이 나눠요(ASK_REJOIN_DATE만 제외)', () => {
  const all = [...INLINE_ASKS, ...GOTO_ASKS, ...INFO_ASKS];
  assert.equal(new Set(all).size, all.length, '한 코드는 한 곳에만');
  assert.deepEqual([...all, 'ASK_REJOIN_DATE'].sort(), [...codes].sort());
  assert.equal(INLINE_ASKS.length, 10);
  assert.equal(GOTO_ASKS.length, 6);
  assert.equal(askKind('ASK_REJOIN_DATE'), null);
  assert.equal(askKind('ASK_IMPROVEMENT'), 'info');
  assert.equal(askKind('ASK_HISTORY'), 'goto');
});

test('결과 카드가 고치는 칸은 모두 VisitInfo에 있는 칸이에요(API 계약 밖 칸을 보내지 않음)', () => {
  assert.deepEqual(Object.keys(ASK_FIELDS).sort(), [...INLINE_ASKS].sort());
  for (const fields of Object.values(ASK_FIELDS)) for (const f of fields) assert.ok(visitFields.includes(f), f);
});

test('비운 칸은 보내지 않아요(모르는 값을 지어내지 않음)', () => {
  const { patch, errors } = buildPatch(INLINE_ASKS, initialValues({}), {});
  assert.deepEqual(patch, {});
  assert.deepEqual(errors, {});
});

test('날짜·금액·부위·질환명·고르기 값을 API 모양으로 바꿔요', () => {
  const values = { ...initialValues({}), visit_date: '2026-09-12', cost: '120,000', body_parts: ['shoulder', 'knee'], disease_text: '  석회성 건염 ', cause: 'disease', severity: 'severe' };
  const { patch, errors } = buildPatch(INLINE_ASKS, values, {});
  assert.deepEqual(errors, {});
  assert.deepEqual(patch, { visit_date: '2026-09-12', cost_krw: 120000, body_parts: ['shoulder', 'knee'], disease_text: '석회성 건염', cause: 'disease', severity: 'severe' });
});

test('되묻지 않은 칸은 카드 값이 있어도 보내지 않아요', () => {
  const values = { ...initialValues({}), cost: '50,000', cause: 'injury' };
  assert.deepEqual(buildPatch(['ASK_COST'], values, {}).patch, { cost_krw: 50000 });
});

test('지금 값과 같은 칸은 보내지 않아요', () => {
  const current = { cost_krw: 120000, body_parts: ['shoulder'], disease_text: '건염' };
  assert.deepEqual(buildPatch(INLINE_ASKS, initialValues(current), current).patch, {});
});

test('잘못된 값은 코드별 오류로 돌려주고 그 칸은 보내지 않아요', () => {
  for (const [values, code] of [
    [{ cost: '0' }, 'ASK_COST'],
    [{ cost: '12a' }, 'ASK_COST'],
    [{ cost: '9999999999' }, 'ASK_COST'],
    [{ visit_date: '2019-12-31' }, 'ASK_VISIT_DATE'],
    [{ visit_date: '2026-02-30' }, 'ASK_VISIT_DATE'],
    [{ disease_text: 'x'.repeat(101) }, 'ASK_DISEASE'],
  ]) {
    const { patch, errors } = buildPatch(INLINE_ASKS, { ...initialValues({}), ...values }, {});
    assert.ok(errors[code], JSON.stringify(values));
    assert.deepEqual(patch, {}, JSON.stringify(values));
  }
});

test('applyPatch는 사본만 바꾸고 증권·이력·items=null을 지켜요', () => {
  const input = { question: 'q', certificate: { coverages: null, source: 'form' }, visit: { treatment: 'eswt', items: null, disease: null }, history: null };
  const out = applyPatch(input, { disease_text: '석회성 건염' });
  assert.equal(input.visit.disease_text, undefined, '원본(예시)은 그대로');
  assert.equal(out.visit.disease_text, '석회성 건염');
  assert.equal(out.visit.items, null);
  assert.equal(out.history, null);
  assert.deepEqual(out.certificate, input.certificate);
});

test('initialValues: 단순 피로 코드는 질환 고르기에 넣지 않아요', () => {
  assert.equal(initialValues({ disease: 'simple_fatigue' }).disease, null);
  assert.equal(initialValues({ cost_krw: 1200 }).cost, (1200).toLocaleString('ko-KR'));
  assert.deepEqual(initialValues(null).body_parts, []);
});
