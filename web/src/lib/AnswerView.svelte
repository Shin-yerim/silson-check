<script>
  // 답변: 계산서(금액) + 3층. 문구·근거 요약은 서버(app/core.py answer_view)가 정한 그대로 그린다.
  import { won } from './api.js';

  let { answer } = $props();

  const MARK = { policy_amount: '①', public_caution: '②', unknown: '③' };
  const b = $derived(answer.breakdown);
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

  {#if answer.ask_back_text}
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
