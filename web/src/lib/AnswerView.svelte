<script>
  // 결과 자리(시안 B-5): 결론(파란 카드) → 되묻기 → 근거와 주의할 점(3층). 계산 과정은 왼쪽 영수증(Receipt)이 맡아요.
  // 문구·근거 요약은 서버(app/core.py answer_view)가 정한 그대로 그린다. 금액을 화면에서 만들지 않아요.
  import { onMount, tick } from 'svelte';
  import { fieldStep } from './fieldFocus.js';
  import { won, shortName } from './api.js';
  import { layerBlocks } from './layerLines.js';

  // interactive: 직접 입력일 때만 결과에서 값을 골라 바로 재계산해요.
  // 입력란 이동은 예시 질문에서도 허용해요. App이 예시 값을 입력 양식으로 옮겨요.
  // onpick(code, value): 고르기형 되묻기에 답함 → 화면이 칸을 채우고 다시 계산. ongoto(code): 쓰기형 → 그 칸으로 이동.
  // animate: 영수증이 옮겨 간 뒤 결론이 한 번 나타나요.
  let { answer, meta, interactive = false, animate = false, onpick = () => {}, ongoto = () => {} } = $props();

  const MARK = { policy_amount: '①', public_caution: '②', unknown: '③' };
  const b = $derived(answer.breakdown ?? null);
  const ok = $derived(answer.amount_krw !== null && answer.amount_krw !== undefined);
  const tone = $derived(ok ? '' : answer.amount_status === 'needs_input' ? 'needinfo' : 'muted');
  const layerDesc = (k) => (meta.answer_layer?.[k] ?? '').split(': ')[1] ?? '';
  // 진료비가 받는 몫 + 공제 + 한도 초과로 정확히 나뉠 때만 막대를 그려요
  const split = $derived(ok && b && b.amount_krw + b.deductible_krw + b.cap_cut_krw === b.cost_krw);
  const share = $derived(split ? Math.round((b.amount_krw / b.cost_krw) * 100) : 0);

  // 고르기형 되묻기: 결과 자리에서 버튼으로 받아요. 나머지(날짜·금액·이전 치료·질환·부위·증권)는 '입력하러 가기'.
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
  let opened = $state({}); // 펼친 원문(근거 id → true)
  $effect(() => {
    void answer; // 새 답변이 오면 지난 선택을 지워요
    improvement = null;
    opened = {};
  });
  const IMPROVEMENT_TEXT = {
    yes: '확인받았다면 약관상 위 금액으로 이어서 보상받을 수 있어요. 청구할 때 병원 기록(진료기록·소견서)으로 개선이 확인되게 해 두세요.',
    no: '약관은 10회를 넘긴 뒤에는 증상이 나아진 것이 확인된 경우에만 10회 단위로 이어서 보상해요. 병원에 증상 개선 여부를 확인해 달라고 해 보세요. 확인되지 않으면 위 금액을 받지 못할 수 있어요.',
  };

  const reduced = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  let root = $state(null);
  let verdictEl = $state(null);
  let grow = $state(false);
  let lit = $state('');

  onMount(() => {
    verdictEl?.focus({ preventScroll: true });
    const t = setTimeout(() => (grow = true), reduced() ? 0 : animate ? 900 : 300);
    return () => clearTimeout(t);
  });

  // 원문에서 핵심 문장을 찾아 [앞, 찾은 곳, 뒤]로. 띄어쓰기가 달라도 찾도록 공백을 느슨하게 맞춰요.
  function marked(full, quote) {
    if (!quote) return [full, '', ''];
    const words = quote.trim().split(/\s+/).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
    const m = words.length ? full.match(new RegExp(words.join('\\s*'), 'u')) : null;
    return m ? [full.slice(0, m.index), m[0], full.slice(m.index + m[0].length)] : [full, '', ''];
  }

  async function toggle(id) {
    opened = { ...opened, [id]: !opened[id] };
    if (!opened[id]) return;
    await tick();
    setTimeout(() => root?.querySelector(`#f-${id} mark`)?.scrollIntoView({ block: 'nearest', behavior: reduced() ? 'auto' : 'smooth' }), 380);
  }

  // 영수증의 '원문 ›': 그 근거로 데려가 원문을 펼쳐요. j < 0이면 층 머리로.
  export async function openCite(layer, j) {
    const id = `${layer}-${j}`;
    const el = root?.querySelector(j < 0 ? `#L-${layer}` : `#cite-${id}`);
    if (!el) return;
    el.scrollIntoView({ behavior: reduced() ? 'auto' : 'smooth', block: j < 0 ? 'start' : 'center' });
    if (j < 0) return;
    lit = id;
    setTimeout(() => (lit = ''), 1400);
    if (!opened[id]) toggle(id);
  }
