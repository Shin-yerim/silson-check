// UI destinations only; API data and ASK codes remain unchanged.
export const CERT_ASKS = ['ASK_CERTIFICATE', 'ASK_VERSION_LABEL', 'ASK_CONTRACT_DATE', 'ASK_REJOIN_DATE', 'ASK_COVERAGES', 'ASK_SUM_INSURED'];
export const VISIT_ASKS = ['ASK_VISIT_DATE', 'ASK_VISIT_TYPE', 'ASK_TREATMENT', 'ASK_CAUSE', 'ASK_SEVERITY', 'ASK_BODY_PART', 'ASK_DISEASE', 'ASK_COST', 'ASK_BILLING_CATEGORY', 'ASK_HISTORY', 'ASK_FACILITY_TYPE'];
export function fieldStep(code) {
  return CERT_ASKS.includes(code) ? 0 : VISIT_ASKS.includes(code) ? 1 : code === 'QUESTION' ? 2 : null;
}

export function focusInput(root, code, selector) {
  const el = root?.querySelector(`[data-ask="${code}"]`);
  if (!el) return false;
  const input = el.querySelector(selector ?? 'input:not([disabled]), select:not([disabled]), textarea:not([disabled]), button:not([disabled])');
  if (!input) return false;
  for (let parent = input.parentElement; parent && parent !== root; parent = parent.parentElement) {
    if (parent.tagName === 'DETAILS') parent.open = true;
  }
  // Focus before scrolling so the mobile keyboard cannot undo the final position.
  input.focus({ preventScroll: true });
  el.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'center' });
  el.classList.remove('flash-need');
  void el.offsetWidth;
  el.classList.add('flash-need');
  return true;
}
