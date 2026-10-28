<script>
  // 1. 보험증권: 증권 PDF를 올리거나 상품명·가입일을 고른다. 증권 칸을 채우는 규칙은 서버(/api/certificate/form)가 정한다.
  import { api, won, shortName } from './api.js';

  // needs: 답변이 되물은 코드(ASK_*). 증권 쪽 칸(상품명·가입일·담보·가입금액)에 호박색 표시를 해요.
  let { meta, versions, reloadKey = 0, needs = [], info = $bindable(null) } = $props();

  const DIRECT = '__direct';
  let productChoice = $state('');
  let productDirect = $state('');
  let contractDate = $state('');
  let insurer = $state('KB손해보험');
  let cap = $state(200000);
  let coverages = $state([]);
  let covTouched = $state(false);
  let readCert = $state(null);
  let readNote = $state(null);
  let reading = $state(false);
  let readError = $state('');
  let formError = $state('');
  let root = $state(null);
  let moreOpen = $state(false);

  const IN_MORE = ['ASK_CONTRACT_DATE', 'ASK_REJOIN_DATE', 'ASK_COVERAGES', 'ASK_SUM_INSURED'];
  const need = (code) => needs.includes(code);

  // 쓰기형 되묻기: 접힌 '증권 내용 직접 수정'을 열고 그 칸으로 데려간다. 재가입일 칸은 따로 없어 가입일로 보내요.
  export function focusField(code) {
    const target = code === 'ASK_REJOIN_DATE' ? 'ASK_CONTRACT_DATE' : code === 'ASK_VERSION_LABEL' ? 'ASK_CERTIFICATE' : code;
    if (IN_MORE.includes(target)) moreOpen = true;
    setTimeout(() => {
      const el = root?.querySelector(`[data-ask="${target}"]`);
      if (!el) return;
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      el.querySelector('input:not([disabled]), select:not([disabled])')?.focus({ preventScroll: true });
    }, 0);
  }

  const productNames = $derived([...new Set(versions.map((v) => v.product_name))]);
  const productName = $derived(readCert?.product_name || (productChoice === DIRECT ? productDirect.trim() : productChoice));
  const shownCoverages = $derived(covTouched ? coverages : (info?.default_coverages ?? []));

  $effect(() => {
    if (!productChoice && productNames.length) productChoice = productNames[0];
  });

  // 입력이 바뀌면 잠시 뒤 서버에 증권을 만들어 달라고 해요(판 고르기 결과도 함께 와요).
  $effect(() => {
    const body = {
      product_name: productName || null,
      insurer,
      contract_date: contractDate || null,
      coverages: readCert || !covTouched ? null : [...coverages],
      cap_krw: cap === null || cap === '' || cap === undefined ? null : Math.round(Number(cap)),
      read: readCert,
    };
    body.reload = reloadKey; // 새 판을 들여온 뒤 다시 고르게(서버는 이 칸을 무시해요)
    const timer = setTimeout(async () => {
      try {
        info = await api.formCertificate(body);
        formError = '';
      } catch (e) {
        formError = e.message;
      }
    }, 250);
    return () => clearTimeout(timer);
  });

  async function onFile(event) {
    const input = event.currentTarget; // await 뒤에는 event.currentTarget이 비어서 미리 잡아 둬요
    const file = input.files?.[0];
    readError = '';
    if (!file) return;
    reading = true;
    try {
      const res = await api.readCertificate(file);
      readCert = res.certificate;
      readNote = res;
    } catch (e) {
      readCert = null;
      readNote = null;
      readError = e.message;
    } finally {
      reading = false;
      input.value = '';
    }
  }

  function clearUpload() {
    readCert = null;
    readNote = null;
  }

  function onProductChange() {
    covTouched = false;
  }

  function toggleCoverage(code) {
    if (!covTouched) {
      coverages = [...(info?.default_coverages ?? [])];
      covTouched = true;
    }
    coverages = coverages.includes(code) ? coverages.filter((c) => c !== code) : [...coverages, code];
  }
</script>

