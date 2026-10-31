// 결과 화면의 되묻기 처리 정책(10/31 결정). ASK 코드와 API 입력 모양은 그대로이고, 화면에서 어떻게 받을지만 정해요.
// inline: 결과 카드에서 바로 받아 '다시 계산하기'로 함께 보내요. goto: 입력 단계의 그 칸으로 데려가요. info: 안내만 바꿔요.
// 서버가 만들지 않는 코드(ASK_REJOIN_DATE)는 어디에도 넣지 않아요. 들어오면 문장만 보여요.
export const INLINE_ASKS = [
  'ASK_VISIT_TYPE', 'ASK_CAUSE', 'ASK_SEVERITY', 'ASK_FACILITY_TYPE', 'ASK_TREATMENT', 'ASK_BILLING_CATEGORY',
  'ASK_VISIT_DATE', 'ASK_COST', 'ASK_BODY_PART', 'ASK_DISEASE',
];
export const GOTO_ASKS = ['ASK_HISTORY', 'ASK_CERTIFICATE', 'ASK_VERSION_LABEL', 'ASK_CONTRACT_DATE', 'ASK_COVERAGES', 'ASK_SUM_INSURED'];
export const INFO_ASKS = ['ASK_IMPROVEMENT'];

export function askKind(code) {
  return INLINE_ASKS.includes(code) ? 'inline' : GOTO_ASKS.includes(code) ? 'goto' : INFO_ASKS.includes(code) ? 'info' : null;
}

// 되묻기 → 고칠 visit 칸(schemas.py VisitInfo)
export const ASK_FIELDS = {
  ASK_VISIT_TYPE: ['visit_type'],
  ASK_CAUSE: ['cause'],
  ASK_SEVERITY: ['severity'],
  ASK_FACILITY_TYPE: ['facility_type'],
  ASK_TREATMENT: ['treatment'],
  ASK_BILLING_CATEGORY: ['billing_category'],
  ASK_VISIT_DATE: ['visit_date'],
  ASK_COST: ['cost_krw'],
  ASK_BODY_PART: ['body_parts'],
  ASK_DISEASE: ['disease', 'disease_text'],
};

export const DATE_MIN = '2020-01-01';
export const DATE_MAX = '2030-12-31';
const COST_MAX = 1_000_000_000;
const DISEASE_TEXT_MAX = 100;
const FATIGUE = 'simple_fatigue';

// 결과 카드가 처음 보여 줄 값: 이번 답변을 만든 입력 그대로
export function initialValues(visit = {}) {
  const v = visit ?? {};
  return {
    visit_type: v.visit_type ?? null,
    cause: v.cause ?? null,
    severity: v.severity ?? null,
    facility_type: v.facility_type ?? null,
    treatment: v.treatment ?? null,
    billing_category: v.billing_category ?? null,
    visit_date: v.visit_date ?? '',
    cost: v.cost_krw ? Number(v.cost_krw).toLocaleString('ko-KR') : '',
    body_parts: [...(v.body_parts ?? [])],
    disease: v.disease === FATIGUE ? null : (v.disease ?? null),
    disease_text: v.disease_text ?? '',
  };
}

function validDate(s) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s) || s < DATE_MIN || s > DATE_MAX) return false;
  const d = new Date(`${s}T00:00:00Z`);
  return !Number.isNaN(d.getTime()) && d.toISOString().slice(0, 10) === s;
}

// 카드 값 하나 → [보낼 값, 오류]. 비운 칸은 undefined라 보내지 않아요(모르는 값을 지어내지 않음).
function normalize(field, values) {
  switch (field) {
    case 'visit_date': {
      const s = (values.visit_date ?? '').trim();
      if (!s) return [undefined];
      return validDate(s) ? [s] : [undefined, `진료일은 ${DATE_MIN.slice(0, 4)}~${DATE_MAX.slice(0, 4)}년 사이 날짜로 골라 주세요.`];
    }
    case 'cost_krw': {
      const s = String(values.cost ?? '').replace(/[,\s원]/g, '');
      if (!s) return [undefined];
      if (!/^\d+$/.test(s)) return [undefined, '진료비는 숫자로만 적어 주세요.'];
      const n = Number(s);
      if (n <= 0) return [undefined, '진료비는 0원보다 큰 금액으로 적어 주세요. 모르면 비워 두세요.'];
      if (n > COST_MAX) return [undefined, '진료비가 너무 커요. 영수증의 금액을 다시 확인해 주세요.'];
      return [n];
    }
    case 'body_parts':
      return values.body_parts?.length ? [[...values.body_parts]] : [undefined];
    case 'disease_text': {
      const s = (values.disease_text ?? '').trim();
      if (!s) return [undefined];
      return s.length > DISEASE_TEXT_MAX ? [undefined, `질환명은 ${DISEASE_TEXT_MAX}자 안으로 적어 주세요.`] : [s];
    }
    default:
      return [values[field] ?? undefined];
  }
}

const same = (a, b) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

// 되물은 코드들의 카드 값 → visit에 덮어쓸 칸과 코드별 오류. 지금 값과 같은 칸은 넣지 않아요.
export function buildPatch(codes, values, current = {}) {
  const patch = {};
  const errors = {};
  for (const code of codes) {
    for (const field of ASK_FIELDS[code] ?? []) {
      const [value, error] = normalize(field, values);
      if (error) errors[code] = error;
      else if (value !== undefined && !same(value, current?.[field])) patch[field] = value;
    }
  }
  return { patch, errors };
}

// UserInput 사본에 patch를 덮어써요. 원본(예시 입력)은 바꾸지 않아요.
export function applyPatch(input, patch) {
  const copy = JSON.parse(JSON.stringify(input));
  copy.visit = { ...(copy.visit ?? {}), ...patch };
  return copy;
}
