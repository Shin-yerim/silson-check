# 검색·답변 모듈 (`retrieval/`)

담당: 최윤지. 기록 모양의 정본은 `schemas.py`, 흐름 약속은 `CONTRACT.md` 3장이에요. 이 문서는 화면·API에서 `answer()`를 부를 때 알아야 할 것만 적어요. 2026-10-28에 실제 호출로 확인했어요.

## 입구

```python
from retrieval.pipeline import answer
answer(user_input: UserInput, config: ExperimentConfig) -> Answer   # 동기 함수, 한 번에 한 질문
```

- 화면·API는 직접 부르지 않고 `app/core.py`의 `get_answer(ui, use_real)`를 거쳐요.
- API(`api/service.py`의 `answer()`)는 그 결과를 `core.answer_view()`로 화면용 dict로 바꿔요.
- 설정은 늘 아래 `FINAL_CONFIG`예요(`app/core.py`, 테스트의 `FINAL`과 같음).

```python
ExperimentConfig(config_id="final", title="Hybrid + 판·시행일 필터 + 별칭 + 규칙표 계산", retrieval="hybrid",
                 index_layers=["policy", "fss_standard", "fss_case", "notice"], version_filter=True, date_filter=True,
                 aliases=True, calc="rule_table")   # model 기본값 gpt-4o-mini = 답변 초안 모델
```

## 호출 예시

```python
from datetime import date
from schemas import Certificate, CoverageItem, HistoryItem, UserInput, VisitInfo, mask_pii
from retrieval.pipeline import answer
from app.core import FINAL_CONFIG   # main의 app/core.py (#41)

ui = UserInput(
    question=mask_pii("어깨 체외충격파 10만원 냈는데 얼마 받을 수 있나요?"),
    pii_masked=True,                                      # 필수. False면 ValueError
    certificate=Certificate(insurer="KB손해보험", product_name="KB손보 실손의료비보장보험(무배당)(24.01)",
                            contract_date=date(2025, 2, 15), source="form", masked=True,
                            coverages=[CoverageItem(code="three_nonbenefit")]),
    visit=VisitInfo(visit_date=date(2026, 9, 8), visit_type="outpatient", treatment="eswt", cause="disease",
                    body_parts=["shoulder"], cost_krw=100000, billing_category="nonbenefit"),
    history=[],                                           # None = 모름, [] = 이전 치료 없음
)
a = answer(ui, FINAL_CONFIG)
a.model_dump(mode="json")   # JSON으로 보낼 때
```


## INPUT: `UserInput` (모든 기록은 `extra="forbid"`: 약속에 없는 칸이나 잘못된 코드는 만들 때 `ValidationError`)

| 알고 싶은 것 | 넣는 곳 | 메모 |
|---|---|---|
| 질문 | `question` | `mask_pii()`로 가린 문장. `pii_masked=True` 필수 |
| 보험 세대·판 | `certificate.product_name`의 판 표시(예: `(24.01)`) 또는 판매 기간 | **세대 칸은 없어요.** 판 목록(`data/processed/policy_versions.json`)에서 판을 고르고 세대도 거기서 정해요. 판을 못 고르면 `ASK_VERSION_LABEL`·`ASK_CERTIFICATE`로 되물어요. 질문 문장에서는 뽑지 않아요 |
| 보험사 | `certificate.insurer` | KB손해보험이 아니면 `out_of_scope`(`OOS_INSURER`) |
| 계약일·재가입일 | `certificate.contract_date`, `rejoin_date` | 약관 '연간' 기간 계산에 써요 |
| 담보 | `certificate.coverages` (`CoverageItem.code`) | `None` = 모름, `[]` = 담보 없음 |
| 진료일 | `visit.visit_date` | 없으면 시행일 필터 없이 검색하고 계산은 되묻기 |
| 통원·입원 | `visit.visit_type` | 입원은 계산이 `out_of_scope`(`OOS_INPATIENT`)를 돌려줘요. 이때도 검색·LLM은 돌아요 |
| 치료 종류 | `visit.treatment` (`TreatmentCode`) | 같은 날 다른 치료는 `visit.items` (`VisitItem`) |
| 진료비 | `visit.cost_krw` | 본인이 실제로 낸 금액(원) |
| 영수증 칸 | `visit.billing_category` | `benefit`/`nonbenefit` |
| 부위·질환·원인·중증 | `visit.body_parts`, `disease`, `disease_text`, `cause`, `severity` | 5세대는 `severity`로 특별약관 1·2를 나눠요 |
| **치료 횟수** | `history: list[HistoryItem]` | **횟수 칸은 없어요.** 이전 치료를 날짜별로 넣으면 계산이 약관 연간·금감원 연간을 따로 세요. `paid_krw=None`이면 보상받은 것으로 세고 화면 문장에 그 사실을 적어요 |

