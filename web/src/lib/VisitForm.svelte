<script>
  // 2. 질문과 진료 정보. Streamlit 화면(app/app.py visit_form)과 같은 칸·같은 규칙이에요.
  // 영수증 칸 기본값과 단순 피로 신호는 서버(/api/hints)가 알려 주고, 사용자가 확인한 값만 보내요.
  import { api, shortName } from './api.js';

  // needs: 답변이 되물은 코드(ASK_*). 그 칸에 호박색 표시를 하고, 채우면 표시가 사라져요.
  let { meta, generation = null, needs = [] } = $props();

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

  // 답변 쪽 버튼으로 고른 값을 칸에 채운다(고르기형 되묻기).
  export function setField(code, value) {
    if (code === 'ASK_CAUSE') cause = value;
    else if (code === 'ASK_VISIT_TYPE') visitType = value;
    else if (code === 'ASK_TREATMENT') treatment = value;
    else if (code === 'ASK_SEVERITY') severity = value;
    else if (code === 'ASK_FACILITY_TYPE') facility = value;
    else if (code === 'ASK_BILLING_CATEGORY') {
      billingOverride = Boolean(autoBilling);
      billingManual = value;
    }
  }

  // 쓰기형 되묻기: 그 칸을 열어 화면 가운데로 데려가고 커서를 둔다.
  export function focusField(code) {
    if (code === 'ASK_COST') {
      totalOnly = false;
    }
    if (code === 'ASK_HISTORY') {
      histMode = 'yes';
      fillHistParts();
    }
    setTimeout(() => {
      const el = root?.querySelector(`[data-ask="${code}"]`);
      if (!el) return;
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      el.querySelector('input:not([disabled]), select:not([disabled]), textarea')?.focus({ preventScroll: true });
    }, 0);
  }

  const toInt = (v) => (v === null || v === '' || v === undefined || Number.isNaN(Number(v)) ? null : Math.round(Number(v)));

  // 화면이 '예상 보험금 보기'를 누르면 부른다. 질문이 비었으면 error를 돌려준다.
  export function build() {
    if (!question.trim()) return { error: '질문을 적어 주세요.' };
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
  <label class="field">
    <span>질문</span>
    <textarea bind:value={question} placeholder="예: 9월 10일에 체외충격파 1회 받고 12만 원 냈어요. 얼마 받을 수 있어요?"></textarea>
  </label>
  <p class="hint">이름·주민번호·전화번호는 적지 마세요. 보내기 전에 한 번 더 가려요.</p>

  <div class="grid">
    <label class="field" data-ask="ASK_VISIT_DATE" class:need={missing('ASK_VISIT_DATE')}><span>진료일</span><input type="date" bind:value={visitDate} min="2020-01-01" max="2030-12-31" /></label>
    <label class="field" data-ask="ASK_VISIT_TYPE" class:need={missing('ASK_VISIT_TYPE')}>
      <span>통원/입원</span>
      <select bind:value={visitType}>
        <option value={null}>{UNKNOWN}</option>
        <option value="outpatient">통원</option>
        <option value="inpatient">입원</option>
      </select>
    </label>
    <label class="field" data-ask="ASK_TREATMENT" class:need={missing('ASK_TREATMENT')}>
      <span>받은 치료</span>
      <select bind:value={treatment} onchange={() => (billingOverride = false)}>
        <option value={null}>{UNKNOWN}</option>
        {#each Object.entries(meta.treatment) as [k, v] (k)}<option value={k}>{v}</option>{/each}
      </select>
    </label>
    <label class="field" data-ask="ASK_CAUSE" class:need={missing('ASK_CAUSE')}>
      <span>원인</span>
      <select bind:value={cause}>
        <option value={null}>{UNKNOWN}</option>
        {#each Object.entries(meta.cause) as [k, v] (k)}<option value={k}>{v}</option>{/each}
      </select>
    </label>
    <label class="field">
      <span>치료 목적</span>
      <select bind:value={purpose}>
        {#each Object.entries(PURPOSES) as [k, v] (k)}<option value={k}>{v}</option>{/each}
      </select>
    </label>
    <label class="field" data-ask="ASK_DISEASE" class:need={missing('ASK_DISEASE')}>
      <span>질환</span>
      <select bind:value={disease} disabled={purpose === 'fatigue'}>
        <option value={null}>{UNKNOWN}</option>
        {#each diseases as [k, v] (k)}<option value={k}>{v}</option>{/each}
      </select>
    </label>
    <label class="field"><span>질환명(자유롭게)</span><input type="text" bind:value={diseaseText} /></label>
    <label class="field" data-ask="ASK_FACILITY_TYPE" class:need={missing('ASK_FACILITY_TYPE')}>
      <span>의료기관</span>
      <select bind:value={facility}>
        <option value={null}>{UNKNOWN}</option>
        {#each Object.entries(meta.facility) as [k, v] (k)}<option value={k}>{shortName(v)}</option>{/each}
      </select>
    </label>
    {#if generation !== 4}
      <label class="field" data-ask="ASK_SEVERITY" class:need={missing('ASK_SEVERITY')}>
        <span>산정특례 대상 질환 치료인가요?{generation === 5 ? '' : ' (5세대만)'}</span>
        <select bind:value={severity}>
          <option value="non_severe">아니요 (비중증)</option>
          <option value="severe">예 (중증)</option>
        </select>
        <small class="hint">암·희귀질환 등으로 산정특례 등록 안내를 받은 적이 없다면 '아니요'예요.</small>
      </label>
    {/if}
  </div>

  <fieldset class="parts" data-ask="ASK_BODY_PART" class:need={missing('ASK_BODY_PART')}>
    <legend>치료 부위</legend>
    {#each Object.entries(meta.body_part) as [k, v] (k)}
      <label class="chip" class:on={parts.includes(k)}>
        <input type="checkbox" checked={parts.includes(k)} onchange={() => togglePart(k)} />
        {shortName(v)}
      </label>
    {/each}
  </fieldset>

  <div class="cost">
    <label class="field" data-ask="ASK_COST" class:need={missing('ASK_COST')}>
      <span>진료비(원)</span>
      <input type="number" min="0" step="1000" bind:value={cost} disabled={totalOnly} placeholder="병원에서 안내받은 예상 금액도 괜찮아요" />
    </label>
  </div>

  <div class="billing">
    {#if autoBilling}
      <p class="hint">영수증 칸: <strong>{autoBilling === 'nonbenefit' ? '비급여' : '급여'}</strong> · {hint.billing_reason}</p>
      <label class="check"><input type="checkbox" bind:checked={billingOverride} /> 영수증에 다르게 찍혔어요</label>
    {:else if treatment === null}
      <p class="hint">영수증 칸: 받은 치료를 고르면 알아서 정하거나, 필요할 때만 물어요.</p>
    {:else}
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

  {#if hint?.fatigue && purpose !== 'fatigue'}
    <div class="note warn">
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

  <div class="sub">
    <label class="check"><input type="checkbox" bind:checked={sameDay} /> 같은 날 다른 치료도 받았어요 (예: 주사 + 도수치료)</label>
    {#if sameDay}
      <label class="check"><input type="checkbox" bind:checked={totalOnly} /> 치료별 금액은 모르고 병원비 총액만 알아요</label>
      {#if totalOnly}
        <p class="note info">도수치료·주사 같은 치료는 실손에서 치료마다 따로 공제해서, 총액만으로는 금액을 정할 수 없어요. 병원에서 <strong>진료비 세부산정내역서</strong>를 받으면 치료별 금액이 적혀 있어요. 지금은 치료만 고르면 무엇을 확인해야 하는지 알려 드려요.</p>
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
      <button type="button" class="secondary small" onclick={() => (items = [...items, { treatment: null, cost: null, billing: null }])}>치료 더하기</button>
    {/if}
  </div>

  <div class="sub" data-ask="ASK_HISTORY" class:need={missing('ASK_HISTORY')}>
    <p class="label">이전에 같은 치료를 받은 적</p>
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
      <button type="button" class="secondary small" onclick={() => (histRows = [...histRows, { date: '', treatment: treatment ?? 'eswt', part: parts[0] ?? null, billing: 'nonbenefit' }])}>이전 치료 더하기</button>
    {/if}
  </div>
</div>

<style>
  .block { display: grid; gap: 14px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 12px; }
  .parts { border: 0; padding: 0; margin: 0; display: flex; flex-wrap: wrap; gap: 6px; }
  .parts legend { font-size: 14px; font-weight: 500; color: var(--ink-soft); margin-bottom: 6px; }
  .chip { border: 1px solid var(--line); border-radius: 999px; padding: 4px 12px; font-size: 14px; cursor: pointer; background: var(--field); }
  .chip input { position: absolute; opacity: 0; pointer-events: none; }
  .chip.on { background: var(--policy-tint); border-color: var(--policy); color: var(--ink); }
  .chip:focus-within { outline: 2px solid var(--policy); outline-offset: 2px; }
  .cost, .billing, .sub { display: grid; gap: 8px; }
  .sub { border-top: 1px solid var(--line); padding-top: 12px; }
  .label { font-size: 14px; font-weight: 500; color: var(--ink-soft); }
  .radios { display: grid; gap: 4px; margin-top: 6px; }
  .radios.inline { display: flex; gap: 16px; flex-wrap: wrap; }
  .rows { width: 100%; border-collapse: collapse; font-size: 14px; }
  .rows th { text-align: left; font-weight: 500; color: var(--ink-soft); padding: 4px 6px; }
  .rows td { padding: 4px 6px; vertical-align: middle; }
  .rows td:last-child { width: 48px; }
  button.small { padding: 6px 12px; font-size: 14px; justify-self: start; }
  @media (max-width: 560px) {
    .rows thead { display: none; }
    .rows tr { display: grid; gap: 4px; padding: 8px 0; border-bottom: 1px solid var(--line); }
  }
</style>
