<script>
  // 실손Check 화면(시안 B-5 Refined).
  // 왼쪽 세로 단계 | 가운데 지금 할 입력(한 번에 한 단계) | 오른쪽 진료비 영수증.
  // 계산하면 영수증이 가운데로 옮겨 가 계산 내역이 되고, 오른쪽 넓은 자리에 결론과 근거가 열려요.
  // 되묻기는 결과 자리에서 바로 답해 다시 계산하거나(askPatch.js inline), 입력 단계의 그 칸으로 가서 고쳐요(goto).
  import { onMount, tick } from 'svelte';
  import { fieldStep } from './lib/fieldFocus.js';
  import { applyPatch } from './lib/askPatch.js';
  import { api, won } from './lib/api.js';
  import CertificateForm from './lib/CertificateForm.svelte';
  import VisitForm from './lib/VisitForm.svelte';
  import AgentPanel from './lib/AgentPanel.svelte';
  import AnswerView from './lib/AnswerView.svelte';
  import Receipt from './lib/Receipt.svelte';
  import buddy from './assets/receipt-buddy.svg';

  // 개발 모드(주소 끝에 ?dev): 검색·LLM 끄기 같은 개발용 설정을 보여요. 예시 질문(팀 정답 30문항)은 main처럼 일반 화면에도 있어요.
  const devMode = new URLSearchParams(window.location.search).has('dev');

  let meta = $state(null);
  let versions = $state([]);
  let examples = $state([]);
  let loadError = $state('');

  let mode = $state('direct');
  let exampleId = $state('');
  let certInfo = $state(null);
  let reloadKey = $state(0);
  let agentRun = $state(null);
  let visitForm = $state(null);
  let certForm = $state(null);
  let answerView = $state(null);
  let draft = $state(null);
  // 예시를 직접 입력으로 옮겼을 때: 예시 원본과, 옮긴 직후 양식 값(양식이 다루지 않는 칸을 지키려고 비교해요)
  let sourceInput = $state(null);
  let sourceForm = $state(null);
  let importedFrom = $state('');
  // 예시 질문을 결과 자리에서 고쳐 다시 계산한 사본. 사용자의 직접 입력 칸은 건드리지 않아요.
  let exampleWorking = $state(null);
  let lastInput = $state(null); // 지금 답변을 만든 입력(결과 카드가 처음 보여 줄 값)
  let askValues = $state(null); // 결과 카드에 적은 값. 입력 단계를 다녀와도 남아요
  let recalcError = $state('');
  let importConfirm = $state(null); // 예시를 입력 칸에 옮기기 전 덮어쓰기 확인({code, patch})

  let step = $state(0); // 0 보험증권 · 1 진료 정보 · 2 질문
  let view = $state('form'); // form | result
  let panelEl = $state(null);
  let flipped = $state(false); // 이번 결과가 영수증 이동과 함께 열렸는지
  let paperEl = $state(null);
  let stepsEl = $state(null);
  let fillY = $state(0);
  let fillX = $state(0);
  let live = $state('');

  let useLlm = $state(true);
  let busy = $state(false);
  let answer = $state(null);
  let answerError = $state(''); // 입력 확인 오류(버튼 옆)
  let serverError = $state(''); // 계산 요청 실패(버튼 옆)

  const example = $derived(examples.find((x) => x.item_id === exampleId));
  const version = $derived(certInfo?.version ?? null);
  const pick = $derived(version?.pick ?? null);
  const generation = $derived(version?.generation ?? null);
  // 답변이 되물은 코드. 직접 입력일 때 입력 칸에 표시를 해요.
  const needs = $derived(mode === 'direct' ? (answer?.asks ?? []).map((a) => a.code) : []);
  const pickedVersion = $derived(versions.find((v) => pick?.status === 'ok' && v.doc_id === pick.doc_id));

  const exampleInput = $derived(exampleWorking ?? example?.input ?? null);
  // 결과 위에 붙이는 출처 안내: 예시(합성 입력)와 사용자가 적은 값을 섞어 보이지 않게 해요.
  const source = $derived(
    mode === 'example' && example
      ? `예시 ${example.item_id}의 합성 입력으로 계산했어요${exampleWorking ? '(결과 화면에서 고친 값 반영)' : ''}. 직접 입력 칸은 그대로예요.`
      : importedFrom
        ? `예시 ${importedFrom}의 입력을 가져와 고친 값으로 계산했어요.`
        : '',
  );

  // 영수증에 적을 값: 직접 입력은 지금 칸의 값, 예시 질문은 그 예시의 입력(결과에서 고쳤으면 그 사본)
  const receiptVisit = $derived(
    mode === 'example'
      ? (() => {
          const v = exampleInput?.visit ?? {};
          return { visitDate: v.visit_date, treatment: v.treatment, parts: v.body_parts ?? [], cost: v.cost_krw, question: example?.question ?? '' };
        })()
      : draft,
  );
  const receiptVersion = $derived(
    view === 'result' && answer
      ? (versions.find((v) => v.doc_id === answer.doc_id) ?? null)
      : mode === 'direct'
        ? (pickedVersion ?? null)
        : (versions.find((v) => v.product_name === example?.input?.certificate?.product_name) ?? null),
  );

  // 왼쪽 단계: 끝났는지와 한 줄 설명
  const done = $derived([
    mode === 'example' ? !!example : !!pickedVersion,
    !!receiptVisit?.treatment && !!receiptVisit?.cost,
    !!receiptVisit?.question?.trim(),
    view === 'result' && !!answer,
  ]);
  const now = $derived(view === 'result' || busy ? 3 : mode === 'example' ? 0 : step);
  const subs = $derived([
    pickedVersion && mode === 'direct' ? `${pickedVersion.version_label}판 · ${pickedVersion.generation}세대` : mode === 'example' ? '예시 질문' : '증권이나 상품명',
    done[1] ? '입력함' : '치료와 진료비',
    done[2] ? '적었어요' : '궁금한 점 한두 줄',
    busy ? '계산 중' : answer ? '확인하기' : '계산하면 열려요',
  ]);
  const STEP_NAMES = ['보험증권', '진료 정보', '질문', '결과'];
  const HEADS = [
    ['어떤 실손에 가입하셨나요?', '증권의 상품명 끝 판 표시로 약관을 골라요. 몇 세대인지 몰라도 돼요.'],
    ['어떤 치료를 받으셨나요?', '아는 만큼만 알려 주세요. 계산에 꼭 필요한 것만 다시 물어봐요.'],
    ['무엇이 가장 궁금하세요?', '상황을 편하게 적어 주세요. 답변이 이 질문에 맞춰 정리돼요.'],
  ];

  const reduced = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const wide = () => window.innerWidth >= 1200;

  // 진행선: 지금 단계의 점까지 차올라요(가로 막대에서는 폭으로)
  function measureFill() {
    const dots = stepsEl ? [...stepsEl.querySelectorAll('.s-dot')] : [];
    if (dots.length < 4) return;
    const top = dots[0].getBoundingClientRect(), cur = dots[now].getBoundingClientRect();
    fillY = Math.max(0, cur.top - top.top);
    fillX = Math.max(0, cur.left - top.left);
  }
  $effect(() => {
    void now; void subs; void view;
    tick().then(measureFill);
  });

  onMount(async () => {
    try {
      const [m, v, e] = await Promise.all([api.meta(), api.versions(), api.examples()]);
      meta = m;
      versions = v;
      examples = e;
      useLlm = m.llm_available;
      exampleId = e[0]?.item_id ?? '';
    } catch (err) {
      loadError = err.message;
    }
  });

  // 판을 못 고른 이유(되묻기·범위 밖)를 사람 말로
  function pickMessage(p) {
    if (!p || p.status === 'ok') return '';
    if (p.status === 'ask') return '상품명 끝의 (26.02) 같은 판 표시나 가입일을 알려 주시면 약관을 골라요.';
    if (p.status === 'not_found') return '지금은 KB손해보험 실손만 다뤄요.';
    if (p.reason === 'OOS_GENERATION') return '1~3세대 실손은 실손Check가 다루지 않아요(4세대 2021.7 이후 판부터).';
    return '이 판은 실손Check가 다루지 않아요.';
  }

  async function onAgentDone(run) {
    agentRun = run;
    versions = await api.versions();
    reloadKey += 1; // 판 목록에 새 판이 들어왔으니 증권 판을 다시 고른다
  }

  // 단계 바꾸기. 지금 단계에 해당하는 영수증 칸이 잠깐 밝아져요(단계와 영수증이 같은 것을 가리킨다는 표시).
  async function goStep(n, animate = true) {
    const dir = n > step ? 'in-r' : n < step ? 'in-l' : '';
    step = n;
    await tick();
    if (panelEl) {
      panelEl.classList.remove('in-r', 'in-l');
      if (dir && animate && !reduced()) {
        void panelEl.offsetWidth;
        panelEl.classList.add(dir);
      }
    }
    const sec = paperEl?.querySelector(`[data-sec="${n}"]`);
    if (sec && animate) {
      sec.classList.remove('flash');
      void sec.offsetWidth;
      sec.classList.add('flash');
      setTimeout(() => sec.classList.remove('flash'), 700);
    }
  }

  // 영수증이 오른쪽 → 가운데로(결과), 가운데 → 오른쪽으로(입력) 옮겨 가요. 넓은 화면에서만.
  async function setView(next, animate = true) {
    const first = paperEl?.getBoundingClientRect();
    view = next;
    await tick();
    if (!animate || reduced() || !wide() || !paperEl || !first) return false;
    const last = paperEl.getBoundingClientRect();
    const dx = first.left - last.left, dy = first.top - last.top;
    if (Math.abs(dx) + Math.abs(dy) < 2) return false;
    paperEl.classList.add('lift');
    paperEl.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'none' }], { duration: 620, easing: 'cubic-bezier(0.22, 0.8, 0.24, 1)' }).onfinish = () =>
      paperEl?.classList.remove('lift');
    return true;
  }

  async function backToForm(n) {
    await setView('form');
    await goStep(n, false);
    window.scrollTo({ top: 0, behavior: reduced() ? 'auto' : 'smooth' });
  }

  function onRail(n) {
    if (n === 3) {
      if (answer && view === 'form') showResult(false);
      return;
    }
    // 예시 질문은 단계가 하나(문항 고르기)라 어느 단계를 눌러도 그 화면으로 돌아가요
    if (mode === 'example') {
      if (view === 'result') backToForm(0);
      return;
    }
    if (view === 'result') backToForm(n);
    else goStep(n);
  }

  // 입력 단계로 가는 되묻기(askPatch.js goto): 결과 카드에 적어 둔 값(patch)을 칸에 남기고 그 칸으로 데려가요.
  // 예시 질문이면 예시 입력을 칸에 옮겨야 해서, 사용자가 손댄 칸이 있으면 먼저 확인을 받아요(confirmed).
  async function onGoto(code, patch = {}, confirmed = false) {
    const n = fieldStep(code);
    if (n === null) return;
    recalcError = '';
    if (mode === 'example') {
      if (!confirmed && (visitForm.isDirty() || certForm.isDirty())) {
        importConfirm = { code, patch };
        return;
      }
      importConfirm = null;
      // 양식이 다루지 않는 칸까지 예시 기록 전체를 지켜요.
      sourceInput = applyPatch(exampleInput, patch);
      importedFrom = example.item_id;
      visitForm.loadInput(sourceInput);
      await certForm.loadCertificate(sourceInput.certificate, example.item_id);
      mode = 'direct';
      exampleWorking = null;
      await tick();
      sourceForm = visitForm.build();
    } else if (Object.keys(patch).length) {
      visitForm.applyPatch(patch);
    }
    await setView('form', false);
    await goStep(n, false);
    await (n === 0 ? certForm : visitForm)?.focusField(code);
  }

  async function showResult(animate = true) {
    flipped = await setView('result', animate);
    window.scrollTo({ top: 0, behavior: 'auto' });
  }

  // 지금 칸(또는 예시)으로 API에 보낼 입력. 질문이 비었으면 {error, field}.
  function buildInput() {
    if (mode === 'example') return { input: exampleInput };
    const v = visitForm?.build();
    if (!v || v.error) return { error: v?.error ?? '입력을 읽지 못했어요.', field: v?.field };
    const input = {
      question: v.question,
      certificate: certInfo?.certificate ?? null,
      visit: v.visit,
      history: v.history,
      pii_masked: false,
      filled_from_text: v.filled,
    };
    if (sourceInput && sourceForm) {
      const changed = (before, after) => JSON.stringify(before) !== JSON.stringify(after);
      input.visit = { ...sourceInput.visit, ...Object.fromEntries(Object.entries(v.visit).filter(([key, value]) => changed(sourceForm.visit[key], value))) };
      input.history = changed(sourceForm.history, v.history) ? v.history : sourceInput.history;
      input.filled_from_text = [...new Set([...(sourceInput.filled_from_text ?? []), ...v.filled])];
    }
    return { input };
  }

  // 계산 요청. 실패하면 이유를 돌려주고 지난 답변은 그대로 둬요.
  async function run(input) {
    busy = true;
    live = '계산하고 있어요.';
    try {
      // Examples may retain items=null; there are no additional items to auto-fill.
      const res = await api.answer(input, useLlm, mode === 'direct' && input.visit.items != null);
      askValues = null; // 새 답변의 되묻기는 새 입력에서 다시 시작해요
      lastInput = input;
      answer = res;
      live = answer.amount_krw != null ? `약관상 예상 보험금 ${won(answer.amount_krw)}` : answer.status_text;
      return '';
    } catch (e) {
      live = '계산하지 못했어요.';
      return e.message;
    } finally {
      busy = false;
    }
  }

  // 입력 화면의 '예상 보험금 계산하기'
  async function submit() {
    answerError = '';
    serverError = '';
    recalcError = '';
    const b = buildInput();
    if (b.error) {
      answerError = b.error;
      if (b.field) onGoto(b.field);
      return;
    }
    serverError = await run(b.input);
    if (serverError) return;
    if (view === 'result') {
      flipped = false; // 결과에서 다시 계산: 자리는 그대로, 내용만 바뀌어요
      window.scrollTo({ top: 0, behavior: 'auto' });
    } else showResult(true);
  }

  // 결과 카드의 '다시 계산하기': 결과 자리를 떠나지 않아요. 직접 입력이면 칸에도 같은 값을 채워 둬요.
  async function recalc(patch) {
    recalcError = '';
    importConfirm = null;
    let input;
    if (mode === 'example') {
      input = applyPatch(exampleInput, patch);
    } else {
      visitForm.applyPatch(patch);
      await tick();
      const b = buildInput();
      if (b.error) {
        recalcError = b.error;
        return;
      }
      input = b.input;
    }
    recalcError = await run(input);
    if (recalcError) return;
    if (mode === 'example') exampleWorking = input;
    flipped = false;
    window.scrollTo({ top: 0, behavior: 'auto' });
  }

  function resetExample() {
    exampleWorking = null;
    answer = null;
    askValues = null;
    importConfirm = null;
    recalcError = '';
  }

  function switchMode(next) {
    sourceInput = null;
    sourceForm = null;
    importedFrom = '';
    resetExample();
    mode = next;
    answerError = '';
    serverError = '';
    view = 'form';
  }
