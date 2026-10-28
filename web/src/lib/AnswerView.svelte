<script>
  // 답변: 계산서(금액) + 3층. 문구·근거 요약은 서버(app/core.py answer_view)가 정한 그대로 그린다.
  import { won, shortName } from './api.js';

  // interactive: 직접 입력일 때만 true(예시 질문은 입력이 고정이라 버튼을 보이지 않아요).
  // onpick(code, value): 고르기형 되묻기에 답함 → 화면이 칸을 채우고 다시 계산. ongoto(code): 쓰기형 → 그 칸으로 이동.
  let { answer, meta, interactive = false, onpick = () => {}, ongoto = () => {} } = $props();

  const MARK = { policy_amount: '①', public_caution: '②', unknown: '③' };
  const b = $derived(answer.breakdown);

  // 고르기형 되묻기: 답변 자리에서 버튼으로 받아요. 나머지(날짜·금액·이전 치료·질환·부위·증권)는 '입력하러 가기'.
  const choices = $derived({
    ASK_CAUSE: Object.entries(meta.cause),
    ASK_VISIT_TYPE: [['outpatient', '통원'], ['inpatient', '입원']],
    ASK_BILLING_CATEGORY: [['nonbenefit', '비급여'], ['benefit', '급여']],
    ASK_SEVERITY: [['non_severe', '아니요 (비중증)'], ['severe', '예 (중증)']],
    ASK_FACILITY_TYPE: Object.entries(meta.facility).map(([k, v]) => [k, shortName(v)]),
    ASK_TREATMENT: Object.entries(meta.treatment).map(([k, v]) => [k, shortName(v)]),
  });

  // 증상 개선 확인(3대비급여 11회째부터): 계산에 넘길 칸이 약속에 없어서 금액은 그대로 두고 안내만 바꿔요(10/28 결정).
  let improvement = $state(null);
  $effect(() => {
    void answer; // 새 답변이 오면 지난 선택을 지워요
    improvement = null;
  });
  const IMPROVEMENT_TEXT = {
    yes: '확인받았다면 약관상 위 금액으로 이어서 보상받을 수 있어요. 청구할 때 병원 기록(진료기록·소견서)으로 개선이 확인되게 해 두세요.',
    no: '약관은 10회를 넘긴 뒤에는 증상이 나아진 것이 확인된 경우에만 10회 단위로 이어서 보상해요. 병원에 증상 개선 여부를 확인해 달라고 해 보세요. 확인되지 않으면 위 금액을 받지 못할 수 있어요.',
  };
</script>

