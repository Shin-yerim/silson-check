<script>
  import { onMount } from 'svelte';
  import { api } from './lib/api.js';
  import CertificateForm from './lib/CertificateForm.svelte';
  import VisitForm from './lib/VisitForm.svelte';
  import AgentPanel from './lib/AgentPanel.svelte';
  import AnswerView from './lib/AnswerView.svelte';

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

  let useLlm = $state(true);
  let busy = $state(false);
  let answer = $state(null);
  let answerError = $state('');

  const example = $derived(examples.find((x) => x.item_id === exampleId));
  const version = $derived(certInfo?.version ?? null);
  const pick = $derived(version?.pick ?? null);
  const generation = $derived(version?.generation ?? null);
  // 답변이 되물은 코드. 직접 입력일 때 입력 칸에 호박색 표시를 해요.
  const needs = $derived(mode === 'direct' ? (answer?.asks ?? []).map((a) => a.code) : []);
  const CERT_ASKS = ['ASK_CERTIFICATE', 'ASK_VERSION_LABEL', 'ASK_CONTRACT_DATE', 'ASK_REJOIN_DATE', 'ASK_COVERAGES', 'ASK_SUM_INSURED'];

  // 고르기형 되묻기에 답함: 칸을 채우고 바로 다시 계산
  function onPick(code, value) {
    visitForm?.setField(code, value);
    submit();
  }

  // 쓰기형 되묻기: 그 칸으로 데려가기
  function onGoto(code) {
    (CERT_ASKS.includes(code) ? certForm : visitForm)?.focusField(code);
  }

  const pickedVersion = $derived(versions.find((v) => pick?.status === 'ok' && v.doc_id === pick.doc_id));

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

  async function submit() {
    answerError = '';
    let input;
    if (mode === 'example') {
      input = example?.input;
    } else {
      const v = visitForm?.build();
      if (!v || v.error) {
        answerError = v?.error ?? '입력을 읽지 못했어요.';
        return;
      }
      input = {
        question: v.question,
        certificate: certInfo?.certificate ?? null,
        visit: v.visit,
        history: v.history,
        pii_masked: false,
        filled_from_text: v.filled,
      };
    }
    busy = true;
    try {
      answer = await api.answer(input, useLlm, mode === 'direct');
    } catch (e) {
      answer = null;
      answerError = e.message;
    } finally {
      busy = false;
    }
  }

  function switchMode(next) {
    mode = next;
    answer = null;
    answerError = '';
  }
</script>

<header class="masthead">
  <div class="wrap">
    <h1>실손Check</h1>
    <p>치료받기 전이든 받은 뒤든, 보험증권과 진료 정보로 실손보험에서 받을 금액을 약관 근거와 함께 알려 드려요.</p>
  </div>
</header>