## OUTPUT: `Answer`

실제 호출(팀 정답 Q19 입력)의 JSON을 줄였어요. `...`는 생략한 부분이에요.

```json
{
  "question": "...", "config_id": "final", "item_id": null, "run_id": null,
  "doc_id": "KB_4G_2401",
  "shown_status": "computed", "shown_amount_krw": 70000,
  "layers": [
    {"layer": "policy_amount",
     "text": "약관상 예상 금액은 70,000원이에요.\n계산: 100,000 - max(30,000, 30,000)\n본인이 낸 100,000원에서 공제금액 30,000원을 빼요. ...\n약관 보험연도(2026-02-15~2027-02-14) ... 이번 치료는 1회째 ...\n이 내용은 약관 제3조에 ... [약관 인쇄 78쪽]",
     "citations": [{"doc_id": "KB_4G_2401", "page_pdf": 79, "page_printed": "78", "article": "...", "quote": "...", "layer": "policy", "chunk_id": "KB_4G_2401-p079-02"}]},
    {"layer": "public_caution",
     "text": "규칙표 요약: 7/1 이후 체외충격파라 금감원 분쟁조정기준(적응증·횟수·금기증)도 함께 봐야 해요\n체외충격파 치료는 연간 12회 이내로 ... [체외충격파 치료 관련 실손보험금 분쟁조정기준 · 3. ㈏ 치료횟수·방법]",
     "citations": [{"doc_id": "FSS_ESWT_2607", "page_pdf": 1, "layer": "fss_standard", "...": "..."}]},
    {"layer": "unknown",
     "text": "...\n보험사의 의료자문과 내부 심사 결과는 이 서비스가 알 수 없어요. 실제 지급액은 심사에 따라 달라질 수 있어요.\n찾아본 범위: ... (진료일 2026-09-08 기준).",
     "citations": []}
  ],
  "calc": {"amount_status": "computed", "amount_krw": 70000, "formula": "100,000 - max(30,000, 30,000)",
           "deductible_krw": 30000, "coverage": "three_nonbenefit", "reason": null,
           "warnings": ["FSS_ESWT_APPLIES"], "ask_back": ["ASK_BODY_PART", "ASK_DISEASE"],
           "evidence": [{"doc_id": "KB_4G_2401", "page_pdf": 79, "page_printed": "78",
                         "article": "비급여 실손의료비 특별약관 제3조 (3)3대비급여 <표1>", "quote": "1회당 3만원과 보장대상의료비의 30% 중 큰 금액", "...": "..."}],
           "rule_ids": ["..."],
           "counters": [{"counter_group": "G4_3NB_MSK", "period": "policy_year", "period_start": "2026-02-15", "period_end": "2027-02-14",
                         "used_count": 0, "count_limit": 50, "used_amount_krw": 0, "amount_limit_krw": 3500000,
                         "next_review_at": 11, "body_part": null, "assumed_paid_count": 0}]},
  "ask_back": ["ASK_BODY_PART", "ASK_DISEASE"],
  "ask_back_text": "어느 부위를 치료했나요? 예: 어깨, 팔꿈치, 무릎, 발목 진단받은 질환명을 알려 주세요. 예: 석회성 건염, 족저근막염",
  "search_scope": {"reference_date": "2026-09-08", "doc_id": "KB_4G_2401", "layers": ["..."], "doc_ids_searched": ["..."], "top_k": 5,
                   "retrieved": [{"rank": 1, "chunk_id": "KB_4G_2401-p079-02", "doc_id": "KB_4G_2401", "layer": "policy", "page_pdf": 79, "page_pdf_end": null, "score": 0.028}]},
  "disclaimer": "모든 금액은 약관 기준 예상치예요. 실제 지급액은 보험사 심사 결과에 따라 달라질 수 있어요.",
  "created_at": "2026-10-28T05:41:...Z",
  "usage": {"prompt_tokens": 4440, "completion_tokens": 287, "latency_ms": 19466}
}
```

