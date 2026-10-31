<script>
  // 2. 진료 정보와 3. 질문. Streamlit 화면(app/app.py visit_form)과 같은 칸·같은 규칙이에요.
  // 두 단계가 한 컴포넌트라 단계를 오가도 값이 그대로예요. step: 1이면 진료 정보, 2면 질문을 보여요.
  // 영수증 칸 기본값과 단순 피로 신호는 서버(/api/hints)가 알려 주고, 사용자가 확인한 값만 보내요.
  import { tick } from 'svelte';
  import { focusInput } from './fieldFocus.js';
  import { api, shortName } from './api.js';

  // needs: 답변이 되물은 코드(ASK_*). 그 칸에 호박색 표시를 하고, 채우면 표시가 사라져요.
  // draft: 오른쪽 영수증에 적을 값(진료일·치료·부위·진료비·질문). 화면이 읽기만 해요.
  let { meta, generation = null, needs = [], step = 1, draft = $bindable(null) } = $props();

  const FATIGUE = 'simple_fatigue';
  const UNKNOWN = '모름';
  const PURPOSES = { treatment: '질환·통증 치료', fatigue: '단순 피로 해소 (진단받은 질환 없음)' };

  let question = $state('');
  let visitDate = $state('');
  let visitType = $state('outpatient');
  let treatment = $state(null);
  let cause = $state(null);
  let parts = $state([]);
  let purpose = $state('treatment');
  let disease = $state(null);
  let diseaseText = $state('');
  let severity = $state('non_severe');
  let facility = $state(null);
  let cost = $state(null);
  let costText = $state('');
  let billingManual = $state(null);
  let billingOverride = $state(false);
  let fatigueAnswer = $state('unknown');
  let sameDay = $state(false);
  let totalOnly = $state(false);
  let items = $state([{ treatment: null, cost: null, billing: null }]);
  let histMode = $state('none');
  let histRows = $state([{ date: '', treatment: 'eswt', part: null, billing: 'nonbenefit' }]);
  let hint = $state(null);
  let root = $state(null);

  // 사용자가 손댄 값이 있는지: 처음(또는 예시를 불러온 뒤) 모습과 비교해요. 예시로 덮어쓰기 전에 확인을 받으려고 써요.
  const snap = () =>
    JSON.stringify([question, visitDate, visitType, treatment, cause, parts, purpose, disease, diseaseText, severity, facility, cost,
      billingManual, fatigueAnswer, sameDay, totalOnly, items, histMode, histRows]);
  let baseline = snap();
  export function isDirty() {
    return snap() !== baseline;
  }

  $effect(() => {
    draft = { visitDate, treatment, parts: [...parts], cost: !totalOnly && Number(cost) > 0 ? Number(cost) : null, question };
  });

  // 진료비는 쉼표를 넣어 보여 주고 숫자만 보내요.
  function onCost(e) {
    const n = e.currentTarget.value.replace(/[^\d]/g, '');
    cost = n ? Number(n) : null;
    costText = n ? Number(n).toLocaleString('ko-KR') : '';
  }
  const treatmentSub = (label) => (label.match(/\(([^)]*)\)/) ?? [])[1] ?? '';
  // 칸 나눔 버튼은 한 번 더 누르면 '모름'으로 돌아가요.
  const toggle = (cur, v) => (cur === v ? null : v);

  const diseases = $derived(Object.entries(meta.disease).filter(([k]) => k !== FATIGUE));
  const autoBilling = $derived(hint?.billing_default ?? null);
  const billing = $derived(autoBilling && !billingOverride ? autoBilling : billingManual);

  $effect(() => {
    const body = { question, disease_text: diseaseText || null, treatment, visit_date: visitDate || null };
    const timer = setTimeout(async () => {
      try {
        hint = await api.hints(body);
      } catch {
        hint = null; // 도움말이 안 와도 양식은 그대로 쓸 수 있어요
      }
    }, 350);
    return () => clearTimeout(timer);
  });

  // 이전 치료 '있음'을 고르면 비어 있는 치료 부위 칸에 이번 진료 부위를 기본값으로 채워요(보이는 값이라 바꿀 수 있어요).
  // 금감원 체외충격파 기준은 부위별로 세서, 이전 치료에 부위가 없으면 그 부위 횟수를 셀 수 없어요.
  function fillHistParts() {
    histRows = histRows.map((r) => (r.part ? r : { ...r, part: parts[0] ?? null }));
  }

  function togglePart(code) {
    parts = parts.includes(code) ? parts.filter((p) => p !== code) : [...parts, code];
  }

  // 되묻기 코드 → 아직 비었는지. 비었을 때만 호박색 표시를 해요.
  function missing(code) {
    if (!needs.includes(code)) return false;
    switch (code) {
      case 'ASK_VISIT_DATE': return !visitDate;
      case 'ASK_VISIT_TYPE': return !visitType;
      case 'ASK_TREATMENT': return !treatment;
      case 'ASK_CAUSE': return !cause;
      case 'ASK_BODY_PART': return parts.length === 0;
      case 'ASK_DISEASE': return !disease && !diseaseText.trim();
      case 'ASK_FACILITY_TYPE': return !facility;
      case 'ASK_COST': return totalOnly || !(Number(cost) > 0);
      case 'ASK_BILLING_CATEGORY': return !billing;
      case 'ASK_HISTORY': return histMode !== 'yes' || !histRows.some((r) => r.date);
      default: return true; // 중증 여부처럼 기본값이 있는 칸은 확인할 때까지 표시
    }
  }

  // 예시 질문의 입력을 칸에 옮긴다. 옮긴 값은 사용자가 적은 값이 아니라서 기준 모습도 함께 바꿔요.
  export function loadInput(input) {
    const v = input.visit ?? {};
    question = input.question;
    visitDate = v.visit_date ?? '';
    visitType = v.visit_type ?? null;
    treatment = v.treatment ?? null;
    cause = v.cause ?? null;
    parts = [...(v.body_parts ?? [])];
    purpose = v.disease === FATIGUE ? 'fatigue' : 'treatment';
    disease = v.disease ?? null;
    diseaseText = v.disease_text ?? '';
    severity = v.severity ?? 'non_severe';
    facility = v.facility_type ?? null;
    cost = v.cost_krw ?? null;
    costText = cost === null ? '' : Number(cost).toLocaleString('ko-KR');
    billingManual = v.billing_category ?? null;
    billingOverride = true;
    fatigueAnswer = 'unknown';
    sameDay = !!v.items?.length;
    totalOnly = false;
    items = v.items?.length ? v.items.map(r => ({ treatment: r.treatment, cost: r.cost_krw, billing: r.billing_category })) : [{ treatment: null, cost: null, billing: null }];
    histMode = input.history === null ? 'unknown' : input.history?.length ? 'yes' : 'none';
    histRows = input.history?.length ? input.history.map(r => ({ date: r.date, treatment: r.treatment, part: r.body_parts?.[0] ?? null, billing: r.billing_category })) : [{ date: '', treatment: 'eswt', part: null, billing: 'nonbenefit' }];
    baseline = snap();
  }

  // 결과 카드에서 적은 값(visit 칸 이름 → 값, askPatch.js buildPatch)을 칸에 채운다. 입력 단계로 돌아와도 같은 값이 보여요.
  export function applyPatch(patch) {
    if ('visit_type' in patch) visitType = patch.visit_type;
    if ('cause' in patch) cause = patch.cause;
    if ('severity' in patch) severity = patch.severity;
    if ('facility_type' in patch) facility = patch.facility_type;
    if ('treatment' in patch) {
      treatment = patch.treatment;
      billingOverride = false;
    }
    if ('billing_category' in patch) {
      billingOverride = Boolean(autoBilling); // 치료로 정해지는 칸이 있어도 사용자가 고른 값을 써요
      billingManual = patch.billing_category;
    }
    if ('visit_date' in patch) visitDate = patch.visit_date;
    if ('cost_krw' in patch) {
      cost = patch.cost_krw;
      costText = Number(cost).toLocaleString('ko-KR');
      totalOnly = false;
    }
    if ('body_parts' in patch) parts = [...patch.body_parts];
    if ('disease' in patch) {
      disease = patch.disease;
      purpose = 'treatment';
    }
    if ('disease_text' in patch) diseaseText = patch.disease_text;
  }

  // 쓰기형 되묻기: 그 칸을 열어 화면 가운데로 데려가고 커서를 둔다.
  export async function focusField(code) {
    if (code === 'ASK_COST') totalOnly = false;
    if (code === 'ASK_HISTORY') {
      histMode = 'yes';
      fillHistParts();
    }
    if (code === 'ASK_BILLING_CATEGORY' && autoBilling) billingOverride = true;
    await tick();
    const target = code === 'ASK_BILLING_CATEGORY' && treatment === null ? 'ASK_TREATMENT' : code;
    return focusInput(root, target, code === 'ASK_HISTORY' ? 'input[type="date"]' : undefined);
  }

  const toInt = (v) => (v === null || v === '' || v === undefined || Number.isNaN(Number(v)) ? null : Math.round(Number(v)));

  // 화면이 '예상 보험금 보기'를 누르면 부른다. 질문이 비었으면 error를 돌려준다.
  export function build() {
    if (!question.trim()) return { error: '질문을 적어 주세요.', field: 'QUESTION' };
    let finalDisease = disease;
    const filled = [];
    if (purpose === 'fatigue') {
      finalDisease = FATIGUE;
    } else if (hint?.fatigue && fatigueAnswer === 'yes') {
      finalDisease = FATIGUE; // 질문 문장에서 찾은 값이라 확인받은 뒤 filled_from_text에 남겨요
      filled.push('visit.disease');
    }
    const extra = sameDay
      ? items
          .filter((r) => r.treatment)
          .map((r) => ({
            treatment: r.treatment,
            cost_krw: totalOnly ? null : toInt(r.cost) || null,
            billing_category: r.billing || null,
            disease: finalDisease,
          }))
      : [];
    const visit = {
      visit_date: visitDate || null,
      visit_type: visitType,
      treatment,
      cause,
      body_parts: parts.length ? [...parts] : null,
      disease: finalDisease,
      disease_text: diseaseText.trim() || null,
      severity: generation === 4 ? null : severity,
      facility_type: facility,
      cost_krw: !totalOnly && toInt(cost) > 0 ? toInt(cost) : null, // 비우면 모름(진료비 되묻기)
      billing_category: billing,
      items: extra,
    };
    const history =
      histMode === 'none'
        ? []
        : histMode === 'unknown'
          ? null
          : histRows.filter((r) => r.date && r.treatment).map((r) => ({ date: r.date, treatment: r.treatment, body_parts: r.part ? [r.part] : null, billing_category: r.billing || null }));
    return { question: question.trim(), visit, history, filled };
  }