{#if loadError}
  <main class="wrap"><p class="note error">{loadError}</p></main>
{:else if !meta}
  <main class="wrap"><p class="hint">불러오는 중이에요…</p></main>
{:else}
  <main class="wrap layout">
    <section class="intake" aria-label="입력">
      <div class="tabs" role="tablist">
        <button role="tab" aria-selected={mode === 'direct'} class:active={mode === 'direct'} onclick={() => switchMode('direct')}>직접 입력</button>
        <button role="tab" aria-selected={mode === 'example'} class:active={mode === 'example'} onclick={() => switchMode('example')}>예시 질문 불러오기</button>
      </div>

      {#if mode === 'example'}
        <div class="panel">
          <label class="field">
            <span>예시 질문 (팀 정답 30문항)</span>
            <select bind:value={exampleId} onchange={() => (answer = null)}>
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
      {:else}
        <div class="panel">
          <h2><span class="step">1</span>보험증권</h2>
          <CertificateForm bind:this={certForm} {meta} {versions} {reloadKey} {needs} bind:info={certInfo} />
          {#if version?.fetch_label}
            <AgentPanel {meta} certificate={certInfo.certificate} label={version.fetch_label} ondone={onAgentDone} />
          {:else if pick?.status === 'ok'}
            <p class="picked">
              {pickedVersion ? `${pickedVersion.version_label}판 약관 (${pickedVersion.generation}세대)으로 계산해요.` : '약관을 골랐어요.'}
            </p>
            {#if agentRun && agentRun.doc_id === pick.doc_id}
              {#if agentRun.stage === 'ready'}
                <p class="note info">{agentRun.version_label}판 약관을 가져와 등록했어요. 계산 규칙도 기존 판과 같아 금액까지 답해요.</p>
              {:else}
                <div class="note info">
                  <p>{agentRun.version_label}판 약관을 가져와 등록했어요. 계산 규칙 {agentRun.failed_rules.length}줄을 자동으로 확정하지 못해 규칙 담당이 확인할 때까지 금액은 보류해요.</p>
                  <details><summary class="hint">확인 중인 규칙 줄</summary><ul>{#each agentRun.failed_rules as r (r)}<li><code>{r}</code></li>{/each}</ul></details>
                </div>
              {/if}
            {/if}
            {#if version.notice}<p class="note" class:warn={version.state === 'held'} class:info={version.state !== 'held'}>{version.notice}</p>{/if}
          {:else if pick}
            <p class="note warn">{pickMessage(pick)}</p>
          {/if}
        </div>

        <div class="panel">
          <h2><span class="step">2</span>질문과 진료 정보</h2>
          <VisitForm bind:this={visitForm} {meta} {generation} {needs} />
        </div>
      {/if}

      <div class="submit">
        <button type="button" class="primary" onclick={submit} disabled={busy}>{busy ? '계산하는 중…' : '예상 보험금 보기'}</button>
        {#if answerError}<p class="note error">{answerError}</p>{/if}
      </div>

      <details class="dev">
        <summary>개발용 설정</summary>
        <label class="check">
          <input type="checkbox" bind:checked={useLlm} disabled={!meta.llm_available} />
          검색·LLM 답변 사용 {meta.llm_available ? '' : '(서버에 연결 전이라 쓸 수 없어요)'}
        </label>
        <p class="hint">끄면 OpenAI를 부르지 않고 규칙표 계산만으로 답해요(근거 검색·문장 생성 없음).</p>
      </details>
      {#if meta.llm_available && !useLlm}
        <p class="note warn">검색·LLM 답변이 꺼져 있어요. 규칙표 계산만으로 답해요.</p>
      {/if}
    </section>

    <aside class="result" aria-label="답변" aria-live="polite">
      {#if answer}
        <AnswerView {answer} {meta} interactive={mode === 'direct'} onpick={onPick} ongoto={onGoto} />
      {:else}
        <div class="empty">
          <p>증권과 진료 정보를 넣고 <strong>예상 보험금 보기</strong>를 누르면 여기에 계산서와 근거가 나와요.</p>
          <p class="hint">금액은 약관과 규칙표로만 계산하고, 실제 지급액은 보험사 심사에 따라 달라질 수 있어요.</p>
        </div>
      {/if}
    </aside>
  </main>
{/if}

<style>
  .wrap { max-width: 1180px; margin: 0 auto; padding: 0 16px; }
  .masthead { background: var(--paper); border-bottom: 1px solid var(--line); padding: 22px 0 18px; margin-bottom: 20px; }
  .masthead h1 { font-size: 28px; font-weight: 700; letter-spacing: -0.02em; color: var(--policy); }
  .masthead p { color: var(--ink-soft); margin-top: 4px; max-width: 72ch; }

  .layout { display: grid; grid-template-columns: minmax(0, 1.1fr) minmax(0, 0.9fr); gap: 24px; align-items: start; padding-bottom: 48px; }
  .intake { display: grid; gap: 16px; min-width: 0; }
  .result { position: sticky; top: 16px; min-width: 0; }

  .panel { background: var(--paper); border: 1px solid var(--line); border-radius: var(--radius-panel); padding: 18px; display: grid; gap: 14px; }
  .panel h2 { font-size: 18px; font-weight: 600; display: flex; align-items: center; gap: 10px; }
  .step {
    display: inline-grid; place-items: center; width: 26px; height: 26px; border-radius: 50%;
    border: 1.5px solid var(--policy); color: var(--policy); font-size: 14px; font-weight: 600;
  }
  .picked { font-size: 14px; color: var(--policy); font-weight: 500; }

  .tabs { display: flex; gap: 4px; border-bottom: 1px solid var(--line); }
  .tabs button {
    background: none; border: 0; border-bottom: 2px solid transparent; padding: 8px 4px; margin-right: 14px;
    color: var(--ink-soft); cursor: pointer; font-weight: 500;
  }
  .tabs button.active { color: var(--ink); border-bottom-color: var(--policy); }

  .submit { display: grid; gap: 10px; }
  .submit .primary { width: 100%; padding: 14px; font-size: 16px; }

  .dev { font-size: 14px; color: var(--ink-soft); }
  .dev[open] { display: grid; gap: 6px; }

  .empty { border: 1px dashed var(--line); border-radius: var(--radius-panel); padding: 28px 22px; display: grid; gap: 8px; color: var(--ink-soft); }
  .empty strong { color: var(--ink); }

  .json { font-size: 12px; background: var(--field); padding: 10px; border-radius: 6px; overflow: auto; max-height: 300px; }

  @media (max-width: 900px) {
    .layout { grid-template-columns: 1fr; }
    .result { position: static; }
  }
</style>