</script>

<svelte:window onresize={measureFill} />

<div class="app" data-view={view}>
  <aside class="rail" aria-label="진행 단계">
    <div class="logo">
      <svg width="34" height="34" viewBox="0 0 34 34" aria-hidden="true">
        <defs><linearGradient id="lg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#1f5eff" /><stop offset="1" stop-color="#2fc6a6" /></linearGradient></defs>
        <rect width="34" height="34" rx="11" fill="url(#lg)" />
        <path d="M17 7.5l8 3v6.2c0 5-3.4 8.6-8 10-4.6-1.4-8-5-8-10V10.5z" fill="#fff" />
        <path d="M13.3 17l2.6 2.6 4.8-5" stroke="#1f5eff" stroke-width="2.3" fill="none" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
      <span>실손Check</span>
      {#if devMode}<em class="devflag">개발 모드</em>{/if}
    </div>
    <ol class="steps" bind:this={stepsEl} style="--fill-y:{fillY}px; --fill-x:{fillX}px">
      <li class="fill" role="presentation" aria-hidden="true"></li>
      {#each STEP_NAMES as name, i (i)}
        {@const isDone = done[i] && !(i === 3 && !answer)}
        <li class="step" class:done={isDone} class:now={i === now} class:busy={i === 3 && busy}>
          <button type="button" aria-current={i === now ? 'step' : undefined} onclick={() => onRail(i)}>
            <span class="s-dot">
              {#if isDone && i !== now}
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>
              {:else}{i + 1}{/if}
            </span>
            <span><span class="s-name">{name}</span><span class="s-sub">{subs[i]}</span></span>
          </button>
        </li>
      {/each}
    </ol>
    <div class="rail-foot">
      <p><b>KB손해보험 실손</b> 4·5세대 통원 치료를 약관과 금감원·복지부 기준으로 계산해요.</p>
      <div class="vers">{#each versions as v (v.doc_id)}<span>{v.version_label}판 · {v.generation}세대</span>{/each}</div>
    </div>
  </aside>

  <main class="main">
    {#if loadError}
      <p class="note error">{loadError}</p>
    {:else if !meta}
      <p class="hint" aria-busy="true">화면을 준비하고 있어요…</p>
    {:else}
      <div class="stage">
        <section class="work">
          <!-- 입력: 한 번에 한 단계. 결과를 보는 동안에도 값을 지키려고 숨기기만 해요. -->
          <div class="form" hidden={view !== 'form'}>
            <div class="tabs" role="tablist" aria-label="입력 방식">
              <button role="tab" aria-selected={mode === 'direct'} class:active={mode === 'direct'} onclick={() => switchMode('direct')}>직접 입력</button>
              <button role="tab" aria-selected={mode === 'example'} class:active={mode === 'example'} onclick={() => switchMode('example')}>예시 질문 불러오기</button>
            </div>

            {#if mode === 'example'}
              <div class="panel">
                <div class="q-head"><h1>예시 질문으로 계산해요</h1><p>팀 정답 30문항의 입력을 그대로 보내요.</p></div>
                <div class="fields">
                  <label class="field">
                    <span>예시 질문 (팀 정답 30문항)</span>
                    <select bind:value={exampleId} onchange={resetExample}>
                      {#each examples as ex (ex.item_id)}<option value={ex.item_id}>{ex.item_id} · {ex.question}</option>{/each}
                    </select>
                  </label>
                  {#if example}
                    <details>
                      <summary class="hint">이 예시의 입력 보기</summary>
                      <pre class="json">{JSON.stringify(example.input, null, 2)}</pre>
                    </details>
                  {/if}
                </div>
              </div>
            {/if}

            <div class="panel" hidden={mode !== 'direct'} bind:this={panelEl}>
              {#key step}
                <div class="q-head" class:has-art={step === 0}>
                  <div><h1>{HEADS[step][0]}</h1><p>{HEADS[step][1]}</p></div>
                  {#if step === 0}<img class="hero-art" src={buddy} alt="진료비 영수증 캐릭터가 보험증권의 상품명 끝 판 표시 (26.02)를 짚어 주는 그림" width="260" height="210" />{/if}
                </div>
              {/key}
              <div class="fields">
                <div hidden={step !== 0} class="cert">
                  <CertificateForm bind:this={certForm} {meta} {versions} {reloadKey} {needs} bind:info={certInfo} />
                  {#if version?.fetch_label}
                    <AgentPanel {meta} certificate={certInfo.certificate} label={version.fetch_label} ondone={onAgentDone} />
                  {:else if pick?.status === 'ok'}
                    <p class="applied">
                      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>
                      {pickedVersion ? `${pickedVersion.version_label}판 ${pickedVersion.generation}세대 약관으로 계산해요` : '약관을 골랐어요'}
                    </p>
                    {#if agentRun && agentRun.doc_id === pick.doc_id}
                      {#if agentRun.stage === 'ready'}
                        <p class="note">{agentRun.version_label}판 약관을 가져와 등록했어요. 계산 규칙도 기존 판과 같아 금액까지 답해요.</p>
                      {:else}
                        <div class="note">
                          <p>{agentRun.version_label}판 약관을 가져와 등록했어요. 계산 규칙 {agentRun.failed_rules.length}줄을 자동으로 확정하지 못해 규칙 담당이 확인할 때까지 금액은 보류해요.</p>
                          <details><summary class="hint">확인 중인 규칙 줄</summary><ul>{#each agentRun.failed_rules as r (r)}<li><code>{r}</code></li>{/each}</ul></details>
                        </div>
                      {/if}
                    {/if}
                    {#if version.notice}<p class="note">{version.notice}</p>{/if}
                  {:else if pick}
                    <p class="note">{pickMessage(pick)}</p>
                  {/if}
                </div>
                <div hidden={step === 0}>
                  <VisitForm bind:this={visitForm} {meta} {generation} {needs} step={step === 2 ? 2 : 1} bind:draft />
                </div>
              </div>
            </div>

            {#if mode === 'direct'}
              <div class="w-nav">
                <button class="sec" type="button" disabled={step === 0} onclick={() => goStep(step - 1)}>
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="M15 18l-6-6 6-6" /></svg>이전
                </button>
                <span class="where" aria-live="polite">{step + 1} / 3 단계</span>
                <button class="sec" type="button" class:ghost={step === 2} onclick={() => goStep(step + 1)} tabindex={step === 2 ? -1 : undefined} aria-hidden={step === 2 ? 'true' : undefined}>
                  다음 단계<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="M9 6l6 6-6 6" /></svg>
                </button>
              </div>
            {/if}

            {#if devMode}
              <details class="dev">
                <summary>개발용 설정</summary>
                <label class="check">
                  <input type="checkbox" bind:checked={useLlm} disabled={!meta.llm_available} />
                  검색·LLM 답변 사용 {meta.llm_available ? '' : '(서버에 연결 전이라 쓸 수 없어요)'}
                </label>
                <p class="hint">끄면 OpenAI를 부르지 않고 규칙표 계산만으로 답해요(근거 검색·문장 생성 없음).</p>
              </details>
              {#if meta.llm_available && !useLlm}
                <p class="note">검색·LLM 답변이 꺼져 있어요. 규칙표 계산만으로 답해요.</p>
              {/if}
            {/if}
          </div>

          {#if view === 'result' && answer}
            {#key answer}
              <AnswerView
                bind:this={answerView}
                {answer}
                {meta}
                animate={flipped}
                current={lastInput?.visit ?? {}}
                bind:askValues
                {busy}
                {recalcError}
                {importConfirm}
                {source}
                example={mode === 'example' ? (example?.item_id ?? '') : ''}
                onrecalc={recalc}
                ongoto={onGoto}
                onconfirm={() => onGoto(importConfirm.code, importConfirm.patch, true)}
                oncancel={() => (importConfirm = null)}
              />
            {/key}
          {/if}
        </section>

        <aside class="side" aria-label={view === 'form' ? '진료비 영수증' : '보험금 계산 내역'}>
          <div class="paper-wrap" bind:this={paperEl}>
            {#key view === 'result' ? answer : null}
              <Receipt
                phase={view === 'result' ? 'done' : busy ? 'loading' : 'draft'}
                visit={receiptVisit}
                version={receiptVersion}
                {answer}
                {meta}
                print={view === 'result' && !reduced()}
              />
            {/key}
          </div>
          {#if view === 'form'}
            <button class="primary" type="button" onclick={submit} aria-busy={busy} disabled={busy} aria-describedby={answerError || serverError ? 'submit-error' : undefined}>
              {#if busy}<span class="spin" aria-hidden="true"></span>약관을 확인하고 있어요{:else}예상 보험금 계산하기{/if}
            </button>
            {#if answerError}<p class="note error" id="submit-error" role="alert">{answerError}</p>{/if}
            {#if serverError}
              <div class="note error" id="submit-error" role="alert">
                <p>{serverError}</p>
                <button type="button" class="link" onclick={submit}>다시 계산하기</button>
              </div>
            {/if}
            {#if answer && !busy}<button type="button" class="link back" onclick={() => showResult(true)}>지난 계산 결과 다시 보기</button>{/if}
            <p class="fine">금액은 약관과 규칙표로만 계산해요.</p>
          {/if}
        </aside>
      </div>
    {/if}
    <p class="visually-hidden" aria-live="polite">{live}</p>
  </main>
</div>

<style>
  /* ================= 틀 ================= */
  .app { display: grid; grid-template-columns: 248px minmax(0, 1fr); min-height: 100vh; }

  /* ---------- 왼쪽: 세로 단계 ---------- */
  .rail { position: sticky; top: 0; height: 100vh; background: var(--surface); border-right: 1px solid var(--line); padding: 28px 22px 24px; display: flex; flex-direction: column; gap: 40px; z-index: 15; }
  .logo { display: flex; align-items: center; gap: 10px; font-weight: 800; font-size: 20px; letter-spacing: -0.03em; flex-wrap: wrap; }
  .devflag { font-style: normal; font-size: 14px; font-weight: 600; color: var(--ink-3); border: 1px solid var(--line-2); border-radius: 6px; padding: 0 6px; letter-spacing: 0; }
  .steps { list-style: none; margin: 0; padding: 0; position: relative; display: grid; gap: 6px; }
  .steps::before { content: ''; position: absolute; left: 17px; top: 22px; bottom: 22px; width: 2px; background: var(--line); }
  .fill { list-style: none; position: absolute; left: 17px; top: 22px; width: 2px; height: var(--fill-y); background: var(--brand); transition: height 600ms var(--ease); }
  .step { position: relative; }
  .step button { width: 100%; border: 0; background: none; padding: 8px 8px 8px 0; display: grid; grid-template-columns: 36px 1fr; gap: 12px; align-items: center; text-align: left; cursor: pointer; border-radius: 12px; }
  .step button:hover .s-name { color: var(--ink); }
  .s-dot { width: 36px; height: 36px; border-radius: 50%; display: grid; place-items: center; background: var(--surface); border: 2px solid var(--line-2); color: var(--ink-3); font-weight: 800; font-size: 15px; position: relative; z-index: 1; transition: background-color 250ms, border-color 250ms, color 250ms, transform 250ms var(--ease); }
  .s-name { display: block; font-size: 16px; font-weight: 700; color: var(--ink-3); transition: color 200ms; }
  .s-sub { display: block; font-size: 14px; color: var(--ink-3); font-weight: 500; line-height: 1.4; }
  .step.done .s-dot { background: var(--brand); border-color: var(--brand); color: #fff; }
  .step.done .s-name { color: var(--ink); }
  .step.now .s-dot { border-color: var(--brand); color: var(--brand); transform: scale(1.06); box-shadow: 0 0 0 5px var(--brand-soft); }
  .step.now .s-name { color: var(--ink); }
  .step.now.done .s-dot { background: var(--brand); color: #fff; }
  .step.now .s-sub { color: var(--brand-deep); font-weight: 650; }
  .step.busy .s-dot::after { content: ''; position: absolute; inset: -4px; border-radius: 50%; border: 2px solid transparent; border-top-color: var(--brand); animation: spin 800ms linear infinite; }
  .rail-foot { margin-top: auto; font-size: 14px; color: var(--ink-3); line-height: 1.55; display: grid; gap: 8px; }
  .rail-foot b { color: var(--ink-2); }
  .vers { display: flex; flex-wrap: wrap; gap: 6px; }
  .vers span { background: var(--soft); border-radius: 999px; padding: 2px 10px; font-weight: 600; color: var(--ink-2); }

  /* ---------- 오른쪽 넓은 자리: 작업 + 영수증 ----------
     1440: 1440 - 248(단계) - 96(여백) = 1096. 입력 중 = 작업 676 + 40 + 영수증 380. 결과 = 영수증 360 + 40 + 결론·근거 696. */
  .main { padding: 36px 48px 80px; min-width: 0; }
  .stage { max-width: 1180px; display: grid; grid-template-columns: minmax(0, 1fr) 380px; grid-template-areas: 'work side'; gap: 40px; align-items: start; }
  .app[data-view='result'] .stage { grid-template-columns: 360px minmax(0, 1fr); grid-template-areas: 'side work'; }
  .work { grid-area: work; min-width: 0; }
  .side { grid-area: side; position: sticky; top: 32px; display: grid; gap: 16px; }

  /* ---------- 가운데: 입력(한 번에 한 단계). 버튼 줄은 화면 바닥 쪽, 구분선 위 ---------- */
  .form { display: flex; flex-direction: column; min-height: calc(100vh - 76px); }
  .panel { display: grid; gap: 26px; flex: none; margin-bottom: 40px; }
  .panel:global(.in-r) { animation: inR 360ms var(--ease) both; }
  .panel:global(.in-l) { animation: inL 360ms var(--ease) both; }
  @keyframes inR { from { opacity: 0; transform: translateX(24px); } to { opacity: 1; transform: none; } }
  @keyframes inL { from { opacity: 0; transform: translateX(-24px); } to { opacity: 1; transform: none; } }
  .q-head h1 { font-size: 30px; font-weight: 800; letter-spacing: -0.04em; line-height: 1.3; }
  .q-head p { color: var(--ink-2); margin-top: 8px; }
  /* 첫 단계 그림: 제목 오른쪽에 서서 입력 칸을 가리지 않아요. 한 번만 들어오고 계속 움직이지 않아요. */
  .q-head.has-art { display: grid; grid-template-columns: minmax(0, 1fr) 236px; gap: 20px; align-items: end; }
  .hero-art { display: block; width: 236px; height: auto; margin-bottom: -6px; animation: artIn 560ms var(--ease) 120ms both; }
  @keyframes artIn { from { opacity: 0; transform: translateY(10px) rotate(-2deg); } to { opacity: 1; transform: none; } }
  .fields { background: var(--surface); border-radius: var(--r-panel); padding: 28px; display: grid; gap: 24px; }
  .cert { display: grid; gap: 20px; }
  .applied { display: inline-flex; gap: 8px; align-items: center; color: var(--policy-deep); font-weight: 700; font-size: 16px; }
  .w-nav { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-top: auto; padding-top: 24px; border-top: 1px solid var(--line-2); }
  .where { font-size: 15px; color: var(--ink-3); font-weight: 600; }
  .w-nav .sec:disabled, .w-nav .ghost { visibility: hidden; }

  .tabs { display: flex; gap: 20px; border-bottom: 1px solid var(--line); margin-bottom: 24px; }
  .tabs button { background: none; border: 0; border-bottom: 2px solid transparent; padding: 8px 0; margin-bottom: -1px; color: var(--ink-3); cursor: pointer; font-weight: 700; }
  .tabs button:hover { color: var(--ink); }
  .tabs button.active { color: var(--ink); border-bottom-color: var(--brand); }
  .dev { font-size: 14px; color: var(--ink-3); margin-top: 20px; }
  .dev[open] { display: grid; gap: 6px; }
  .json { font-size: 14px; background: var(--soft); padding: 10px; border-radius: var(--r-ctl); overflow: auto; max-height: 300px; }

  /* ---------- 영수증 옆 버튼 ---------- */
  .paper-wrap { position: relative; }
  .side .primary { max-width: 340px; justify-self: center; }
  .back { justify-self: center; }
  .fine { font-size: 14px; color: var(--ink-3); line-height: 1.55; text-align: center; }

  /* ---------- 1200 이하: 단계가 위 가로 막대로, 작업 | 영수증 두 열 ---------- */
  @media (max-width: 1199px) {
    .app { grid-template-columns: 1fr; grid-template-rows: auto 1fr; }
    .rail { position: sticky; top: 0; height: auto; flex-direction: row; align-items: center; gap: 20px; padding: 12px 24px; border-right: 0; border-bottom: 1px solid var(--line); }
    .rail-foot { display: none; }
    .steps { display: flex; gap: 4px; flex: 1; }
    .steps::before { left: 18px; right: 18px; top: 17px; bottom: auto; width: auto; height: 2px; }
    .fill { left: 18px; top: 17px; height: 2px; width: var(--fill-x); transition: width 600ms var(--ease); }
    .step { flex: 1; }
    .step button { grid-template-columns: 1fr; justify-items: center; text-align: center; gap: 4px; padding: 0; }
    .s-sub { display: none; }
    .s-name { font-size: 14px; }
    .main { padding: 28px 24px 120px; }
    .form { min-height: calc(100vh - 240px); }
    .stage { grid-template-columns: minmax(0, 1fr) 340px; gap: 28px; }
    /* 결과 순서: 결론 → 계산 내역(영수증) → 되묻기 → 근거 */
    .app[data-view='result'] .stage { grid-template-columns: minmax(0, 1fr); grid-template-areas: none; }
    .app[data-view='result'] .work { display: contents; }
    .app[data-view='result'] .side { grid-area: auto; order: 1; position: static; }
  }
  /* ---------- 900 이하: 한 열. 입력 중 영수증은 아래 고정 막대 한 줄 ---------- */
  @media (max-width: 899px) {
    .stage { grid-template-columns: minmax(0, 1fr); grid-template-areas: 'work' 'side'; }
    .app[data-view='form'] .side { position: fixed; left: 0; right: 0; bottom: 0; top: auto; z-index: 20; background: var(--surface); border-top: 1px solid var(--line); padding: 10px 16px 14px; gap: 8px; }
    .app[data-view='form'] .side .fine, .app[data-view='form'] .side .back { display: none; }
    .app[data-view='form'] .side .primary { max-width: none; }
  }
  @media (max-width: 640px) {
    .rail { padding: 10px 12px; gap: 10px; }
    .logo span, .devflag { display: none; }
    .main { padding: 22px 16px 150px; }
    .q-head h1 { font-size: 24px; }
    .q-head.has-art { grid-template-columns: minmax(0, 1fr) 112px; gap: 12px; }
    .hero-art { width: 112px; margin-bottom: 0; }
    .panel { margin-bottom: 32px; }
    .fields { padding: 22px 18px; border-radius: 18px; }
  }
</style>
