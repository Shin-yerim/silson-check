// 답변 층(①②③) 본문을 읽기 쉬운 묶음으로 나누는 표시 전용 함수. 서버 문장은 한 글자도 바꾸지 않아요.
// - 줄은 서버가 넣은 '\n'으로만 나눠요. 문장 안을 자르거나 줄 순서를 바꾸지 않아요.
// - 서버(retrieval/pipeline.py)가 붙이는 고정 머리말과 앞부분이 정확히 같을 때만 이름표(label)와 본문(body)을 나눠요.
//   label + body는 언제나 원래 줄과 같아요. 맞는 머리말이 없으면 일반 줄이에요.
// - 확인 질문은 서버의 고정 문장과 똑같을 때만 질문으로 봐요. 애매하면 일반 줄이에요.

// 이름표 없이 굵게 보이는 결론 줄(앞부분이 같으면)
const LEAD_PREFIX = ['약관상 예상 금액은 '];
const LEAD_EXACT = ['금액을 계산하려면 정보가 더 필요해요.'];
// 다른 조건이면 금액이 달라지는 줄들의 머리(pipeline.py 2936). 뒤 줄들이 이 묶음에 이어져요.
const CONDITIONAL_HEAD = '확인 전이거나 입력과 다른 조건이면 계산 결과가 이렇게 달라져요.';

// [종류, 머리말]. 이름표는 머리말 그대로(쌍점 포함), 본문은 나머지예요.
const FIXED = [
  ['excluded', '약관상 보상 제외:'],
  ['formula', '계산:'],
  ['basis', '적용 약관:'],
  ['context', '적용 진료일:'],
  ['period', '횟수 산정 기간:'],
  ['source', '근거:'],
  ['source', '예외 근거(적용 여부 확인 전):'],
  ['quote', '공식 근거 원문:'],
  ['codebook', '규칙표 요약:'],
];
// 머리말 뒤에 괄호 속 값이 오는 줄: 시작 문자열과, 이름표가 끝나는 표시
const OPEN = [
  ['finding', '기준 미충족 확인 (', '): '],
  ['finding', '추가 확인 필요 (', '): '],
  ['counter', '약관 보험연도(', ': '],
  // 계산만 흐름(app/demo_answer.py)의 횟수 줄. '한도 현황(약관 치료 묶음)'과 '한도 현황(금감원 체외충격파 기준)'이 이름표로 갈려요
  ['counter', '한도 현황(', '): '],
  ['rule', '일반 기준(', '시행): '],
];
// 서버의 확인 질문 고정 문장(pipeline.py _restriction_questions와 예외 질문)
const QUESTIONS = new Set([
  '위 예외 조건에 해당한다고 병원에서 확인받았나요? 예외 적용 여부는 아직 확인하지 못했어요.',
  '이번 치료는 질환 치료 목적인가요, 원문에 적힌 개인적 필요 목적인가요? 병원에서 청구 구분을 확인받았나요?',
  '아래 원문의 치료 금지대상에 해당하는 사항이 있는지 병원에서 확인받았나요?',
  '입력한 진단과 치료 부위가 아래 원문의 적응증에 해당한다고 병원에서 확인받았나요?',
  '병원에서 치료 필요성과 효과를 평가한 객관적 검사 결과를 확인받았나요?',
  '보상 여부가 확인되지 않은 이전 치료의 실제 보상 여부를 확인해 주실 수 있나요?',
  '아래 원문의 적용 조건을 충족하는지 병원이나 보험사에서 확인받았나요?',
]);

/** 줄 하나 → { kind, label, body, text }. label + body === text */
export function classifyLine(text) {
  if (text === '') return { kind: 'blank', label: '', body: '', text };
  if (LEAD_EXACT.includes(text) || LEAD_PREFIX.some((p) => text.startsWith(p))) return { kind: 'lead', label: '', body: text, text };
  if (text === CONDITIONAL_HEAD) return { kind: 'conditional', label: '', body: text, text };
  if (QUESTIONS.has(text)) return { kind: 'question', label: '', body: text, text };
  for (const [kind, prefix] of FIXED) {
    if (text.startsWith(prefix) && text.length > prefix.length) return { kind, label: prefix, body: text.slice(prefix.length), text };
  }
  for (const [kind, start, end] of OPEN) {
    if (!text.startsWith(start)) continue;
    const i = text.indexOf(end, start.length);
    if (i < 0) break; // 끝 표시가 없으면 일반 줄
    const cut = i + end.length - 1; // 쌍점까지 이름표, 뒤 공백부터 본문
    return { kind, label: text.slice(0, cut), body: text.slice(cut), text };
  }
  return { kind: 'plain', label: '', body: text, text };
}

// 묶음을 새로 여는 종류. 나머지(일반 줄·질문·원문)는 아래 규칙으로 앞 묶음에 이어지거나 새 묶음이 돼요.
const OPENS = new Set(['lead', 'excluded', 'formula', 'counter', 'basis', 'context', 'source', 'codebook', 'rule', 'conditional', 'finding']);
// 일반 줄이 이어 붙는 묶음: 계산식 뒤 설명, 조건 머리 뒤 조건 줄, 근거 원문 뒤 이어지는 줄
const CONTINUES = new Set(['formula', 'conditional', 'source']);

/** 층 본문 → 묶음 목록 [{ kind, lines: [{kind,label,body,text}] }]. 모든 줄을 원래 순서대로 한 번씩 담아요. */
export function layerBlocks(text) {
  const blocks = [];
  let cur = null;
  const open = (kind, line) => {
    cur = { kind, lines: [line] };
    blocks.push(cur);
  };
  for (const raw of String(text ?? '').split('\n')) {
    const line = classifyLine(raw);
    const k = line.kind;
    if (OPENS.has(k)) {
      // 판단이나 횟수 줄이 연달아 오면 한 묶음으로
      if (cur?.kind === k && (k === 'finding' || k === 'counter')) cur.lines.push(line);
      else open(k, line);
    } else if (k === 'period') {
      if (cur?.kind === 'context') cur.lines.push(line);
      else open('context', line);
    } else if (k === 'quote' || k === 'question') {
      if (cur?.kind === 'source') cur.lines.push(line);
      else open(k === 'quote' ? 'source' : 'plain', line);
    } else if (cur && CONTINUES.has(cur.kind)) {
      cur.lines.push(line);
    } else if (cur?.kind === 'plain') {
      cur.lines.push(line);
    } else {
      open('plain', line);
    }
  }
  return blocks;
}