</script>

<div class="block" bind:this={root}>
  {#if step === 2}
    <label class="field" data-ask="QUESTION">
      <span>질문<em class="req">필수</em></span>
      <textarea bind:value={question} aria-describedby="question-hint" placeholder="예: 9월 10일에 체외충격파 1회 받고 12만 원 냈어요. 얼마 받을 수 있어요?"></textarea>
    </label>
    <p class="privacy" id="question-hint"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></svg>이름·주민번호·전화번호는 적지 마세요. 보내기 전에 한 번 더 가려요.</p>

    {#if hint?.fatigue && purpose !== 'fatigue'}
      <div class="note">
        {#if hint.fatigue.kind === 'suggest'}
          <p>질문에 이런 말이 있어요: {hint.fatigue.matched.map((w) => `'${w}'`).join(', ')}. <strong>진단받은 질환 없이 피로를 풀려는 목적</strong>으로 받은 치료였나요?</p>
        {:else}
          <p>질문에 피로 이야기와 다른 사정이 함께 있어요({hint.fatigue.matched.map((w) => `'${w}'`).join(', ')}). 치료 목적을 확인해 주세요.</p>
        {/if}
        <p class="hint">약관은 단순한 피로·권태로 업무나 일상생활에 지장이 없는 경우를 보상하지 않아요. 진단받은 질환이 있으면 '아니요'예요.</p>
        <div class="radios">
          <label class="check"><input type="radio" bind:group={fatigueAnswer} value="unknown" /> 모르겠어요</label>
          <label class="check"><input type="radio" bind:group={fatigueAnswer} value="yes" /> 예, 피로를 풀려고 받았어요</label>
          <label class="check"><input type="radio" bind:group={fatigueAnswer} value="no" /> 아니요, 질환·통증 치료였어요</label>
        </div>
      </div>
    {/if}
  {:else}
    <div class="field" data-ask="ASK_TREATMENT" class:need={missing('ASK_TREATMENT')}>
      <span class="lbl" id="tr-l">받은 치료</span>
      <div class="opts" role="group" aria-labelledby="tr-l">
        {#each Object.entries(meta.treatment) as [k, v] (k)}
          <button type="button" class="opt" aria-pressed={treatment === k} onclick={() => { treatment = toggle(treatment, k); billingOverride = false; }}>
            {shortName(v)}{#if treatmentSub(v)}<small>{treatmentSub(v)}</small>{/if}
          </button>
        {/each}
      </div>
    </div>

    <!-- 2열. 짝을 맞춰 빈 칸이 생기지 않게 -->
    <div class="grid">
      <label class="field" data-ask="ASK_VISIT_DATE" class:need={missing('ASK_VISIT_DATE')}><span>진료일</span><input type="date" bind:value={visitDate} min="2020-01-01" max="2030-12-31" /></label>
      <label class="field" data-ask="ASK_COST" class:need={missing('ASK_COST')}>
        <span>낸 진료비</span>
        <span class="money"><input type="text" inputmode="numeric" value={costText} oninput={onCost} disabled={totalOnly} placeholder="0" /><span aria-hidden="true">원</span></span>
      </label>
      <div class="field" data-ask="ASK_VISIT_TYPE" class:need={missing('ASK_VISIT_TYPE')}>
        <span class="lbl" id="vt-l">통원/입원</span>
        <div class="seg" role="group" aria-labelledby="vt-l">
          <button type="button" aria-pressed={visitType === 'outpatient'} onclick={() => (visitType = toggle(visitType, 'outpatient'))}>통원</button>
          <button type="button" aria-pressed={visitType === 'inpatient'} onclick={() => (visitType = toggle(visitType, 'inpatient'))}>입원</button>
        </div>
      </div>
      <div class="field" data-ask="ASK_CAUSE" class:need={missing('ASK_CAUSE')}>
        <span class="lbl" id="ca-l">원인</span>
        <div class="seg" role="group" aria-labelledby="ca-l">
          {#each Object.entries(meta.cause) as [k, v] (k)}
            <button type="button" aria-pressed={cause === k} onclick={() => (cause = toggle(cause, k))}>{shortName(v)}</button>
          {/each}
        </div>
      </div>
      <div class="field span2" data-ask="ASK_BODY_PART" class:need={missing('ASK_BODY_PART')}>
        <span class="lbl" id="bp-l">치료 부위</span>
        <div class="pills" role="group" aria-labelledby="bp-l">
          {#each Object.entries(meta.body_part) as [k, v] (k)}
            <button type="button" class="pill" aria-pressed={parts.includes(k)} onclick={() => togglePart(k)}>{shortName(v)}</button>
          {/each}
        </div>
      </div>
      <label class="field" data-ask="disease-code" class:need={missing('ASK_DISEASE')}>
        <span>진단받은 질환</span>
        <select bind:value={disease} disabled={purpose === 'fatigue'}>
          <option value={null}>{UNKNOWN}</option>
          {#each diseases as [k, v] (k)}<option value={k}>{shortName(v)}</option>{/each}
        </select>
      </label>
      <label class="field" data-ask="ASK_FACILITY_TYPE" class:need={missing('ASK_FACILITY_TYPE')}>
        <span>의료기관<em class="opt">선택</em></span>
        <select bind:value={facility}>
          <option value={null}>{UNKNOWN}</option>
          {#each Object.entries(meta.facility) as [k, v] (k)}<option value={k}>{shortName(v)}</option>{/each}
        </select>
      </label>
    </div>

    <div class="more">
      <p class="more-title">더 알면 정확해져요<em class="opt">선택</em></p>
      <div class="grid">
        <div class="field">
          <span class="lbl" id="pu-l">치료 목적</span>
          <div class="seg" role="group" aria-labelledby="pu-l">
            <button type="button" aria-pressed={purpose === 'treatment'} onclick={() => (purpose = 'treatment')}>질환·통증 치료</button>
            <button type="button" aria-pressed={purpose === 'fatigue'} onclick={() => (purpose = 'fatigue')}>단순 피로 해소</button>
          </div>
        </div>
        <label class="field" data-ask="ASK_DISEASE" class:need={missing('ASK_DISEASE')}><span>질환명<em class="opt">자유롭게</em></span><input type="text" bind:value={diseaseText} placeholder="예: 석회성 건염" /></label>
        {#if generation !== 4}
          <label class="field span2" data-ask="ASK_SEVERITY" class:need={missing('ASK_SEVERITY')}>
            <span>산정특례 대상 질환 치료인가요?{generation === 5 ? '' : ' (5세대만)'}</span>
            <select bind:value={severity} aria-describedby="severity-hint">
              <option value="non_severe">아니요 (비중증)</option>
              <option value="severe">예 (중증)</option>
            </select>
            <small class="hint" id="severity-hint">암·희귀질환 등으로 산정특례 등록 안내를 받은 적이 없다면 '아니요'예요.</small>
          </label>
        {/if}
      </div>

      <div class="billing">
        {#if autoBilling}
          <p class="hint">영수증 칸: <strong>{autoBilling === 'nonbenefit' ? '비급여' : '급여'}</strong> · {hint.billing_reason}</p>
          <label class="check"><input type="checkbox" bind:checked={billingOverride} /> 영수증에 다르게 찍혔어요</label>
        {:else if treatment !== null}
          <p class="hint">{hint?.billing_reason ?? ''}</p>
        {/if}
        {#if treatment !== null && (!autoBilling || billingOverride)}
          <label class="field" data-ask="ASK_BILLING_CATEGORY" class:need={missing('ASK_BILLING_CATEGORY')}>
            <span>영수증 칸</span>
            <select bind:value={billingManual}>
              <option value={null}>모름 / 아직 병원 가기 전</option>
              <option value="benefit">급여</option>
              <option value="nonbenefit">비급여</option>
            </select>
          </label>
        {/if}
      </div>

      <div class="sub">
        <label class="check"><input type="checkbox" bind:checked={sameDay} /> 같은 날 다른 치료도 받았어요 (예: 주사 + 도수치료)</label>
        {#if sameDay}
          <label class="check"><input type="checkbox" bind:checked={totalOnly} /> 치료별 금액은 모르고 병원비 총액만 알아요</label>
          {#if totalOnly}
            <p class="note">도수치료·주사 같은 치료는 실손에서 치료마다 따로 공제해서, 총액만으로는 금액을 정할 수 없어요. 병원에서 <strong>진료비 세부산정내역서</strong>를 받으면 치료별 금액이 적혀 있어요. 지금은 치료만 고르면 무엇을 확인해야 하는지 알려 드려요.</p>
          {:else}
            <p class="hint">치료마다 영수증 금액을 따로 적어 주세요. 영수증 칸은 비워 두면 치료로 정해지는 경우 자동으로 채워요.</p>
          {/if}
          <table class="rows">
            <thead><tr><th>치료</th>{#if !totalOnly}<th>진료비(원)</th>{/if}<th>영수증 칸</th><th></th></tr></thead>
            <tbody>
              {#each items as row, i (i)}
                <tr>
                  <td>
                    <select bind:value={row.treatment} aria-label="치료">
                      <option value={null}>고르기</option>
                      {#each Object.entries(meta.treatment) as [k, v] (k)}<option value={k}>{shortName(v)}</option>{/each}
                    </select>
                  </td>
                  {#if !totalOnly}<td><input type="number" min="0" step="1000" bind:value={row.cost} aria-label="진료비" /></td>{/if}
                  <td>
                    <select bind:value={row.billing} aria-label="영수증 칸">
                      <option value={null}>자동/모름</option>
                      <option value="benefit">급여</option>
                      <option value="nonbenefit">비급여</option>
                    </select>
                  </td>
                  <td><button type="button" class="link" onclick={() => (items = items.filter((_, j) => j !== i))} disabled={items.length === 1}>빼기</button></td>
                </tr>
              {/each}
            </tbody>
          </table>
          <button type="button" class="sec small" onclick={() => (items = [...items, { treatment: null, cost: null, billing: null }])}>치료 더하기</button>
        {/if}
      </div>

      <div class="sub" data-ask="ASK_HISTORY" class:need={missing('ASK_HISTORY')}>
        <span class="lbl">이전에 같은 치료를 받은 적</span>
        <div class="radios inline">
          <label class="check"><input type="radio" bind:group={histMode} value="none" /> 없음</label>
          <label class="check"><input type="radio" bind:group={histMode} value="unknown" /> 모름</label>
          <label class="check"><input type="radio" bind:group={histMode} value="yes" onchange={fillHistParts} /> 있음</label>
        </div>
        {#if histMode === 'yes'}
          <table class="rows">
            <thead><tr><th>날짜</th><th>치료</th><th>치료 부위</th><th>영수증 칸</th><th></th></tr></thead>
            <tbody>
              {#each histRows as row, i (i)}
                <tr>
                  <td><input type="date" bind:value={row.date} aria-label="날짜" /></td>
                  <td>
                    <select bind:value={row.treatment} aria-label="치료">
                      {#each Object.entries(meta.treatment) as [k, v] (k)}<option value={k}>{shortName(v)}</option>{/each}
                    </select>
                  </td>
                  <td>
                    <select bind:value={row.part} aria-label="치료 부위">
                      <option value={null}>모름</option>
                      {#each Object.entries(meta.body_part) as [k, v] (k)}<option value={k}>{shortName(v)}</option>{/each}
                    </select>
                  </td>
                  <td>
                    <select bind:value={row.billing} aria-label="영수증 칸">
                      <option value={null}>모름</option>
                      <option value="benefit">급여</option>
                      <option value="nonbenefit">비급여</option>
                    </select>
                  </td>
                  <td><button type="button" class="link" onclick={() => (histRows = histRows.filter((_, j) => j !== i))} disabled={histRows.length === 1}>빼기</button></td>
                </tr>
              {/each}
            </tbody>
          </table>
          <button type="button" class="sec small" onclick={() => (histRows = [...histRows, { date: '', treatment: treatment ?? 'eswt', part: parts[0] ?? null, billing: 'nonbenefit' }])}>이전 치료 더하기</button>
        {/if}
      </div>
    </div>
  {/if}
</div>

<style>
  .block { display: grid; gap: 24px; }
  .grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 22px 18px; }
  .span2 { grid-column: 1 / -1; }

  /* 치료 카드: 이름 + 괄호 속 설명 */
  .opts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
  button.opt { text-align: left; padding: 13px 16px; display: grid; gap: 2px; font-size: 16px; line-height: 1.4; }
  button.opt small { font-size: 14px; font-weight: 500; color: var(--ink-3); }
  button.opt[aria-pressed='true'] small { color: var(--brand-deep); }

  .money { position: relative; display: block; }
  .money input { font-size: 22px; font-weight: 750; padding-right: 48px; text-align: right; }
  .money span { position: absolute; right: 18px; top: 50%; transform: translateY(-50%); font-weight: 700; color: var(--ink-3); }

  .privacy { display: flex; gap: 10px; align-items: center; color: var(--ink-2); font-size: 16px; }
  .privacy svg { flex: none; }

  .more { display: grid; gap: 22px; padding-top: 24px; border-top: 1px solid var(--line); }
  .more-title { font-size: 18px; font-weight: 800; letter-spacing: -0.02em; display: flex; gap: 8px; align-items: baseline; }
  .billing, .sub { display: grid; gap: 10px; }
  .billing:empty { display: none; }
  .sub { border-top: 1px solid var(--line); padding-top: 20px; }
  .radios { display: grid; gap: 6px; margin-top: 4px; }
  .radios.inline { display: flex; gap: 22px; flex-wrap: wrap; margin-top: 0; }
  .rows { width: 100%; border-collapse: collapse; font-size: 14px; }
  .rows th { text-align: left; font-weight: 600; font-size: 14px; color: var(--ink-3); padding: 4px 6px; }
  .rows td { padding: 4px 6px; vertical-align: middle; }
  .rows td:last-child { width: 48px; }
  .rows select, .rows input { min-height: 44px; padding: 8px 10px; font-size: 16px; }

  @media (max-width: 640px) {
    .grid, .opts { grid-template-columns: 1fr; }
    .rows thead { display: none; }
    .rows tr { display: grid; gap: 4px; padding: 8px 0; border-bottom: 1px solid var(--line); }
  }
</style>
