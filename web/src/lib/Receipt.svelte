<script>
  // 오른쪽 종이 영수증(시안 B-5). 입력하는 동안은 '진료비 영수증', 답이 오면 '보험금 계산 내역'이 돼요.
  // 금액·계산식·근거는 서버 답(breakdown, ① 층 citations) 그대로예요. 공제 줄에 특정 조항을 짐작해 붙이지 않고,
  // ① 근거 목록을 누르면 오른쪽 ① 근거의 원문으로 데려가요(oncite).
  import { won, shortName } from './api.js';

  // phase: draft | loading | done. visit: 지금까지 적은 진료 정보(진료일·치료·부위·진료비). version: 판 목록의 한 줄.
  let { phase = 'draft', visit = null, version = null, answer = null, meta, print = false, oncite = () => {} } = $props();

  const num = (n) => Number(n).toLocaleString('ko-KR');
  const b = $derived(answer?.breakdown ?? null);
  const st = $derived(answer?.amount_status ?? null);
  const computed = $derived(answer?.amount_krw !== null && answer?.amount_krw !== undefined);
  const askCodes = $derived((answer?.asks ?? []).map((q) => q.code));
  const cites = $derived(answer?.layers.find((l) => l.layer === 'policy_amount')?.citations ?? []);
  const treat = $derived(visit?.treatment ? shortName(meta.treatment[visit.treatment]) : '');
  const parts = $derived((visit?.parts ?? []).map((p) => shortName(meta.body_part[p])).join(', '));
  const where = (c) => [c.page_printed ? `인쇄 ${c.page_printed}쪽` : c.page_pdf ? `PDF ${c.page_pdf}쪽` : '', c.article].filter(Boolean).join(' · ');
  // 계산 내역은 한 줄씩 인쇄되듯 나타나요(영수증이 자리를 잡은 뒤)
  const at = (i) => (print ? `animation-delay:${300 + i * 120}ms` : undefined);
</script>

