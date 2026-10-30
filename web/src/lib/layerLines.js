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

// ---- ① 본문의 단순 출처 안내 문장(10/30 화면 중복 정리) ----
// 예: '이 내용은 약관 제3조(보장종목별 보상내용)에서 규정하고 있습니다. [약관 인쇄 95쪽]'
// 같은 조항·쪽은 아래 근거 원문 박스(문서명·인쇄 쪽·조항)가 이미 보여 줘서 화면에서만 숨겨요. 서버 응답은 그대로예요.
// 문장 전체가 '(이 내용은·관련) 약관 제N조(…)…에(서) 규정·명시·확인…'뿐일 때만 숨겨요. 조항 뒤에 보상 조건·계산·금액 같은
// 내용이 오면(예: '…에서 단순한 피로에 대한 치료는 보상하지 않는다고 명시') 그 문장은 남겨요.
const ARTICLE_TAIL = String.raw`(?:\s*(?:\([^()]{0,40}\)|[①-⑳]|제?\s*\d+\s*(?:호|항|목)|[0-9가-힣]{0,8}(?:급여|비급여|실손의료비)|특별약관\s*\d?|[<＜]표\s*\d+[>＞]|이하|및|·|,))*`;
const ARTICLE = String.raw`제\s*\d+\s*조(?:의\s*\d+)?${ARTICLE_TAIL}`;
const SOURCE_NOTE_RE = new RegExp(
  // 앞: '이 내용은', '해당 내용은', '관련 약관 내용은', '이와 관련된 약관 근거는', '이 계산은', '이는' … (없어도 됨)
  String.raw`^(?:(?:이와\s*관련된|관련된?|이|이러한|해당|위)\s*(?:내용|사항|조건|기준|규정|계산|약관\s*근거|약관\s*내용)?\s*(?:은|는|이|가)?\s+|이는\s+)?` +
    String.raw`(?:관련\s+)?(?:약관\s*(?:의\s*)?(?:내용|근거)?\s*(?:은|는)?\s*)?` +
    // 조항: '제3조(보장종목별 보상내용) (2) 질병비급여 ③ 17호', '제3조(…)와 제5조(…)'
    String.raw`${ARTICLE}(?:\s*(?:와|과|및)\s*${ARTICLE})*\s*(?:에서|에|에서도)\s*` +
    String.raw`(?:규정|명시|기재|확인|명기|안내|근거)(?<tail>[^.!?\[\]]{0,20})[.!?]?$`,
);
// 동사 뒤에 내용이 이어지면 출처 안내가 아니에요('…에 근거하여 30,000원을 공제해요', '…에 명시된 대로 보상하지 않아요')
const CONTENT_TAIL_RE = /\d|공제|지급|한도|금액|횟수|차감|보상하|보상되|보상받|보장되|보장받|적용되|제외/;
// 문장 하나 + 그 뒤의 출처 표시([약관 인쇄 95쪽]) + 공백. 이어 붙이면 원래 줄과 같아요. '26.02'처럼 바로 글자가 오는 마침표는 끊지 않아요.
const PIECE_RE = /[\s\S]*?[.!?](?=\s|\[|$)(?:\s*\[[^\]\n]*\])*\s*|[\s\S]+$/g;

/** 줄을 문장 조각으로. 조각을 이어 붙이면 원래 줄과 같아요. */
export function sentencePieces(text) {
  return String(text ?? '').match(PIECE_RE) ?? [];
}

/** 출처 표시와 앞뒤 공백을 뗀 문장이 단순 출처 안내인지 */
export function isSourceNote(piece) {
  const core = piece.replace(/(?:\s*\[[^\]\n]*\])+\s*$/, '').trim();
  const m = core.match(SOURCE_NOTE_RE);
  return Boolean(m) && !CONTENT_TAIL_RE.test(m.groups.tail);
}

/** 층 본문 → 묶음 목록 [{ kind, lines: [{kind,label,body,text,hidden?,dropped?}] }]. 모든 줄을 원래 순서대로 한 번씩 담아요.
 * dropSourceNotes: 머리말 없는 일반 줄(LLM 문장)에서 단순 출처 안내 문장을 숨겨요(① 층에서만 씀). 숨긴 문장은 dropped에,
 * 남은 글은 body에 담아요(남은 조각은 원문 그대로). 줄 전체가 출처 안내뿐이면 hidden이에요. */
export function layerBlocks(text, { dropSourceNotes = false } = {}) {
  const blocks = [];
  let cur = null;
  const open = (kind, line) => {
    cur = { kind, lines: [line] };
    blocks.push(cur);
  };
  for (const raw of String(text ?? '').split('\n')) {
    const line = classifyLine(raw);
    if (dropSourceNotes && line.kind === 'plain') {
      const pieces = sentencePieces(raw);
      const dropped = pieces.filter(isSourceNote);
      if (dropped.length) {
        line.dropped = dropped;
        line.body = pieces.filter((p) => !isSourceNote(p)).join('').trimEnd();
        line.hidden = line.body.trim() === '';
      }
    }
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