**화면에 필요한 값이 있는 곳**

| 화면 항목 | 칸 |
|---|---|
| 예상 보험금 | `shown_amount_krw`. `shown_status == "computed"`일 때만 값이 있어요 |
| 계산 근거 | `calc.formula`, `calc.evidence`(조항·쪽·짧은 원문), `calc.counters`(한도·횟수 현황). ① 글에도 사람이 읽는 식·현황이 들어 있어요 |
| 약관·기준 출처 | `layers[].citations`. 쪽은 `page_printed`(인쇄 쪽)가 있으면 그것을, 없으면 `page_pdf`를 보여 줘요 |
| 심사·공개 기준 주의점 | `public_caution` 글, `calc.warnings`(코드는 `schemas.WARNING_INFO`) |
| 추가 확인 사항 | `ask_back`·`ask_back_text`. **`computed`여도 올 수 있어요**(예: 부위·질환을 알면 금감원 기준 확인이 가능). `ask_back_text`는 문장을 공백 하나로 이어요 |
| 확인할 수 없는 것 | `unknown` 글. 끝에 붙는 '찾아본 범위: …'는 `app/core.py`의 `SCOPE_RE`가 떼고 `search_scope`로 따로 보여 줘요 |

**금액 상태별 모양 (실제 호출 확인)**

| 상태 | `calc` | `search_scope` | LLM | 확인한 입력 |
|---|---|---|---|---|
| `computed` | 있음 | 있음 | 부름 | Q19: 70,000원 |
| `needs_input` | 있음, `ask_back` 필수 | 있음 | 부름 | Q25: 진료일·증권 모름 → ② 정부 원문 일반 기준 3개 |
| `not_covered` | 있음, `reason` 필수 | 있음 | 부름 | Q13: `NC_GEN5_NONSEVERE_EXCLUDED` |
| `not_calculated` | 있음, `reason` 필수 | 있음 | 부름 | (정답 Q12, 이번에 호출 안 함) |
| `out_of_scope` (판·보험사·주제) | **None** | **None** | 안 부름 | Q28 주제 밖, Q29 타사 |
| `out_of_scope` (입원) | 있음 | 있음 | 부름 | (정답에 사례 없음) |

범위 밖이어도 `layers`는 늘 3개 층이에요.

## 예외와 실패 (화면·API 처리)

| 상황 | `answer()` 동작 | 지금 main의 처리(`app/core.py`, `api/main.py`) |
|---|---|---|
| `UserInput` 칸·코드 오류 | `answer()` 전에 `ValidationError` | API는 요청 본문 검증에서 422 |
| `pii_masked=False` | `ValueError` | API `service.masked_input()`이 서버에서 다시 가리고 True로 바꿔요 |
| 계산 범위 밖 | `CalcNotSupported`·`RuleTableError`(검색·LLM 전에) | `get_answer()`가 계산만 흐름(`app/demo_answer.py`)으로 답해요 |
| `OPENAI_API_KEY` 없음 | `openai.OpenAIError`(검색 임베딩에서) | **계산만 흐름으로 바뀌지 않아요.** Streamlit은 오류 문구, API는 500이에요. `/api/health`의 `llm_available`은 import 성공만 보므로 키가 없어도 true예요 |
| 검색 오류(네트워크·Chroma) | 예외가 그대로 올라가요 | Streamlit 오류 문구 / API 500 |
| 검색 결과 없음 | 계산 근거 조항은 그대로 근거 후보에 넣어 답해요. 약관 근거가 하나도 없으면 ①에 '직접 근거를 찾지 못했어요' | 정상 응답 |
| 답변 초안 LLM 오류·시간 초과 | 예외가 그대로 올라가요 | Streamlit 오류 문구 / API 500 |
| 의미 검증 오류·시간 초과 | **그 문장만 빼요(Fail-Closed).** 예외는 올라가지 않아요 | 정상 응답(설명 문장이 적어짐) |

