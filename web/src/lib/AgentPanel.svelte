<script>
  // 판 목록에 없는 판이면 KB 상품공시실에서 약관을 가져와 등록·규칙 자동 확인까지(agent/run.py). 서버가 뒤에서 돌리고 화면은 1초마다 묻는다.
  import { onDestroy } from 'svelte';
  import { api } from './api.js';

  let { meta, certificate, label, ondone } = $props();

  const STEPS = ['fetching', 'registering', 'checking_rules'];
  let job = $state(null);
  let running = $state(false);
  let error = $state('');
  let file = $state(null);
  let alive = true;
  onDestroy(() => (alive = false));

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  function stepState(stage) {
    if (!job) return 'wait';
    const seen = job.steps.map((s) => s.stage);
    if (!seen.includes(stage)) return 'wait';
    return job.run?.stage === stage && !job.done ? 'now' : 'done';
  }

  async function start(withFile) {
    error = '';
    running = true;
    job = null;
    try {
      const { job_id } = await api.startAgent(certificate, withFile ? file : null);
      while (alive) {
        job = await api.agent(job_id);
        if (job.done) break;
        await sleep(1000);
      }
      const run = job?.run;
      if (run && (run.stage === 'ready' || run.stage === 'amount_on_hold')) {
        ondone(run);
      } else if (run) {
        error = run.message || '약관을 가져오지 못했어요.';
      }
    } catch (e) {
      error = e.message;
    } finally {
      running = false;
    }
  }
</script>

<div class="agent">
  <p><strong>{label}판 약관은 아직 실손Check에 없어요.</strong> KB손해보험 상품공시실에서 약관을 가져와 등록할 수 있어요.</p>
  <p class="hint">공개 공시 페이지만 써요(상품 검색·상세·약관 PDF 3번 요청). 증권 내용은 보내지 않고 상품명의 판 표시만 써요. 약관을 읽고 규칙을 확인하는 데 1~2분 걸릴 수 있어요.</p>

  {#if running || job}
    <ol class="steps">
      {#each STEPS as s (s)}
        <li class={stepState(s)}>{meta.agent_stage[s]}</li>
      {/each}
    </ol>
  {/if}

  <div class="actions">
    <button type="button" class="secondary strong" onclick={() => start(false)} disabled={running}>
      {running ? '가져오는 중…' : `${label}판 약관 가져오기`}
    </button>
  </div>

  <details class="fallback">
    <summary>공시실이 안 되면: 약관 PDF 직접 올리기</summary>
    <p class="hint">KB손해보험 홈페이지 공시실의 상품목록에서 받은 '보험약관' PDF예요. 표지의 판이 증권과 같아야 해요.</p>
    <input type="file" accept="application/pdf" onchange={(e) => (file = e.currentTarget.files?.[0] ?? null)} />
    <button type="button" class="secondary" onclick={() => start(true)} disabled={running || !file}>올린 약관으로 등록</button>
  </details>

  {#if error}<p class="note error">{error}</p>{/if}
</div>

<style>
  .agent { display: grid; gap: 10px; background: var(--raised); border: 1px solid var(--border); border-radius: var(--radius-card); padding: 16px; font-size: 14px; }
  .strong { border-color: var(--ink); }
  .steps { margin: 0; padding-left: 20px; display: grid; gap: 2px; font-size: 14px; }
  .steps li.wait { color: var(--muted); }
  .steps li.now { font-weight: 600; }
  .steps li.now::after { content: ' · 진행 중'; color: var(--ink); font-weight: 500; }
  .steps li.done::after { content: ' · 끝'; color: var(--muted); }
  .actions { display: flex; gap: 8px; flex-wrap: wrap; }
  .fallback { font-size: 14px; }
  .fallback[open] { display: grid; gap: 8px; }
  .fallback summary { color: var(--muted); }
</style>