</script>

<div class="result" class:in={animate} bind:this={root}>
  <section class="verdict {tone}" tabindex="-1" aria-label="예상 보험금" bind:this={verdictEl}>
    <div class="v-top">
      <p class="v-label">약관상 예상 보험금</p>
      {#if ok}<span class="v-chip">{answer.status_text}{answer.asks?.length ? ` · 확인할 정보 ${answer.asks.length}개` : ''}</span>{/if}
    </div>
    {#if ok}
      <p class="v-num num">{won(answer.amount_krw)}</p>
    {:else}
      <p class="v-status">{answer.status_text}</p>
    {/if}
    <p class="v-guide">{ok ? answer.disclaimer : answer.amount_status === 'needs_input' ? '아래 질문에 답하면 금액을 계산할 수 있어요.' : '이유와 약관 조항은 계산 내역과 아래 ①에서 확인할 수 있어요.'}</p>
    {#if split}
      <div class="track" role="img" aria-label="낸 진료비 가운데 받는 몫 {share}%, 공제{b.cap_cut_krw ? '·한도 초과' : ''} {100 - share}%">
        <i class="get" style="width:{grow ? (b.amount_krw / b.cost_krw) * 100 : 0}%"></i>
        <i class="cut" style="width:{grow ? ((b.deductible_krw + b.cap_cut_krw) / b.cost_krw) * 100 : 0}%"></i>
      </div>
      <div class="legend">
        <span><i class="sw" style="background:#fff"></i>낸 진료비 중 받는 몫 {share}%</span>
        <span><i class="sw" style="background:rgba(255,255,255,0.45)"></i>공제{b.cap_cut_krw ? '·한도 초과' : ''} {100 - share}%</span>
      </div>
    {/if}
  </section>

  {#if answer.notice}<p class="note">{answer.notice}</p>{/if}

  {#if answer.asks?.length}
    <section class="asks" aria-labelledby="h-asks">
      <h2 id="h-asks">{ok ? '알려 주시면 더 정확해져요' : '이것만 알려 주세요'}</h2>
      {#each answer.asks as a (a.code)}
        <div class="ask" data-ask-code={a.code}>
          {#if fieldStep(a.code) !== null}
            <button type="button" class="ask-question" onclick={() => ongoto(a.code)}>{a.text}</button>
          {:else}<p>{a.text}</p>{/if}
          {#if a.code === 'ASK_IMPROVEMENT'}
            <div class="pills">
              <button type="button" class="pill" aria-pressed={improvement === 'yes'} onclick={() => (improvement = 'yes')}>예, 확인받았어요</button>
              <button type="button" class="pill" aria-pressed={improvement === 'no'} onclick={() => (improvement = 'no')}>아니요 / 모르겠어요</button>
            </div>
            {#if improvement}<p class="ask-result">{IMPROVEMENT_TEXT[improvement]}</p>{/if}
          {:else if interactive && choices[a.code]}
            <div class="pills">
              {#each choices[a.code] as [value, label] (value)}
                <button type="button" class="pill" onclick={() => onpick(a.code, value)}>{label}</button>
              {/each}
            </div>
          {/if}
          {#if fieldStep(a.code) !== null}
            <button type="button" class="go" onclick={() => ongoto(a.code)}>입력하러 가기 <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg></button>
          {/if}
        </div>
      {/each}
      {#if interactive}<p class="r-foot">고르면 바로 다시 계산해요. 직접 적는 칸은 입력 화면에 '답변에 필요해요'로 표시했어요.</p>{/if}
      {#if !interactive}<p class="r-foot">질문을 누르면 예시의 입력값을 가져와 직접 보완할 수 있어요.</p>{/if}
    </section>
  {:else if answer.ask_back_text}
    <p class="note">더 알려 주세요: {answer.ask_back_text}</p>
  {/if}

  <section class="evidence" aria-labelledby="h-ev">
    <div class="e-head"><h2 id="h-ev">근거와 주의할 점</h2></div>
    {#each answer.layers as l (l.layer)}
      <section class="layer {l.layer}" id="L-{l.layer}" aria-labelledby="h-{l.layer}">
        <div class="l-head"><span class="m" aria-hidden="true">{MARK[l.layer]}</span><h3 id="h-{l.layer}">{l.title}</h3><span>{layerDesc(l.layer)}</span></div>
        <!-- 본문: 서버 줄('
')을 묶음으로. 이름표·본문은 서버 문장을 그대로 나눈 것이라 이어 붙이면 원문과 같아요 -->
        <div class="l-text">
          <!-- ①은 아래 근거 원문 박스와 겹치는 단순 출처 안내 문장('이 내용은 약관 제3조…에서 규정하고 있습니다')만 숨겨요 -->
          {#each layerBlocks(l.text, { dropSourceNotes: l.layer === 'policy_amount' }).filter((b) => b.lines.some((x) => !x.hidden)) as blk, bi (bi)}
            <div class="blk {blk.kind}">
              {#each blk.lines.filter((x) => !x.hidden) as ln, li (li)}
                <p class="ln {ln.kind}">{#if ln.label}<b class="lb">{ln.label}</b>{/if}<span class="bd">{ln.body}</span></p>
              {/each}
            </div>
          {/each}
        </div>
        {#if l.citations.length}
          <ul class="cites" aria-label="{l.title} 근거">
            {#each l.citations as c, j (j)}
              {@const id = `${l.layer}-${j}`}
              <li class="cite" class:hl={lit === id} id="cite-{id}">
                {#if c.snippet || c.quote}<blockquote class="q"><span>{c.snippet || c.quote}</span></blockquote>{/if}
                <div class="srcs">
                  <span>{c.title}</span>
                  {#if c.page_printed}<span>인쇄 {c.page_printed}쪽</span>{:else if c.page_pdf}<span>PDF {c.page_pdf}쪽</span>{/if}
                  {#if c.article}<span>{c.article}</span>{/if}
                </div>
                {#if c.full_text}
                  {@const [pre, hit, post] = marked(c.full_text, c.quote || c.snippet)}
                  <button type="button" class="toggle" aria-expanded={!!opened[id]} aria-controls="f-{id}" onclick={() => toggle(id)}>
                    <span>{opened[id] ? '원문 접기' : '원문 펼치기'}</span>
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>
                  </button>
                  <div class="fold" class:open={opened[id]} id="f-{id}">
                    <div>
                      {#if c.chunk_article}<p class="r-foot" style="margin-top:4px">{c.chunk_article}</p>{/if}
                      <pre>{pre}{#if hit}<mark>{hit}</mark>{/if}{post}</pre>
                    </div>
                  </div>
                {:else}
                  <p class="r-foot">이 문서의 원문 조각은 아직 없어요.</p>
                {/if}
              </li>
            {/each}
          </ul>
        {/if}
      </section>
    {/each}
  </section>

  {#if answer.searched}
    <details class="searched">
      <summary>찾아본 자료 {answer.searched.titles.length}개</summary>
      {#if answer.searched.reference_date}
        <p>진료일 {answer.searched.reference_date} 기준으로 그날 적용되는 자료만 찾았어요.</p>
      {/if}
      <ul>
        {#each answer.searched.titles as t, i (i)}<li>{t}</li>{/each}
      </ul>
    </details>
  {/if}

  <p class="r-foot">{ok ? '' : `${answer.disclaimer} `}{answer.used_llm ? '' : '검색·LLM 답변이 꺼져 있어 규칙표 계산만으로 답했어요.'}</p>
</div>

<style>
  .result { display: grid; gap: 22px; }
  .result.in { animation: rise 460ms var(--ease) 420ms both; }
  @keyframes rise { from { opacity: 0; transform: translateY(16px); } to { opacity: 1; transform: none; } }

  /* 결론: 이 화면에서 그라데이션은 여기 한 곳 */
  .verdict {
    border-radius: 24px; padding: 30px 32px; color: #fff; position: relative; overflow: hidden;
    background: radial-gradient(120% 140% at 100% 0%, #2fc6a6 0%, transparent 46%), linear-gradient(135deg, #1546c9 0%, #1f5eff 55%, #2a8bf2 100%);
  }
  .verdict:focus { outline: none; }
  .verdict.muted { background: #47566c; }
  .verdict.needinfo { background: #9a5600; }
  .v-top { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
  .v-label { font-size: 16px; font-weight: 700; opacity: 0.92; }
  .v-chip { flex: none; font-size: 14px; font-weight: 700; padding: 5px 12px; border-radius: 999px; background: rgba(255,255,255,0.18); }
  .v-num { font-size: 56px; font-weight: 850; letter-spacing: -0.045em; line-height: 1.1; margin-top: 6px; }
  .v-status { font-size: 32px; font-weight: 800; letter-spacing: -0.035em; line-height: 1.3; margin-top: 8px; }
  .v-guide { font-size: 16px; margin-top: 10px; opacity: 0.94; max-width: 36em; }
  .track { display: flex; height: 14px; border-radius: 999px; overflow: hidden; background: rgba(255,255,255,0.18); margin-top: 22px; }
  .track i { display: block; height: 100%; transition: width 800ms var(--ease); }
  .track .get { background: #fff; }
  .track .cut { background: repeating-linear-gradient(45deg, rgba(255,255,255,0.45) 0 6px, rgba(255,255,255,0.18) 6px 12px); }
  .legend { display: flex; flex-wrap: wrap; gap: 6px 20px; margin-top: 10px; font-size: 15px; font-weight: 600; }
  .legend span { display: inline-flex; gap: 8px; align-items: center; opacity: 0.92; }
  .sw { width: 10px; height: 10px; border-radius: 3px; display: inline-block; }

  .asks { background: var(--caution-soft); border-radius: var(--r-panel); padding: 22px 24px; display: grid; gap: 14px; }
  .asks h2 { font-size: 20px; font-weight: 800; letter-spacing: -0.03em; color: var(--caution-deep); }
  .ask { display: grid; gap: 10px; padding-top: 14px; border-top: 1px solid #f0d9b1; }
  .ask-question { border: 0; padding: 4px 0; background: none; text-align: left; font: inherit; cursor: pointer; text-decoration: underline; text-underline-offset: 4px; text-decoration-color: var(--caution-deep); }
  .ask-question:hover { color: var(--caution-deep); }
  .ask > p, .ask-question { font-weight: 650; color: var(--ink); }
  .ask .pill { background: var(--surface); }
  .ask-result { font-size: 16px; }
  .go { justify-self: start; border: 0; background: var(--surface); border-radius: 999px; padding: 9px 16px; font-weight: 800; color: var(--caution-deep); cursor: pointer; display: inline-flex; gap: 6px; align-items: center; transition: transform 120ms; }
  .go:hover { transform: translateX(2px); }

  .evidence { background: var(--surface); border-radius: var(--r-panel); overflow: hidden; }
  .e-head { padding: 22px 28px 0; }
  .e-head h2 { font-size: 20px; font-weight: 800; letter-spacing: -0.03em; }
  .layer { padding: 22px 28px 26px; display: grid; gap: 12px; scroll-margin-top: 24px; }
  .layer + .layer { border-top: 1px solid var(--line); }
  .layer.public_caution { background: color-mix(in srgb, var(--caution-soft) 50%, var(--surface)); }
  .l-head { display: flex; gap: 10px; align-items: baseline; flex-wrap: wrap; }
  .l-head .m { font-size: 20px; font-weight: 800; color: var(--c); }
  .l-head h3 { font-size: 20px; font-weight: 800; letter-spacing: -0.03em; color: var(--deep); }
  .l-head span { font-size: 15px; color: var(--ink-3); }
  .policy_amount { --c: var(--policy); --deep: var(--policy-deep); }
  .public_caution { --c: var(--caution); --deep: var(--caution-deep); }
  .unknown { --c: var(--unknown); --deep: var(--unknown-deep); }
  /* 층 본문: 묶음 사이 14px, 묶음 안 줄 사이 6px. 이름표는 서버 머리말 그대로 */
  .l-text { display: grid; gap: 14px; font-size: 17px; line-height: 1.7; }
  .blk { display: grid; gap: 6px; }
  .ln { margin: 0; white-space: pre-line; }
  .ln.blank { display: none; }
  .lb { font-weight: 800; color: var(--deep); }
  /* 소제목처럼 이름표를 위에 두는 줄 */
  .ln:is(.excluded, .formula, .counter, .basis, .finding, .codebook, .rule, .quote) .lb { display: block; font-size: 15px; margin-bottom: 2px; }
  .ln.lead .bd { font-size: 18px; font-weight: 800; letter-spacing: -0.02em; }
  .ln.excluded .bd { font-weight: 700; }
  .ln.conditional { font-weight: 700; color: var(--deep); }
  /* 계산식: 영수증과 같은 인쇄체·미색 바탕 */
  .ln.formula .bd { display: inline-block; font-family: var(--mono); font-size: 15px; background: #f4eddb; color: #1d2128; padding: 4px 10px; border-radius: 3px; }
  /* 적용 진료일·횟수 산정 기간·출처: 조금 작게 */
  .ln:is(.context, .period, .source) { font-size: 15px; color: var(--ink-2); }
  .ln:is(.context, .period, .source) .lb { color: var(--ink); font-weight: 700; }
  /* 공식 근거 원문·일반 기준: 원문 인용이라 들여쓰기와 연한 글자 */
  .ln:is(.quote, .rule) .bd { display: block; padding-left: 12px; border-left: 2px solid var(--line-2); color: var(--ink-2); font-size: 16px; }
  /* 확인 질문: 층 색의 얇은 막대 */
  .ln.question { font-weight: 650; padding-left: 10px; border-left: 3px solid var(--c); }
  /* 근거 묶음 사이에만 얇은 구분선 */
  .blk + .blk.source { padding-top: 14px; border-top: 1px solid var(--line); }
  .cites { list-style: none; margin: 4px 0 0; padding: 0; display: grid; gap: 10px; }
  .cite { border-radius: 14px; padding: 16px 18px; background: var(--soft); display: grid; gap: 8px; scroll-margin-top: 80px; transition: box-shadow 300ms; }
  .layer.public_caution .cite { background: var(--surface); }
  .cite.hl { box-shadow: 0 0 0 3px color-mix(in srgb, var(--brand) 35%, transparent); }
  .q { margin: 0; font-size: 16.5px; line-height: 1.7; }
  .q span { background: linear-gradient(transparent 60%, var(--mark) 60%); }
  .srcs { display: flex; flex-wrap: wrap; gap: 6px; }
  .srcs span { background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 2px 10px; font-size: 14px; font-weight: 600; color: var(--ink-2); }
  .layer.public_caution .srcs span { background: var(--soft); }
  .toggle { justify-self: start; border: 0; background: none; padding: 0; font-weight: 800; font-size: 15px; color: var(--deep); cursor: pointer; display: inline-flex; gap: 6px; align-items: center; }
  .toggle svg { transition: transform 240ms var(--ease); }
  .toggle[aria-expanded='true'] svg { transform: rotate(180deg); }
  .fold { display: grid; grid-template-rows: 0fr; transition: grid-template-rows 360ms var(--ease); }
  .fold.open { grid-template-rows: 1fr; }
  .fold > div { overflow: hidden; }
  .fold pre { white-space: pre-wrap; font-family: var(--font); font-size: 15.5px; line-height: 1.8; color: var(--ink-2); margin: 4px 0 0; padding: 16px 18px; background: var(--surface); border-radius: 12px; max-height: 360px; overflow: auto; }
  mark { background: var(--mark); color: var(--ink); border-radius: 3px; padding: 1px 2px; }
  .searched { font-size: 14px; color: var(--ink-3); }
  .searched[open] { display: grid; gap: 6px; }
  .searched ul { margin: 0; padding-left: 18px; }
  .r-foot { font-size: 14px; color: var(--ink-3); line-height: 1.6; }

  /* 1200 이하: 결론 → 계산 내역(영수증) → 되묻기 → 근거 순서. 화면(App)이 이 순서를 grid order로 맞춰요. */
  @media (max-width: 1199px) {
    .result { display: contents; }
    .verdict { order: 0; } .note, .asks { order: 2; } .evidence { order: 3; } .searched, .r-foot { order: 4; }
  }
  @media (max-width: 640px) {
    .verdict { padding: 24px 22px; border-radius: 20px; }
    .v-num { font-size: 44px; }
    .v-status { font-size: 26px; }
    .layer, .e-head { padding-left: 18px; padding-right: 18px; }
  }
</style>