<article class="answer">
  {#if answer.notice}
    <p class="note" class:warn={answer.held} class:info={!answer.held}>{answer.notice}</p>
  {/if}

  <section class="receipt" aria-label="예상 보험금">
    <p class="receipt-title">약관상 예상 보험금</p>
    {#if answer.amount_krw !== null && answer.amount_krw !== undefined}
      {#if b}
        <dl class="lines">
          <div><dt>낸 진료비</dt><dd>{won(b.cost_krw)}</dd></div>
          <div><dt>공제금액</dt><dd>− {won(b.deductible_krw)}</dd></div>
          {#if b.cap_cut_krw > 0}
            <div><dt>통원 한도를 넘은 금액</dt><dd>− {won(b.cap_cut_krw)}</dd></div>
          {/if}
        </dl>
      {/if}
      <p class="total"><span>예상 금액</span><strong>{won(answer.amount_krw)}</strong></p>
      {#if b?.coverage}<p class="hint">{b.coverage}</p>{/if}
    {:else}
      <p class="status">{answer.status_text}</p>
    {/if}
  </section>

  {#if answer.asks?.length}
    <section class="asks" aria-label="더 알려 주세요">
      <p class="asks-title">더 알려 주시면 정확히 계산해요</p>
      {#each answer.asks as a (a.code)}
        <div class="ask">
          <p>{a.text}</p>
          {#if a.code === 'ASK_IMPROVEMENT'}
            <div class="choices">
              <button type="button" class="choice" class:on={improvement === 'yes'} onclick={() => (improvement = 'yes')}>예, 확인받았어요</button>
              <button type="button" class="choice" class:on={improvement === 'no'} onclick={() => (improvement = 'no')}>아니요 / 모르겠어요</button>
            </div>
            {#if improvement}<p class="ask-result">{IMPROVEMENT_TEXT[improvement]}</p>{/if}
          {:else if interactive && choices[a.code]}
            <div class="choices">
              {#each choices[a.code] as [value, label] (value)}
                <button type="button" class="choice" onclick={() => onpick(a.code, value)}>{label}</button>
              {/each}
            </div>
          {:else if interactive}
            <button type="button" class="goto" onclick={() => ongoto(a.code)}>입력하러 가기</button>
          {/if}
        </div>
      {/each}
      {#if interactive}<p class="hint">고르면 바로 다시 계산해요. 직접 쓰는 칸은 왼쪽에 호박색으로 표시해 뒀어요.</p>{/if}
    </section>
  {:else if answer.ask_back_text}
    <p class="note warn">더 알려 주세요: {answer.ask_back_text}</p>
  {/if}

  {#each answer.layers as layer (layer.layer)}
    <section class="layer {layer.layer}">
      <h3><span class="mark" aria-hidden="true">{MARK[layer.layer]}</span>{layer.title}</h3>
      <p class="text">{layer.text}</p>
      {#each layer.citations as c, i (i)}
        <details class="cite">
          <summary>근거: {c.head}</summary>
          {#if c.full_text}
            {#if c.chunk_article}<p class="hint">{c.chunk_article}</p>{/if}
            <blockquote>{c.snippet}</blockquote>
            <details class="full">
              <summary>원문 전체 보기</summary>
              <pre>{c.full_text}</pre>
            </details>
          {:else}
            {#if c.quote}<blockquote>{c.quote}</blockquote>{/if}
            <p class="hint">이 문서의 원문 조각은 아직 없어요.</p>
          {/if}
        </details>
      {/each}
    </section>
  {/each}

  {#if answer.searched}
    <details class="searched">
      <summary>찾아본 자료 {answer.searched.titles.length}개</summary>
      {#if answer.searched.reference_date}
        <p class="hint">진료일 {answer.searched.reference_date} 기준으로 그날 적용되는 자료만 찾았어요.</p>
      {/if}
      <ul>
        {#each answer.searched.titles as t, i (i)}<li>{t}</li>{/each}
      </ul>
    </details>
  {/if}

  <p class="disclaimer">{answer.disclaimer}</p>
  {#if !answer.used_llm}
    <p class="hint">검색·LLM 답변이 꺼져 있어 규칙표 계산만으로 답했어요.</p>
  {/if}
</article>

<style>
  .answer { display: grid; gap: 14px; }

  /* 계산서: 이 화면에서 가장 눈에 띄는 한 곳 */
  .receipt {
    background: var(--paper);
    border: 1px solid var(--line);
    border-top: 4px solid var(--policy);
    border-radius: 4px;
    padding: 18px 20px 16px;
    font-variant-numeric: tabular-nums;
  }
  .receipt-title { font-size: 14px; color: var(--ink-soft); font-weight: 500; }
  .lines { margin: 12px 0 0; display: grid; gap: 4px; }
  .lines div { display: flex; justify-content: space-between; gap: 12px; }
  .lines dt { color: var(--ink-soft); }
  .lines dd { margin: 0; }
  .total {
    margin-top: 10px;
    padding-top: 10px;
    border-top: 1px dashed var(--line);
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
  }
  .total span { font-weight: 600; }
  .total strong { font-size: 36px; line-height: 1.1; font-weight: 700; color: var(--policy); letter-spacing: -0.01em; }
  .status { margin-top: 6px; font-size: 18px; font-weight: 600; }

  .asks { background: var(--caution-tint); border-radius: var(--radius-panel); padding: 14px 16px; display: grid; gap: 12px; }
  .asks-title { font-weight: 600; color: var(--caution); }
  .ask { display: grid; gap: 8px; }
  .ask + .ask { border-top: 1px solid color-mix(in srgb, var(--caution) 25%, transparent); padding-top: 12px; }
  .choices { display: flex; flex-wrap: wrap; gap: 6px; }
  .choice {
    background: var(--paper); border: 1px solid var(--caution); color: var(--ink);
    border-radius: 999px; padding: 6px 14px; font-size: 14px; font-weight: 500; cursor: pointer;
  }
  .choice:hover, .choice.on { background: var(--caution); color: var(--paper); }
  .goto {
    justify-self: start; background: none; border: 0; padding: 0; cursor: pointer;
    color: var(--caution); font-weight: 600; font-size: 14px; text-decoration: underline; text-underline-offset: 3px;
  }
  .ask-result { font-size: 14px; }

  .layer { border-left: 3px solid var(--line); padding: 2px 0 2px 14px; display: grid; gap: 8px; }
  .layer.policy_amount { border-color: var(--policy); }
  .layer.public_caution { border-color: var(--caution); }
  .layer.unknown { border-color: var(--unknown); }
  .layer h3 { font-size: 16px; font-weight: 600; display: flex; gap: 6px; align-items: baseline; }
  .layer.policy_amount .mark { color: var(--policy); }
  .layer.public_caution .mark { color: var(--caution); }
  .layer.unknown .mark { color: var(--unknown); }
  .text { white-space: pre-line; max-width: 68ch; }

  .cite { font-size: 14px; background: var(--field); border-radius: 6px; padding: 8px 10px; }
  .cite summary { color: var(--ink-soft); }
  .cite[open] { display: grid; gap: 6px; }
  blockquote { margin: 0; padding-left: 10px; border-left: 2px solid var(--line); color: var(--ink); }
  .full summary { font-size: 13px; }
  pre { white-space: pre-wrap; font-family: var(--font); font-size: 13px; max-height: 320px; overflow: auto; margin: 6px 0 0; }

  .searched { font-size: 14px; color: var(--ink-soft); }
  .searched ul { margin: 6px 0 0; padding-left: 18px; }
  .disclaimer { font-size: 13px; color: var(--ink-soft); }
</style>