## 실행·비용·시간

- **필요한 파일:** `data/processed/chunks.jsonl`(564개 조각, 10/28 main `7486c2b` 기준, 저장소에 있음), `.env`의 `OPENAI_API_KEY`
- **첫 실행:** 벡터 색인 `chroma_db/`는 저장소에 없어요(`.gitignore`). 처음 `answer()`를 부르면 조각 전체를 `text-embedding-3-small`로 임베딩해 만들어요. 그 뒤에는 `chunks.jsonl`이 바뀔 때만 다시 만들어요.
- **호출 수:** `answer()` 1회 = 질문 임베딩 1회 + 답변 초안 1회(`config.model`) + 의미 검증 N회(`SILSON_VERIFIER_MODEL`)
  - N은 검증에 오른 초안 문장 수예요. 팀 정답 26문항 기준 0~7회, 평균 약 3.3회
  - 범위 밖(판·보험사·주제)은 0회예요
- **시간:** 10/28 실제 호출에서 답변 1개에 7~20초 걸렸어요(검증 호출은 순서대로).
- **`usage`:** 토큰은 답변 초안 LLM만 세요. 의미 검증 토큰은 들어 있지 않아요. `latency_ms`는 전체 시간이에요.
- **테스트:** `python -m unittest retrieval.test_pipeline retrieval.test_search` (가짜 LLM·가짜 임베딩, 비용 없음)

## 환경변수 (`.env`)

| 이름 | 필수 | 설명 |
|---|---|---|
| `OPENAI_API_KEY` | 검색·LLM 답변에 필요 | 없으면 위 표처럼 `OpenAIError`예요. 계산만 쓰려면 화면의 LLM 스위치를 끄거나 API에 `use_llm=false`를 보내요 |
| `SILSON_VERIFIER_MODEL` | 아니요 | 의미 검증 모델. 비우면 `gpt-4o-mini`(최종). 답변 초안 모델(`ExperimentConfig.model`)과 따로 정해요. 기본 temperature만 받는 추론 모델(`gpt-5*`·`gpt-6*`·`o1`·`o3`·`o4`)에는 `temperature`를 보내지 않아요(`verifier_llm_kwargs()`) |

## 의미 검증이 지키는 것 (요약)

- 초안 문장을 하나씩 독립으로 검증해요. 모델은 그 요청에 실제로 있는 원문 구간 ID만 고를 수 있어요(출처별 목록).
- 모델이 `supported`라고 해도 Python이 다시 확인해요.
  - 인용 구간 원문에 주장의 조건·숫자·치료가 있는지
  - 진료일·세대·판에 맞는지
  - 미래 회차 조건을 지금의 조건처럼 쓰지 않았는지
- 개인 사실(부위·금액·치료)은 입력과, 개인 횟수 판단(기준 초과 등)은 계산 경고와 대조해요. 일반 약관·기준 원문은 인용하지 않아요.
- 앞 문장이 빠지면 그 문장에 기대는 문장('이는…', '따라서…')도 빼요. 앞 문장이 모두 빠져 첫 문장이 된 문장은 이어 주는 말을 떼요.
- 근거 번호를 지운 뒤 라벨만 남은 조각('(확인할 수 없는 사항: )')과, ③에서 대상 없이 "확인할 수 없는 사항입니다", "이와 관련된 정보는 확인할 수 없습니다"라고만 하는 문장은 빼요. ③의 다른 LLM 문장은 의미 검증 대상이 아니라서, ①·②나 ③에 내용이 적은 다른 형태의 문장이 남을 수 있어요.
- 정보 부족(`needs_input`)이어도 판·담보(증권 가입 확인)·진료일·통원·치료·영수증 칸이 정해지고 규칙표에 `verified` 공제 줄이 있으면, ①에 코드가 "이 치료에 적용되는 약관의 공제 기준은 '…'이에요. 금액은 필요한 정보를 받은 뒤 계산해요."를 붙이고 그 약관 쪽을 인용해요(`deductible_guidance()`). 지급 여부·금액은 말하지 않아요.