<div class="block" bind:this={root}>
  <div class="upload" data-ask="ASK_CERTIFICATE" class:need={(need('ASK_CERTIFICATE') || need('ASK_VERSION_LABEL')) && !readCert}>
    {#if readCert}
      <div class="note info">
        <p>증권에서 담보 {readCert.coverages.length}개를 읽었어요. 올린 파일은 저장하지 않아요.</p>
        <ul class="covlist">
          {#each readCert.coverages as c (c.code)}
            <li>
              <span>{shortName(meta.coverage[c.code] ?? c.code)}</span>
              {#if c.outpatient_cap_krw}<span class="num">{won(c.outpatient_cap_krw)} / {c.outpatient_cap_basis === 'per_day' ? '1일' : '1회'}</span>{/if}
            </li>
          {/each}
        </ul>
        {#if readNote?.unknown_coverages?.length}
          <p class="hint">담보로 알아보지 못한 줄: {readNote.unknown_coverages.join(', ')}</p>
        {/if}
        <button type="button" class="link" onclick={clearUpload}>증권 없이 직접 입력하기</button>
      </div>
    {:else}
      <label class="field">
        <span>증권 PDF 올리기 (선택)</span>
        <input type="file" accept="application/pdf" onchange={onFile} disabled={reading} />
      </label>
      <p class="hint">
        {reading ? '증권을 읽고 있어요…' : '보장내용 쪽이 있는 증권이면 담보·가입금액·통원 한도를 읽어요. 이름·주민번호는 읽지 않아요.'}
      </p>
      {#if readError}<p class="note error">{readError}</p>{/if}
    {/if}
  </div>

  {#if readCert?.product_name}
    <p class="hint">상품명(증권에서 읽음): <strong>{readCert.product_name}</strong></p>
  {:else}
    <div class="row">
      <label class="field grow" class:need={need('ASK_VERSION_LABEL') || need('ASK_CERTIFICATE')}>
        <span>상품명</span>
        <select bind:value={productChoice} onchange={onProductChange}>
          {#each productNames as name (name)}
            <option value={name}>{name}</option>
          {/each}
          <option value={DIRECT}>직접 입력</option>
        </select>
      </label>
    </div>
    {#if productChoice === DIRECT}
      <label class="field">
        <span>상품명 직접 입력</span>
        <input type="text" bind:value={productDirect} oninput={onProductChange} placeholder="예: KB손보 실손의료비보장보험(무배당)(26.05)" />
      </label>
    {/if}
    <p class="hint">증권 맨 위에 적힌 상품명이에요. 끝의 (26.02) 같은 판 표시로 약관을 골라요. 몇 세대인지는 몰라도 돼요.</p>
  {/if}

  <details class="more" bind:open={moreOpen}>
    <summary>증권 내용 직접 수정 (선택)</summary>
    <div class="more-body">
      <p class="hint">몰라도 괜찮아요. 비워 두거나 기본값 그대로 두면 돼요.</p>
      <div class="row">
        <label class="field grow"><span>보험사</span><input type="text" bind:value={insurer} /></label>
        <label class="field grow" data-ask="ASK_CONTRACT_DATE" class:need={(need('ASK_CONTRACT_DATE') || need('ASK_REJOIN_DATE')) && !contractDate}><span>가입일(계약일) · 모르면 비워 두세요</span><input type="date" bind:value={contractDate} min="2000-01-01" max="2030-12-31" /></label>
      </div>
      {#if readCert}
        <p class="hint">담보·가입금액·통원 한도는 올린 증권에서 읽은 값을 써요.</p>
      {:else}
        <fieldset class="covs" data-ask="ASK_COVERAGES" class:need={need('ASK_COVERAGES')}>
          <legend>가입한 담보 · 기본값은 이 상품의 담보 전체</legend>
          {#each Object.entries(meta.coverage) as [code, label] (code)}
            <label class="check">
              <input type="checkbox" checked={shownCoverages.includes(code)} onchange={() => toggleCoverage(code)} />
              <span>{label}</span>
            </label>
          {/each}
        </fieldset>
        <label class="field" data-ask="ASK_SUM_INSURED" class:need={need('ASK_SUM_INSURED')}>
          <span>통원 1회(5세대 비중증은 1일)당 가입금액(원) · 기본 20만 원</span>
          <input type="number" min="0" step="10000" bind:value={cap} />
        </label>
      {/if}
    </div>
  </details>

  {#if formError}<p class="note error">{formError}</p>{/if}
</div>

<style>
  .block { display: grid; gap: 12px; }
  .upload { display: grid; gap: 6px; }
  .row { display: flex; gap: 12px; flex-wrap: wrap; }
  .grow { flex: 1 1 220px; }
  .covlist { list-style: none; padding: 0; margin: 8px 0; display: grid; gap: 2px; }
  .covlist li { display: flex; justify-content: space-between; gap: 12px; font-size: 14px; }
  .num { font-variant-numeric: tabular-nums; color: var(--ink-soft); white-space: nowrap; }
  .more { border-top: 1px solid var(--line); padding-top: 10px; }
  .more summary { font-size: 14px; color: var(--ink-soft); }
  .more-body { display: grid; gap: 12px; padding-top: 12px; }
  .covs { border: 0; padding: 0; margin: 0; display: grid; gap: 4px; }
  .covs legend { font-size: 14px; font-weight: 500; color: var(--ink-soft); margin-bottom: 4px; }
</style>