{#snippet muted(t)}<span class="muted">{t}</span>{/snippet}

<article class="paper" class:done={phase === 'done'}>
  {#if phase !== 'done'}
    <p class="p-mini">
      <span>{version ? `${version.version_label}판 · ${version.generation}세대` : '약관 미선택'}</span>
      <span>{phase === 'loading' ? '계산하는 중' : `낸 진료비 ${visit?.cost ? won(visit.cost) : '—'}`}</span>
    </p>
    <header class="pp-head">
      <small>실손Check</small>
      <h2>진료비 영수증</h2>
      {#if phase === 'loading'}<span class="p-tag busy">약관 확인 중</span>{/if}
    </header>
    <hr class="p-cut" />
    <div class="p-sec" data-sec="0">
      <dl class="p-rows">
        <div class="p-row"><dt>적용 약관</dt><dd>{#if version}{version.version_label}판 · {version.generation}세대{:else}{@render muted('고르는 중')}{/if}</dd></div>
      </dl>
    </div>
    <hr class="p-cut" />
    <div class="p-sec" data-sec="1">
      <dl class="p-rows">
        <div class="p-row"><dt>진료일</dt><dd>{#if visit?.visitDate}<span class="fig">{visit.visitDate}</span>{:else}{@render muted('모름')}{/if}</dd></div>
        <div class="p-row"><dt>받은 치료</dt><dd>{#if treat}{treat}{:else}{@render muted('모름')}{/if}</dd></div>
        <div class="p-row"><dt>치료 부위</dt><dd>{#if parts}{parts}{:else}{@render muted('모름')}{/if}</dd></div>
        <div class="p-row money"><dt>낸 진료비</dt><dd>{#if visit?.cost}<span class="fig">{num(visit.cost)}</span>원{:else}{@render muted('—')}{/if}</dd></div>
      </dl>
    </div>
    <hr class="p-cut" />
    <div class="p-sec">
      <dl class="p-rows">
        <div class="p-row money"><dt>공제금액</dt><dd>{#if phase === 'loading'}<span class="p-skel"></span>{:else}{@render muted('계산 전')}{/if}</dd></div>
        <div class="p-row"><dt>계산식</dt><dd>{#if phase === 'loading'}<span class="p-skel" style="width:120px"></span>{:else}{@render muted('계산 전')}{/if}</dd></div>
      </dl>
    </div>
  {:else if answer}
    <header class="pp-head">
      <small>실손Check</small>
      <h2>보험금 계산 내역</h2>
      <small>{version ? version.product_name : '적용할 약관 없음'}</small>
      {#if !computed}<span class="p-tag" class:hold={st === 'needs_input'} class:no={st !== 'needs_input'}>{st === 'needs_input' ? '계산 보류' : '계산하지 않음'}</span>{/if}
    </header>
    <hr class="p-cut" />
    <dl class="p-rows">
      {#if version}<div class="p-row" class:print style={at(0)}><dt>적용 약관</dt><dd>{version.version_label}판 · {version.generation}세대</dd></div>{/if}
      {#if b?.coverage}<div class="p-row" class:print style={at(0)}><dt>담보</dt><dd>{b.coverage}</dd></div>{/if}
      <div class="p-row" class:print style={at(0)}><dt>진료일</dt><dd>{#if visit?.visitDate}<span class="fig">{visit.visitDate}</span>{:else}{@render muted('모름')}{/if}</dd></div>
      <div class="p-row" class:print style={at(0)}><dt>받은 치료</dt><dd>{#if treat}{treat}{:else}{@render muted('모름')}{/if}</dd></div>
      <div class="p-row" class:print style={at(0)}><dt>치료 부위</dt><dd>{#if parts}{parts}{:else}{@render muted('모름')}{/if}</dd></div>
    </dl>
    <hr class="p-cut" />
    {#if computed && b}
      <dl class="p-rows">
        <div class="p-row money" class:print style={at(1)}><dt>낸 진료비</dt><dd><span class="fig">{num(b.cost_krw)}</span>원</dd></div>
        <div class="p-row money" class:print style={at(2)}><dt>공제금액</dt><dd><span class="fig">− {num(b.deductible_krw)}</span>원</dd></div>
        {#if b.cap_cut_krw > 0}<div class="p-row money" class:print style={at(3)}><dt>통원 한도 초과</dt><dd><span class="fig">− {num(b.cap_cut_krw)}</span>원</dd></div>{/if}
      </dl>
      <hr class="p-cut" />
      <div class="p-calc" class:print style={at(4)}>
        <b>계산식</b>
        <span class="p-formula">{b.formula}</span>
        <span class="p-note">계산 결과가 파란 카드의 예상 보험금이에요.</span>
      </div>
    {:else if computed}
      <p class="p-note">같은 날 받은 치료마다 공제를 따로 해서, 치료별 계산식은 오른쪽 ① 약관에 있어요.</p>
    {:else}
      <dl class="p-rows">
        <div class="p-row money" class:print style={at(1)}><dt>낸 진료비</dt><dd>{#if visit?.cost}<span class="fig">{num(visit.cost)}</span>원{:else if askCodes.includes('ASK_COST')}<span class="gap">빈칸</span>{:else}{@render muted('—')}{/if}</dd></div>
        <div class="p-row money" class:print style={at(2)}><dt>공제금액</dt><dd>{@render muted(st === 'needs_input' ? '계산 보류' : '계산하지 않음')}</dd></div>
      </dl>
      <p class="p-note" class:print style={at(3)}>{st === 'needs_input' ? `필요한 정보 ${askCodes.length}개가 비어 있어 계산하지 않았어요.` : '판정 이유는 ① 약관 근거에 있어요.'}</p>
    {/if}
    <hr class="p-cut" />
    <div class="p-calc" class:print style={at(5)}>
      <b>① 약관 근거</b>
      <ul class="p-cites">
        {#each cites as c, j (j)}
          <li><button type="button" onclick={() => oncite('policy_amount', j)}><span>{where(c) || c.title}</span><span>원문 ›</span></button></li>
        {:else}
          <li><button type="button" onclick={() => oncite('policy_amount', -1)}><span>근거 문서 없음 · ① 약관 설명 보기</span><span>›</span></button></li>
        {/each}
      </ul>
    </div>
    {#if computed && askCodes.length}<p class="p-note" class:print style="margin-top:10px;{at(6) ?? ''}">정보 {askCodes.length}개를 더 알려 주시면 다시 계산해요.</p>{/if}
  {/if}
</article>

<style>
  /* 실제 종이처럼: 좁은 미색, 아래 톱니, 점선, 오른쪽 정렬, 인쇄체 숫자 */
  .paper {
    --paper: #fdf9ee; --p-ink: #1d2128; --p-ink-2: #4b515b; --p-rule: #cfc8b6; --p-tint: #f4eddb;
    position: relative; width: 100%; max-width: 340px; margin: 0 auto 10px; background: var(--paper); color: var(--p-ink);
    padding: 22px 22px 24px; border-radius: 3px 3px 0 0; font-variant-numeric: tabular-nums;
    filter: drop-shadow(0 1px 1px rgba(14,26,43,0.12)) drop-shadow(0 8px 12px rgba(14,26,43,0.07));
  }
  .paper::after {
    content: ''; position: absolute; left: 0; right: 0; bottom: -9px; height: 10px;
    background: linear-gradient(-45deg, transparent 7px, var(--paper) 7px) 0 0 / 14px 10px repeat-x, linear-gradient(45deg, transparent 7px, var(--paper) 7px) 0 0 / 14px 10px repeat-x;
  }
  :global(.lift) > .paper { filter: drop-shadow(0 18px 24px rgba(14,26,43,0.2)); z-index: 5; }
  .pp-head { text-align: center; display: grid; gap: 2px; padding-bottom: 10px; }
  .pp-head small { font-size: 14px; color: var(--p-ink-2); font-weight: 600; }
  .pp-head h2 { font-size: 19px; font-weight: 800; letter-spacing: -0.02em; }
  .p-tag { justify-self: center; margin-top: 6px; font-size: 14px; font-weight: 700; padding: 1px 10px; border: 1.5px solid currentColor; border-radius: 4px; color: var(--p-ink-2); }
  .p-tag.busy { color: var(--brand-deep); } .p-tag.no { color: var(--unknown-deep); } .p-tag.hold { color: var(--caution-deep); }
  .p-cut { border: 0; border-top: 2px dotted var(--p-rule); margin: 10px 0; }
  .p-sec { border-radius: 4px; margin: 0 -8px; padding: 2px 8px; transition: background-color 500ms; }
  :global(.p-sec.flash) { background: var(--brand-soft); }
  .p-rows { margin: 0; display: grid; gap: 6px; }
  .p-row { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; font-size: 15px; }
  .p-row dt { color: var(--p-ink-2); flex: none; }
  .p-row dd { margin: 0; text-align: right; font-weight: 600; }
  .p-row.money dt { color: var(--p-ink); font-weight: 700; }
  .fig { font-family: var(--mono); font-weight: 500; letter-spacing: -0.01em; white-space: nowrap; }
  .muted { color: #6b6455; font-weight: 500; }
  .gap { color: var(--caution-deep); font-weight: 700; }
  .p-calc { display: grid; gap: 6px; }
  .p-calc b { font-size: 14px; font-weight: 800; }
  .p-formula { font-family: var(--mono); font-size: 14px; background: var(--p-tint); padding: 8px 10px; border-radius: 3px; }
  .p-note { font-size: 14px; color: var(--p-ink-2); line-height: 1.55; }
  .p-rows + .p-note { margin-top: 8px; }
  .p-cites { list-style: none; margin: 2px 0 0; padding: 0; display: grid; gap: 2px; }
  .p-cites button { width: 100%; text-align: left; border: 0; background: none; padding: 6px 0; cursor: pointer; font-size: 14px; line-height: 1.5; color: var(--brand-deep); font-weight: 650; display: flex; justify-content: space-between; gap: 10px; }
  .p-cites button:hover span:first-child { text-decoration: underline; text-underline-offset: 3px; }
  .p-cites button span:last-child { flex: none; color: var(--p-ink-2); }
  .p-skel { display: inline-block; height: 1em; width: 84px; border-radius: 3px; background: #ece5d3; vertical-align: middle; animation: pulse 1.1s ease-in-out infinite; }
  @keyframes pulse { 50% { opacity: 0.45; } }
  .print { animation: print 360ms var(--ease) both; }
  @keyframes print { from { opacity: 0; clip-path: inset(0 0 100% 0); transform: translateY(-5px); } to { opacity: 1; clip-path: inset(0 0 0 0); transform: none; } }
  .p-mini { display: none; }

  /* 좁은 화면 입력 중: 영수증은 아래 고정 막대의 한 줄 */
  @media (max-width: 899px) {
    :global(.app[data-view='form']) .paper { background: none; filter: none; padding: 0; margin: 0; max-width: none; }
    :global(.app[data-view='form']) .paper::after, :global(.app[data-view='form']) .paper > :not(.p-mini) { display: none; }
    :global(.app[data-view='form']) .p-mini { display: flex; justify-content: space-between; gap: 10px; font-size: 15px; font-weight: 700; }
    :global(.app[data-view='form']) .p-mini span:first-child { color: var(--ink-3); font-weight: 600; }
  }
</style>
