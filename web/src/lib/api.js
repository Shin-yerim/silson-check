// FastAPI 서버(api/main.py) 호출. 개발 중에는 vite가 /api를 8000번으로 넘겨요(vite.config.js).
const BASE = import.meta.env.VITE_API_BASE ?? '';

async function request(path, options = {}) {
  let res;
  try {
    res = await fetch(BASE + path, options);
  } catch {
    throw new Error('서버에 연결하지 못했어요. 터미널에서 uvicorn api.main:app --port 8000 이 켜져 있는지 확인해 주세요.');
  }
  let data = null;
  try {
    data = await res.json();
  } catch {
    // 본문이 JSON이 아니면 아래에서 상태 코드로 알려요
  }
  if (!res.ok) {
    const detail = data?.detail;
    throw new Error(typeof detail === 'string' ? detail : detail ? JSON.stringify(detail) : `서버 오류(${res.status})`);
  }
  return data;
}

const post = (path, body) =>
  request(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

export const api = {
  meta: () => request('/api/meta'),
  versions: () => request('/api/versions'),
  examples: () => request('/api/examples'),
  readCertificate(file) {
    const form = new FormData();
    form.append('file', file);
    return request('/api/certificate', { method: 'POST', body: form });
  },
  formCertificate: (body) => post('/api/certificate/form', body),
  hints: (body) => post('/api/hints', body),
  answer: (input, useLlm, autoItemBilling) =>
    post('/api/answer', { input, use_llm: useLlm, auto_item_billing: autoItemBilling }),
  startAgent(certificate, file) {
    const form = new FormData();
    form.append('certificate', JSON.stringify(certificate));
    if (file) form.append('file', file);
    return request('/api/agent', { method: 'POST', body: form });
  },
  agent: (jobId) => request(`/api/agent/${jobId}`),
};

export const won = (n) => `${Number(n).toLocaleString('ko-KR')}원`;

// 코드표 이름의 괄호·마침표 뒤 설명을 떼어 짧은 이름으로. 예: '도수치료 (5세대 …)' → '도수치료'
export const shortName = (label) => (label ?? '').split(' (')[0].split('. ')[0];
