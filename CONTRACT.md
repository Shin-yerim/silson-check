# 실손Check 데이터 형식 약속

> **상태:** 초안 v0.7 (2026-10-28 · v0.6은 10-27 · v0.5는 10-23 밤 · v0.4는 같은 날 · v0.3은 10-22 저녁 · v0.2는 같은 날 낮 · v0.1은 10-21) · 팀 검토 전 · 작성 정재우
> **v0.7에서 바뀐 것:** 규칙 종류 `benefit_criteria`와 주의 코드 `HIRA_SPINE_MRI_CRITERIA`를 더했어요(10/28 팀 결정 B: 근골격 MRI). 척추 MRI면 금액은 그대로 두고 심평원 척추 MRI 급여기준 고시를 ②층 주의와 근거로 붙여요. 영수증 급여 칸 MRI는 계산을 멈추지 않고 `NCALC_BENEFIT_OUTPATIENT`로 답해요(4.8, 10장 23번). 새 코드만 더해 기존 기록은 그대로예요.
> **v0.6에서 바뀐 것:** 약관 자동 수집 에이전트용 기록 2개를 더했어요. `FetchedPolicy`(가져온 약관 PDF와 표지 정보, 화면·연결 → 데이터)와 `AgentRun`(진행 상황, 화면에 보임), 단계 코드 `AgentStage`(8장). 기존 기록은 그대로예요(4.12, 3장 끝).
> **v0.5에서 바뀐 것:** 입력 정리가 내놓는 `ExtractedInput`에 질병 코드 `disease`를 더했어요. v0.4는 '입력 정리가 단순 피로를 코드로 바꾼다'고 적었지만 그 코드를 담을 칸이 없었어요. 주제 밖 질문은 `answer()`가 질문 문장으로 판정해 `OOS_TOPIC`으로 답해요(#22의 키워드 판정, 3장·10장 22번, 정답 Q28). 횟수 현황(`CounterStatus`)은 기간 코드로 답변 층을 나눠요(약관 보험연도 = ①, 금감원·복지부 기간 = ②, 4.8).
> **v0.4에서 바뀐 것:** 질병 코드 `simple_fatigue`(단순한 피로·권태, 약관 면책 판정용)와 규칙 종류 `excluded_simple_fatigue`를 더했어요. 질문 문장의 '피곤해서', '피로 풀려고' 같은 말은 입력 정리가 이 코드로 바꿔 화면에서 확인받아요(정답 Q17).
> **v0.3에서 바뀐 것:** 세대 1~5 허용(증권만으로 1~3세대 판정), 질문 문장에서 칸을 뽑는 `ExtractedInput`, 사유 코드 2개(`NCALC_MANAGED_UNCONFIRMED`·`NCALC_OUT_OF_CALC_RANGE`), 4세대 일반 비급여 통원·5세대 중증 통원 규칙 줄, 쪽 번호·판매 기간·상품코드를 팀 드라이브 파일 기준으로 확정, 정답을 팀용(`gold_team_v0.jsonl`)과 로컬용으로 분리. [호환 깨짐] 코드 이름 둘이 바뀌었어요: `GEN4_MANAGED_UNCONFIRMED` → `MANAGED_UNCONFIRMED`, 문서 id `FSS_ESWT_2606` → `FSS_ESWT_2607`.
> **v0.3 이후 글 수정(10/23, 칸·코드 변화 없음):** 5장 판 고르기 순서 정리(증권 → 보험사 → 판 이름 → 판매 기간 → 1~3세대 임시 규칙 → 되묻기)와 4.6 `status` 뜻, 4.8 표의 '7/1 이후 · 비급여'(5세대 비중증)·'7/1 이후 · 모름' 줄, 이력을 모를 때의 되묻기 규칙, 9장 정답 파일 이름, 10장 결정 표시(4·5·15번, 새 18·19번). 10/23 검수한 팀 정답에 맞췄어요.
> **금융위 5세대 Q&A 채택(10/26):** 규칙 종류 `covered_as_benefit`과 규칙표 줄 `FSC_G5_MANAGED_BENEFIT`을 더해 7/1 이후 5세대 급여 도수치료를 `NCALC_BENEFIT_OUTPATIENT` + `DOSU_MANAGED_BENEFIT`로 바꿨어요(4.8 표, 10장 4번). 화면에 보이는 사유·주의 문장(8장)에서 '(금융위 Q&A 2번)'·'(팀 README 주의 3)' 같은 근거 메모를 뺐어요. 근거는 문장이 아니라 `CalcResult.evidence`의 `doc_id`·쪽으로 보여요.
> **처음 읽는 분께:** 0장(한눈에 보기)과 2장(기본 규칙)만 먼저 읽고, 4장에서는 자기 역할이 만들거나 받는 기록만 찾아 읽으세요. 나머지는 필요할 때 봐요.
> **정본은 `schemas.py`예요.** 이 문서는 설명서라서, 둘이 다르면 `schemas.py`가 맞고 이 문서를 고쳐요.
> **바꾸는 순서:** 디스코드에 한 줄 → `schemas.py`와 이 문서를 같은 PR에서 고침 → `python schemas.py` 통과 → 그 기록을 받아 쓰는 역할이 확인 → 합치기 (9장)

## 0. 한눈에 보기

- 역할 사이에 넘겨주는 기록은 8개예요.
  - 데이터·증권이 만드는 것: 판 목록 `PolicyVersion`, 조문 조각 `Chunk`, 증권 `Certificate`
  - 화면과 흐름이 만드는 것: 계산 입력 `CalcInput`
  - 규칙·계산이 만드는 것: 규칙표 `RuleRow`, 계산 결과 `CalcResult`
  - 검색·답변이 만드는 것: 답변 `Answer`
  - 평가가 만드는 것: 정답 `GoldItem`
  - 이 밖에 입력·평가용 보조 기록이 있어요.
- `python schemas.py`를 돌리면 여덟 가지를 점검해요.
  - 예시 34개가 약속을 지키는지
  - 틀린 기록 14가지가 막히는지
  - 규칙표·별칭 CSV 예시가 읽히는지 (빈칸·겹치는 줄·엑셀식 날짜는 막히는지)
  - Chroma 필터와 파이썬 필터가 같은 결과를 내는지
  - 근거 쪽 비교가 맞는지
  - 원 미만 버림·개인정보 가림·같은 날 항목 합치기 도우미가 맞는지
  - LLM 출력 모양 3개가 strict 조건을 만족하고, 1~3세대 판을 판 목록에 넣을 수 있는지
  - 이 문서의 4.7 규칙표 예시·8장 코드표·머리말 버전이 `schemas.py`와 같은지
- 꼭 지킬 다섯 가지
  1. `None`은 '모름', 빈 목록 `[]`은 '없음'이에요. 모르는 칸은 짐작하지 않고, 그 칸이 결과를 바꿀 때 되묻기 코드로 돌려줘요(이력은 4.8).
  2. 날짜는 `2026-09-10`, 금액은 원 단위 정수, 비율은 0~1이에요. 비율을 곱한 금액은 원 미만을 버려요.
  3. 근거는 문서 id와 PDF 쪽으로 적어요. 조각 id는 근거로 쓰지 않아요.
  4. 금액은 규칙·계산만 만들어요. LLM은 금액을 새로 만들지 않아요.
  5. 개인정보 칸은 기록에 아예 없고, 질문 문장은 가린 뒤(`pii_masked`)에만 LLM에 보내요. 약속에 없는 칸을 넣으면 오류가 나요.

## 1. 폴더와 파일

```text
silson-check/
├─ CONTRACT.md · schemas.py      공용. 바꾸면 리뷰 1명 이상
├─ requirements.txt · .env.example
├─ data/                         데이터·증권
│  ├─ raw/                       팀 드라이브 rag_4팀_데이터를 그대로 복사(약관/ 외부기준/ 분쟁사례/ 메타데이터 csv 3개). 팀 전체가 이 한 벌만 써요
│  ├─ processed/
│  │  ├─ documents.json          SourceDoc 목록
│  │  ├─ policy_versions.json    PolicyVersion 목록 (판 목록)
│  │  ├─ chunks.jsonl            Chunk
│  │  └─ aliases.csv             AliasRow (별칭 사전)
│  └─ *.py                       추출·청킹·증권 읽기·판 고르기
├─ retrieval/                    검색·답변 (색인, 검색, 답변, pipeline.py)
├─ rules/                        규칙·계산
│  ├─ rule_table.csv             RuleRow (규칙표)
│  ├─ calc.py
│  └─ test_calc.py
├─ eval/                         평가
│  ├─ gold/gold_team_v0.jsonl    GoldItem (팀 드라이브 자료만으로 만든 정답 30문항. 저장소에 올려요)
│  ├─ gold/local/                개인 작업용 정답·날것 질문 (저장소에 올리지 않아요. .gitignore)
│  ├─ configs/<config_id>.json   ExperimentConfig
│  ├─ runs/<run_id>/             answers.jsonl · scores.jsonl · summary.json
│  └─ metrics.py
├─ app/                          화면 (Streamlit)
├─ notebooks/                    개인 노트북 (이름_주제.ipynb)
├─ private/                      증권 원본 등 개인정보 (.gitignore로 제외)
└─ members/
```

| 파일 | 담는 기록 | 만드는 역할 | 형식 |
|---|---|---|---|
| `data/processed/documents.json` | `SourceDoc` | 데이터·증권 | JSON 목록 |
| `data/processed/policy_versions.json` | `PolicyVersion` | 데이터·증권 | JSON 목록 |
| `data/processed/chunks.jsonl` | `Chunk` | 데이터·증권 | JSONL |
| `data/processed/aliases.csv` | `AliasRow` | 데이터·증권 | CSV |
| `rules/rule_table.csv` | `RuleRow` | 규칙·계산 | CSV |
| `eval/gold/gold_team_v0.jsonl` | `GoldItem` | 평가·화면 | JSONL |
| `eval/configs/*.json` | `ExperimentConfig` | 평가·화면 (검색 담당과 함께) | JSON |
| `eval/runs/<run_id>/answers.jsonl` | `Answer` | 평가·화면 (실행) | JSONL |
| `eval/runs/<run_id>/scores.jsonl` | `ItemScore` | 평가·화면 | JSONL |
| `eval/runs/<run_id>/summary.json` | `RunSummary` | 평가·화면 | JSON |

- `run_id`는 `날짜_config_id_순번`으로 지어요. 예: `20261023_final_01`.
- JSONL과 CSV는 `schemas.py`의 함수로 읽고 써요.
  - `read_jsonl(path, Chunk)`와 `write_jsonl(path, records)`
  - `load_rule_table(path)`와 `load_aliases(path)`
  - 이 함수들은 틀린 줄을 줄 번호와 함께 알려 줘요.
- `requirements.txt`에는 버전을 고정해요. 이 약속을 점검한 조합은 `pydantic==2.14.1`, `chromadb==1.5.9`, `langchain-chroma==1.1.0`, `langchain-openai==1.7.2`, `openai==3.8.0`, `kiwipiepy==0.24.0`이에요. BM25용 `rank_bm25`는 수업 venv 두 곳 모두에 없어서 꼭 넣어요. PDF·화면은 `pymupdf`, `pdfplumber`, `streamlit`이에요.

## 2. 기본 규칙

| # | 규칙 | 이유 |
|---|---|---|
| 1 | 칸 이름은 영어 snake_case, 뜻은 한국어로 적어요. 업무 용어와 코드는 8장 코드표에서 1:1로 맞춰요. | 같은 말을 사람마다 다르게 옮기지 않게 |
| 2 | 날짜는 ISO(`2026-09-10`), 금액은 원 단위 정수, 비율은 0~1(30%는 `0.3`)이에요. | '3만'·'30,000원'·'30%' 같은 표기가 섞이면 계산이 틀려요 |
| 3 | `None`은 모름, `[]`은 없음이에요. 예: 이력이 `None`이면 "물어봐야 함", `[]`이면 "처음 받는 치료". | 둘을 섞으면 되묻기를 건너뛰어요 |
| 4 | 치료·부위·담보·문서 층·주의·되묻기는 코드표의 값만 써요. 목록에 없는 값은 오류예요. | 오타가 조용히 '다른 치료'로 처리되지 않게 |
| 5 | 근거는 `doc_id` + `page_pdf`로 적고, `page_printed`와 `article`을 덧붙여요. 조각 id는 근거로 쓰지 않아요. | 조각 id는 청킹을 바꿀 때마다 바뀌어요 |
| 6 | '쪽'은 두 칸이에요. 채점에는 PDF 쪽(1부터) `page_pdf`를 쓰고, 화면에는 인쇄 쪽 `page_printed`를 보여요. 쪽이 없는 문서(HWP·txt)는 `page_pdf=1`이에요. | KB 약관은 두 번호가 1~2쪽 달라서, 섞이면 인용 정확도가 조용히 떨어져요 |
| 7 | 약속에 없는 칸은 막혀요(`extra="forbid"`). 증권 기록에는 이름·주민번호·증권번호 칸이 아예 없어요. | 오타와 개인정보가 함께 막혀요 |
| 8 | 규칙 숫자와 시행일은 코드에 직접 쓰지 않고, 근거 쪽과 함께 규칙표에 둬요. | 기준이 바뀌면 표 한 줄만 고치고 채점을 다시 돌려요 |
| 9 | 파일은 UTF-8이에요. JSONL은 한 줄에 기록 하나, CSV는 엑셀에서 'CSV UTF-8(쉼표로 분리)'로 저장해요. | 엑셀 기본 CSV(CP949)는 한글이 깨져요. 읽는 함수가 막아 줘요 |
| 10 | 모르는 칸은 추측해 채우지 않고 되묻기 코드로 돌려줘요. LLM도 금액과 코드를 지어내지 않아요. | 그럴듯한 오답이 가장 위험해요 |
| 11 | 비율을 곱한 금액은 원 미만을 버리고, 계산은 정수(또는 분수)로 해요. `ratio_amount(amount, ratio)`와 `copay_rate_amount(copay, insurer)`를 써요. 영수증 금액은 영수증에 찍힌 정수 그대로 받아요. | 약관에는 원 미만 규정이 없어요(두 판 모두 검색 0건). 금액 일치는 원 단위까지 같아야 해서 모두 같은 함수로 버려야 끝자리가 흔들리지 않아요. float 반올림은 1~300만 원에서 정수 계산과 15만 건이 달랐어요 |
| 12 | 질문·질환명은 LLM에 보내기 전에 `mask_pii()`로 가리고, 가린 문장만 기록해요. `UserInput.pii_masked`가 `true`인 입력만 흐름이 LLM에 보내요. | 증권은 칸을 없앴지만 질문 문장에는 이름·연락처가 들어올 수 있어요 |
| 13 | 실험 기록(`eval/runs/`)에는 합성 입력(정답 문항)만 남겨요. 실제 사용자의 질문·진료 정보는 세션이 끝나면 저장하지 않아요(v4 8.1). | 진료 정보는 민감정보예요 |
| 14 | 질문 문장에서 뽑은 값(`ExtractedInput`)은 화면이 "이렇게 이해했어요"로 보여 주고 사용자가 확인한 뒤에만 `UserInput`에 채워요. 채운 칸 이름은 `filled_from_text`에 남겨요. 질병 코드(`disease`, 예: 단순 피로 `simple_fatigue`)도 같아요. 세대·판은 문장에서 뽑지 않고 증권으로만 정해요. | 날것 질문에 되묻기만 돌려주면 도움이 안 되고, 뽑은 값을 그냥 믿으면 조용히 틀려요 |

## 3. 흐름과 함수 약속

질문 하나는 아래 순서로 지나가요. 화면과 평가는 같은 입구인 `answer()`를 불러요. 평가가 다른 입구로 들어가면, 점수가 좋아도 제품이 그만큼 좋다고 말할 수 없어요.

| # | 단계 | 함수 (파일) | 받는 것 | 돌려주는 것 | 담당 |
|---|---|---|---|---|---|
| 0 | 입력 정리 | `parse_question(question)` (`retrieval/pipeline.py`) | 질문 문장 | `ExtractedInput` (화면이 확인받은 뒤 `UserInput`에 채움) | 검색·답변 |
| 1 | 판 고르기 | `select_version(cert, versions)` (`data/versions.py`) | `Certificate`, `list[PolicyVersion]` | `VersionPick` | 데이터·증권 |
| 2 | 계산 입력 만들기 | `build_calc_input(user_input, pick, versions)` (`retrieval/pipeline.py`) | `UserInput`, `VersionPick` | `CalcInput` | 검색·답변 |
| 3 | 계산 | `calculate(calc_input, rules)` (`rules/calc.py`) | `CalcInput`, `list[RuleRow]` | `CalcResult` | 규칙·계산 |
| 4 | 검색 | `search(query, doc_id, visit_date, config)` (`retrieval/search.py`) | 질문, 판, 진료일, 설정 | `list[RetrievedChunk]` | 검색·답변 |
| 5 | 답변 | `answer(user_input, config)` (`retrieval/pipeline.py`) | `UserInput`, `ExperimentConfig` | `Answer` | 검색·답변 |
| 6 | 채점 | `score(item, answer)` (`eval/metrics.py`) | `GoldItem`, `Answer` | `ItemScore` | 평가·화면 |

- **증권 읽기:** 사진·PDF를 `Certificate`로 바꾸는 일은 `data/certificate.py`가 해요. 원본은 `private/`에만 둬요.
- **주제 밖 질문:** `answer()`가 판 고르기 전에 질문 문장으로 판정해요(`out_of_topic()`, #22). 다른 보험 상품(운전자·자동차·암·종신보험 등)이나 그 상품의 담보(벌금·교통사고처리지원금·진단금 등) 말이 있고 실손·의료비·치료 맥락이 없을 때만, 판 고르기·계산·검색·LLM 없이 `out_of_scope`·`OOS_TOPIC`으로 답해요(정답 Q28, 10장 22번). 계산 함수는 질문 문장을 보지 않아서 이것을 정할 수 없어요.
- **LLM 호출:** `answer()`와 입력 정리(`parse_question()`) 안에서만 해요. 모델·온도·seed는 `ExperimentConfig`에서 가져와요. `pii_masked=false`인 입력이 오면 LLM을 부르지 않고 오류를 내요(2장 12번).
- **개인정보 가리기:** 화면이 질문·질환명을 `mask_pii()`로 가리고 `pii_masked=true`로 넘겨요. 참고 구현은 번호(주민번호·전화·이메일·카드)만 잡으니, 이름은 '이름은 적지 마세요' 안내나 2-1 수업의 Presidio 방식으로 보완해요.
- **LLM 출력 모양:** 세 가지예요.
  - 답변 문장: `AnswerDraft`
  - 조항에서 숫자 뽑기(v4안): `ExtractedNumbers`
  - 질문 문장에서 칸 뽑기(입력 정리): `ExtractedInput`
  - 셋 다 기본값이 없고 모든 칸이 필수라, OpenAI strict 모드의 구조화 출력에 바로 쓸 수 있어요(`python schemas.py --json-schema AnswerDraft`). openai 3.8.0의 strict 변환(`additionalProperties: false`, 모든 칸 required)과 langchain-openai 1.7.2의 `with_structured_output(..., method="json_schema", strict=True)` 바인딩을 호출 없이 확인했어요(2026-10-22). 실제 호출도 확인했어요(2026-10-22, gpt-4o-mini-2024-07-18, 각 1회): 두 모양 모두 strict로 파싱됐고, `AnswerDraft`는 계산 결과의 금액(84,000원)을 그대로 옮겼으며 흐름이 `Answer`로 바꿔 검증을 통과했어요. 다만 프롬프트 v0에서는 ② 층(금감원 기준)을 빼먹고 반말로 답해서, 검색·답변 담당이 `prompt_version`을 올리며 손봐야 해요. `ExtractedNumbers`는 7개 중 5개만 규칙표와 맞았어요(3만 원 공제를 `cap_per_visit_krw`로, 부위당 6회를 `first_block_count`로 잘못 분류). 10장 1번(규칙표 계산)의 근거예요.
- **금액 문장:** 계산 결과가 있는 실험이면, 흐름이 `AnswerDraft`의 금액 칸을 `CalcResult`로 덮어써요. 금액 문장도 코드가 `CalcResult`로 만들어요.
- **되묻기 문장:** 코드표의 템플릿으로 만들어요(`ask_back_text(codes)`).
- **약관 자동 수집 에이전트(v0.6):** 판 고르기가 `OOS_VERSION`(목록에 없는 판)이면 `run_agent(certificate)`(`agent/run.py`, 화면·연결)가 아래를 차례로 불러요. 각 단계가 남기는 것은 기존 기록(`SourceDoc`·`PolicyVersion`·`Chunk`·`RuleRow`) 그대로예요(4.12).

  | 단계 | 함수 (파일) | 받는 것 | 돌려주는 것 | 담당 |
  |---|---|---|---|---|
  | 가져오기 | `fetch_policy_pdf(product_name, version_label)` · `accept_uploaded_pdf(file, certificate)` (`agent/fetch.py`) | 상품명·판 / 사용자가 올린 PDF | `FetchedPolicy` | 화면·연결 |
  | 읽기·등록 | `register_policy(fetched)` (`data/register.py`) | `FetchedPolicy` | 새 문서 id (예: `KB_4G_2510`). 문서·판 목록과 조각에 더함, `supported=true` | 데이터·증권 |
  | 규칙 자동 확인 | `draft_rules(doc_id)` (`rules/draft.py`) | 문서 id | `DraftCheck`(`passed`·`flagged`·`version_flags`). 통과하면 그 판 규칙 줄을 `rule_table.csv`에 `verified`·`checked_by=자동확인`으로 더함 | 규칙·계산 |

  - 자동 확인: 같은 세대 기존 판 규칙 줄마다 인용 문장이 새 PDF에 글자 그대로 있고 숫자가 같은지 봐요. 모두 통과하면 `ready`(금액까지), 하나라도 걸리면 `amount_on_hold`예요. 걸린 판의 규칙 줄은 `rule_table.csv`에 넣지 않고 따로 둬서(예: `rules/drafts/KB_4G_2510.csv`), 계산은 규칙 줄이 없을 때처럼 `NCALC_OUT_OF_CALC_RANGE`로 답하고 근거·주의점은 그대로 나와요. 새 사유 코드는 만들지 않아요.
  - 금액은 여전히 규칙표와 계산 코드로만 나와요. LLM은 규칙 숫자를 만들지 않아요.

## 4. 기록 정의

표의 '필수'는 값이 꼭 있어야 하는 칸이에요. 나머지는 비워 두면 `None`(모름)이에요. 칸의 자세한 제약은 `schemas.py`가 정본이에요.

### 4.1 원문 문서 `SourceDoc`와 판 목록 `PolicyVersion`

`SourceDoc`은 검색 대상이 되는 원문 문서 하나예요(`data/processed/documents.json`).

| 칸 | 형식 | 필수 | 뜻 |
|---|---|---|---|
| `doc_id` | 문자열 | ✔ | 문서 id. 대문자·숫자·밑줄. 예: `KB_4G_2602`, `FSS_ESWT_2607`. **한 번 정하면 바꾸지 않아요** (정답 근거가 깨져요) |
| `title` | 문자열 | ✔ | 문서 제목 |
| `layer` | 코드 | ✔ | 문서 층 (`policy`·`fss_standard`·`fss_case`·`guideline`·`notice`) |
| `issuer` | 문자열 | ✔ | 발행 기관 |
| `issued_date` | 날짜 | | 발행일 |
| `effective_from` · `effective_to` | 날짜 | | 이 기간의 진료분에 적용해요(양 끝 포함). 약관·사례는 비워요 |
| `file` | 문자열 | ✔ | 저장소 안 경로. 예: `data/raw/KB_4G_2602.pdf` |
| `source_url` | 문자열 | | 받은 곳 |
| `pages` | 정수 | | PDF 쪽 수 |
| `page_offset` | 정수 | | 인쇄 쪽 = PDF 쪽 − `page_offset`. 대조용 파일 기준으로 4세대 26.02는 1, 5세대 26.09는 2 |
| `note` | 문자열 | | 메모 |

`doc_id`는 `{기관}_{종류}_{연월 YYMM}`으로 지어요. 약관은 `KB_{세대}G_{판}`이에요.

| doc_id (제안) | 문서 | 층 | 적용 시작 |
|---|---|---|---|
| `KB_4G_2401` | KB 4세대 24.01판 약관 | policy | (판으로 거름) |
| `KB_4G_2602` | KB 4세대 26.02판 약관 | policy | (판으로 거름) |
| `KB_5G_2607` | KB 5세대 26.07판 약관 (메인) | policy | (판으로 거름) |
| `FSS_MANUAL_2601` | 금감원 도수치료 분쟁해결기준 | fss_standard | 2026-01-16 |
| `FSS_ESWT_2607` | 금감원 체외충격파 분쟁조정기준 (txt, 시행 7/1) | fss_standard | 2026-07-01 |
| `FSS_ESWT_PR_2606` | 금감원 보도자료 (체외충격파 기준, 6/24, txt) | notice | 2026-07-01 |
| `FSS_MANUAL_2601` | 금감원 도수치료 분쟁해결기준 (txt) | fss_standard | 2026-01-16 |
| `MOHW_MANUAL_PR_2607` | 복지부 보도자료 (도수치료 관리급여 시행, 7/1 배포, txt) | notice | 2026-07-01 |
| `MOHW_MANUAL_QA_2607` | 복지부 도수치료 급여기준 질의응답 (txt, 39개 중 Q1·2·4·7~14 발췌) | notice | 2026-07-01 |
| `FSS_CASE_072` · `FSS_CASE_099` · `FSS_CASE_128` · `FSS_CASE_157` | 금감원 분쟁조정사례 4건 (txt) | fss_case | (날짜로 안 거름) |
| `FSC_GEN5_QA_2605` | 금융위 5세대 실손 출시 Q&A (원본 PDF, 5/6 발표, 2번: 비중증 제외, 6번: 관리급여) | notice | 2026-07-01 |

`file`은 팀 드라이브 폴더 구조 그대로예요(예: `data/raw/약관/KB_실손의료비보장보험_5세대_20260701_25369_메인.pdf`, `data/raw/외부기준/금감원_분쟁조정기준_20260701_체외충격파.txt`). 외부기준·분쟁사례는 쪽이 없는 txt라 `page_pdf=1`이에요. 복지부 질의응답 발췌본에는 Q25(F항·95%)가 없어서 95%의 근거는 복지부 보도자료로 적어요. `FSC_GEN5_QA_2605`(`data/raw/외부기준/금융위_QnA_20260506_5세대실손출시.pdf`)는 A4 한 쪽에 원문 2쪽이 좌우로 붙은 원본 PDF라, `page_pdf`는 PDF 쪽이고 `page_printed`는 인쇄 쪽이에요(6번은 PDF 4쪽·인쇄 6쪽). 5세대 설명 자료라 5세대에만 근거로 써요(10장 4번).

`PolicyVersion`은 약관 판 하나예요(`data/processed/policy_versions.json`). 판 고르기에 써요.

| 칸 | 형식 | 필수 | 뜻 |
|---|---|---|---|
| `doc_id` | 문자열 | ✔ | `SourceDoc.doc_id`와 같은 값 |
| `insurer` | 문자열 | ✔ | 기본 `KB손해보험` |
| `line` | 문자열 | ✔ | 상품 계열. 기본 `실손의료비보장보험`. 계열이 다르면 판 이름이 같아도 쪽 번호가 달라요 |
| `product_name` | 문자열 | ✔ | 표지의 상품명. 예: `KB손보 실손의료비보장보험(무배당)(26.02)` |
| `version_label` | 문자열 | ✔ | 판 이름 `YY.MM` |
| `generation` | 1~5 | ✔ | 세대. 1~3세대 판도 `supported: false`로 넣어 증권만으로 세대를 판정해요 |
| `product_code` | 문자열 | | 표지의 보종 코드 |
| `sale_from` · `sale_to` | 날짜 | | 판매 기간 (KB 상품공시실의 판매기간 칸). 판매가 끝난 판은 `sale_to`를 비우지 않아요(아래) |
| `supported` | 참/거짓 | ✔ | 이번 범위에서 답하는 판인지 |
| `search_pages` | 쪽 범위 목록 | | 검색 대상 쪽(보험금 청구 안내·보통약관·실손 특약). 한 범위는 `start`·`end`(PDF 쪽, 양 끝 포함). v4 기준 5세대 약 61쪽, 4세대 각 약 45쪽 |
| `coverages_offered` | 담보 코드 목록 | | 이 판에 있는 담보 |

- **4·5세대 KB 판은 등록한 판만 목록에 넣어요(10/30 팀 결정).** 목록에 없는 판은 미리 `supported: false`로 넣지 않고, 화면의 '약관 가져오기'로 등록해요(`supported: true`). 미리 넣으면 '약관 가져오기' 버튼이 나오지 않아요(버튼은 판 이름이 목록에 없을 때만 나와요). 목록에 없어도 대신 답하지 않아요. 상품명에 판 이름이 있으면 `OOS_VERSION`이고, 계약일만 있으면 어느 판의 판매 기간에도 들지 않아 `ASK_VERSION_LABEL`로 되물어요(예: 26.09판 가입자). 1~3세대 판은 지금처럼 `supported: false`로 넣어요(5장 6번, 10장 15번).
- **판매가 끝난 판의 판매 끝 날짜(`sale_to`)는 비우지 않아요.** 판매 기간으로 판을 고를 때(5장 5번) 끝 날짜가 비면 그 판이 아직 판매 중인 것처럼 읽혀, 9월 계약이 26.07판(판매 2026-08-31까지)으로 계산될 수 있어요. 지금 코드는 `sale_from`·`sale_to`가 둘 다 있는 판만 판매 기간으로 고르고, 끝 날짜가 빈 판은 판 이름으로만 골라요. '약관 가져오기'로 등록할 때 끝 날짜를 못 읽으면 등록은 하되 판 목록 비고와 등록 결과에 알려요(`data/register.py`).
- **판매 기간·상품코드는 팀 `메타데이터_약관버전.csv` 그대로예요.** 24.01(24270) 2024-01-01~03-31, 26.02(25091) 2026-02-01~04-30, 26.07(25369) 2026-07-01~08-31. 검색 대상 쪽(`search_pages`)은 `약관_검색범위.csv`의 '포함' 줄이에요. 대조용 파일(25092·25478)과 쪽이 같았어요.

### 4.2 조문 조각 `Chunk`

검색 단위예요. 조문·표·문답 하나가 조각 하나예요(`data/processed/chunks.jsonl`).

| 칸 | 형식 | 필수 | 뜻 |
|---|---|---|---|
| `chunk_id` | 문자열 | ✔ | `{doc_id}-p{쪽 3자리}-{순번 2자리}`. 예: `KB_4G_2602-p079-01` |
| `doc_id` | 문자열 | ✔ | 문서 id |
| `text` | 문자열 | ✔ | 조각 본문 |
| `layer` | 코드 | ✔ | 문서 층 (문서 목록과 같아야 해요) |
| `generation` · `version_label` | 4/5 · 문자열 | 약관만 ✔ | 약관 조각의 세대와 판 |
| `section` | 문자열 | | 보통약관·특별약관 이름. 예: `비급여 실손의료비 특별약관` |
| `article` | 문자열 | | 조항 표시. 예: `제3조(보장종목별 보상내용) 3대비급여`, `Q11` |
| `page_pdf` · `page_pdf_end` | 정수 | `page_pdf` ✔ | PDF 쪽 범위. 한 쪽이면 `page_pdf_end`는 비워요 |
| `page_printed` | 문자열 | | 인쇄된 쪽 번호 그대로. 예: `"78"` |
| `effective_from` · `effective_to` | 날짜 | | 기준·안내 조각의 적용 기간. 약관 조각은 비워요(판으로 거름) |
| `chunk_type` | `text`·`table`·`qa` | | 기본 `text` |

Chroma에 넣을 때는 `chunk.to_chroma_metadata()`를 써요. 이유는 6장에 있어요.

```python
from langchain_core.documents import Document
docs = [Document(page_content=c.text, metadata=c.to_chroma_metadata()) for c in chunks]
```

### 4.3 별칭 사전 `AliasRow`

사용자가 쓰는 말을 약관 용어로 넓혀 검색해요(`data/processed/aliases.csv`). 5세대 약관은 도수치료를 '근골격계 이학요법치료'로 써서, 별칭이 없으면 BM25가 5세대 조항을 놓쳐요.

```csv
term,treatment,expand_to,generation,note
도수,manual_therapy,도수치료;근골격계 이학요법치료,,5세대 약관은 '근골격계 이학요법치료'로 씀
충격파,eswt,체외충격파치료;체외충격파,,
증식,prolotherapy,증식치료;근골격계 이학요법치료,,
엠알아이,mri,자기공명영상진단;MRI,,
산정특례,,산정특례대상질환;중증,5,5세대 중증·비중증을 가르는 말
```

`expand_to`는 세미콜론(;)으로 나눠요. 전체 예시는 `schemas.py`의 `ALIAS_EXAMPLE_CSV`에 있어요.

### 4.4 증권 `Certificate`

증권에서 4항목만 받아요: 상품명, 가입일·재가입일, 담보, 가입금액. 이름·주민번호·증권번호·주소 칸은 아예 없어요.

| 칸 | 형식 | 필수 | 뜻 |
|---|---|---|---|
| `insurer` | 문자열 | ✔ | 보험사 |
| `product_name` | 문자열 | | 상품명. 판 이름(예: `(26.02)`)이 들어 있으면 그것으로 판을 골라요 |
| `contract_date` | 날짜 | | 처음 가입한 날 |
| `rejoin_date` | 날짜 | | 가장 최근 재가입일 |
| `coverages` | `CoverageItem` 목록 | | `None` = 모름, `[]` = 담보 없음 |
| `source` | `upload`·`form` | ✔ | 증권 파일에서 읽었는지, 양식에 직접 넣었는지 |
| `masked` | 참/거짓 | ✔ | 개인정보를 가렸는지. `upload`면 `true`여야 해요(아니면 오류) |

`CoverageItem`은 증권의 담보 한 줄이에요.

| 칸 | 형식 | 필수 | 뜻 |
|---|---|---|---|
| `code` | 담보 코드 | ✔ | 8장 `CoverageCode` |
| `printed_name` | 문자열 | | 증권에 찍힌 담보명 그대로 |
| `annual_limit_krw` | 원 | | 연간(또는 입원) 가입금액 |
| `outpatient_cap_krw` | 원 | | 통원 1회 또는 1일당 가입금액. 예: `200000` |
| `outpatient_cap_basis` | `per_visit`·`per_day` | | 4세대는 1회당, 5세대 비중증은 1일당 |

### 4.5 사용자 입력 `UserInput`

화면이 흐름 전체에 넘기는 입력이에요. **정답(`GoldItem.input`)도 이 모양 그대로예요.** 그래서 평가가 제품과 같은 입구로 들어가요.

| 칸 | 형식 | 필수 | 뜻 |
|---|---|---|---|
| `question` | 문자열 | ✔ | 사용자 질문 |
| `certificate` | `Certificate` | | 증권 |
| `visit` | `VisitInfo` | ✔ | 이번 진료 (빈칸이 많아도 돼요) |
| `history` | `HistoryItem` 목록 | | 이전 치료. `None` = 모름, `[]` = 없음 |
| `pii_masked` | 참/거짓 | | 질문·질환명의 개인정보를 가렸는지. 기본 `false`, 화면이 가린 뒤 `true`. 정답은 합성 입력이라 `true` |
| `filled_from_text` | 문자열 목록 | | 양식이 아니라 질문 문장(`ExtractedInput`)에서 뽑아 채운 칸 이름. 예: `["visit.treatment", "visit.cost_krw"]` |

`VisitInfo`는 이번 진료 한 건이에요.

| 칸 | 형식 | 뜻 |
|---|---|---|
| `visit_date` | 날짜 | 진료일. 7/1 전후 판단과 시행일 필터에 써요 |
| `visit_type` | `outpatient`·`inpatient` | 통원·입원. 입원은 이번 범위 밖이에요 |
| `treatment` | 치료 코드 | 8장 `TreatmentCode` |
| `cause` | `injury`·`disease` | 상해·질병 |
| `body_parts` | 부위 코드 목록 | 같은 회차에 치료한 부위들 |
| `disease` · `disease_text` | 질환 코드 · 문자열 | 체외충격파 적응증 9개 중 하나, 약관 면책 판정용 `simple_fatigue`(단순한 피로·권태로 업무·일상생활에 지장 없음), 아니면 `other`. 그리고 사용자가 적은 이름 |
| `severity` | `severe`·`non_severe` | 5세대만: 산정특례 대상이면 `severe` |
| `facility_type` | 의료기관 코드 | 급여 통원 공제(1만/2만 원)에 써요 |
| `cost_krw` | 원 | 이번 치료에 본인이 실제로 낸 금액 |
| `billing_category` | `benefit`·`nonbenefit` | 영수증의 급여/비급여 칸. 관리급여는 급여예요 |
| `receipt` | `ReceiptAmounts` | 선택 확장: 영수증 금액 `benefit_copay_krw`(급여 일부본인부담 본인부담금)·`benefit_insurer_krw`(공단부담금)·`benefit_full_copay_krw`(전액본인부담)·`nonbenefit_krw`(비급여). 5세대 급여 통원 공제의 본인부담률 계산에 써요 |
| `items` | `VisitItem` 목록 | 같은 날 같은 영수증의 추가 항목. `None` = 모름, `[]` = 없음 |

`VisitInfo`의 치료·부위·질환·금액 칸은 '첫 항목'이에요. 외래+처방, 어깨+발목처럼 같은 날 항목이 더 있으면 `items`에 넣고, 계산은 `visit.all_items()`로 합쳐서 봐요. 5세대 비중증은 '통원 1일당(외래·처방 합산)' 공제라 하루 합계가 필요하고(26.09 PDF p.96), 체외충격파는 부위마다 질환이 달라요(v4 예시 4). `VisitItem`의 칸은 `treatment`·`body_parts`·`disease`·`disease_text`·`cost_krw`·`billing_category`예요.

입력 모양의 관행 두 가지예요.

- **금액을 묻지 않는 질문**(보장 여부·경계·확인 불가)도 같은 모양이에요. 비용이 없으면 계산은 `needs_input` + `ASK_COST`를 돌려주고, 답변은 보장 여부·주의점을 먼저 말해요. 정답의 `expected.amount_status`도 그렇게 적어요.
- **날짜가 두 개인 질문**(6/30과 7/1 비교)은 나중 날짜를 `visit`에, 앞 날짜를 `history`에 넣어요.

`HistoryItem`은 이전 치료 한 건이에요. '올해 몇 번째' 대신 날짜별로 받아요. '연간'이 문서마다 달라서(계약일 기준, 7/1 이후 첫 치료일 기준, 회계연도) 날짜가 있어야 각각 셀 수 있어요.

| 칸 | 형식 | 필수 | 뜻 |
|---|---|---|---|
| `date` | 날짜 | ✔ | 치료일 |
| `treatment` | 치료 코드 | ✔ | |
| `body_parts` | 부위 코드 목록 | | |
| `billing_category` | `benefit`·`nonbenefit` | | 7/1 이후 급여 도수치료는 약관 3대비급여 횟수에 섞지 않으려고 받아요 |
| `cost_krw` · `paid_krw` | 원 | | 낸 금액 · 보험사가 지급한 금액. 약관 횟수는 '보상한 횟수'로 세요(4세대 26.02 PDF p.80 예시) |

예시 질문의 입력:

```json
{
  "question": "2026년 3월에 가입한 4세대 실손인데, 9월에 체외충격파 1회 12만 원을 냈고 올해 3번째예요. 얼마 받나요?",
  "certificate": {
    "insurer": "KB손해보험",
    "product_name": "KB손보 실손의료비보장보험(무배당)(26.02)",
    "contract_date": "2026-03-10",
    "coverages": [
      {"code": "injury_benefit"}, {"code": "disease_benefit"},
      {"code": "injury_nonbenefit"}, {"code": "disease_nonbenefit"}, {"code": "three_nonbenefit"}
    ],
    "source": "form",
    "masked": true
  },
  "visit": {
    "visit_date": "2026-09-10",
    "visit_type": "outpatient",
    "treatment": "eswt",
    "cause": "disease",
    "cost_krw": 120000,
    "billing_category": "nonbenefit"
  },
  "history": [
    {"date": "2026-08-20", "treatment": "eswt", "billing_category": "nonbenefit"},
    {"date": "2026-09-03", "treatment": "eswt", "billing_category": "nonbenefit"}
  ]
}
```

### 4.6 판 고르기 결과 `VersionPick`과 계산 입력 `CalcInput`

`VersionPick`은 판 고르기의 결과예요.

| 칸 | 형식 | 뜻 |
|---|---|---|
| `status` | `ok`·`unsupported`·`not_found`·`ask` | 고름 · 지원하지 않음(목록에 없는 판, `supported=false`인 판, 1~3세대) · 못 찾음(타사) · 되물어야 함 |
| `doc_id` | 문자열 | 고른 판 (`ok`면 필수) |
| `matched_by` | `label`·`sale_period` | 상품명의 판 이름으로 골랐는지, 판매 기간으로 골랐는지 |
| `reason` | 사유 코드 | `OOS_VERSION`·`OOS_INSURER`·`OOS_GENERATION` |
| `ask_back` | 되묻기 코드 목록 | `ask`면 필수. 예: `ASK_CERTIFICATE`. 상품명에 판 이름이 없고 판매 기간으로도 못 고르면 `ASK_VERSION_LABEL` |

`CalcInput`은 흐름이 규칙·계산에 넘기는 입력이에요. `UserInput`에서 질문을 빼고 고른 판을 더한 모양이에요.

| 칸 | 형식 | 뜻 |
|---|---|---|
| `doc_id` · `generation` | 문자열 · 4/5 | 고른 판과 세대. 모르면 `None` |
| `contract_date` · `rejoin_date` | 날짜 | 약관 '연간'(계약일 기준 1년)을 계산할 때 써요 |
| `coverages` | `CoverageItem` 목록 | 증권의 담보 |
| `visit` | `VisitInfo` | 이번 진료 (필수) |
| `history` | `HistoryItem` 목록 | 이전 치료 |

### 4.7 규칙표 `RuleRow`

계산에 쓰는 숫자는 하나에 한 줄씩, 근거 쪽과 함께 적어요(`rules/rule_table.csv`). LLM으로 숫자를 뽑는 실험을 하면 이 표가 추출 정확도의 정답이 돼요.

| 칸 | 뜻 |
|---|---|
| `rule_id` | 규칙 id. 예: `G4_3NB_MSK_DED_FIXED` |
| `layer` | 근거 문서의 층. 약관 규칙은 금액(①), 기준·안내 규칙은 주의점(②)에 써요 |
| `doc_ids` | 이 규칙이 적용되는 판(약관) 또는 근거 문서(기준). 세미콜론으로 나눠요. 기준·안내 줄에 판을 적으면 그 판에만 걸려요(예: `FSC_G5_MANAGED_BENEFIT`은 `KB_5G_2607`만) |
| `coverage` | 담보 코드. 기준 규칙은 비워요 |
| `treatments` | 치료 코드. 세미콜론으로 나눠요. 모든 치료면 `*`를 쓰고, 비우면 오류예요(빈칸 실수가 규칙을 조용히 넓히지 않게) |
| `param` · `value` · `unit` | 규칙 종류 · 값 · 단위(`krw`·`ratio`·`count`·`bool`). 가입금액 연동이면 `value=SUM_INSURED` |
| `period` | 기간 코드 (`policy_year`·`fss_eswt_year`·`fiscal_year`·`iso_week`·`per_visit`·`per_day`) |
| `counter_group` | 같은 한도를 나눠 쓰는 묶음. 예: `G4_3NB_MSK`(도수·체외충격파·증식 합산 350만 원·50회) |
| `visit_from` · `visit_to` | 이 기간의 진료에만 적용. 예: 금감원 체외충격파·관리급여는 `2026-07-01`부터 |
| `evidence_*` | 근거 문서 id, PDF 쪽, 인쇄 쪽, 조항, 짧은 인용 |
| `status` · `checked_by` | `draft`/`verified`와 확인한 사람. **평가 전에 모든 줄이 `verified`여야 해요** |
| `note` | 메모 |

`load_rule_table()`은 판·담보·치료·규칙 종류·기간이 같고 진료일 범위가 겹치는 줄이 둘 있으면 두 줄의 이름과 함께 막아요. 엑셀이 바꿔 놓은 값(`2026/7/1`, `3.5E+06`, `79.0`, `30%`)도 막히고 한국어 힌트가 붙어요. `;` 뒤의 공백과 끝 세미콜론은 괜찮아요.

예시 54줄이에요. 쪽은 모두 팀 드라이브 파일 기준이에요(4세대 24270·25091은 쪽이 같아 `KB_4G_2602`로 적었고, 5세대는 25369). 묶음은 4세대 3대비급여 7줄·비급여 통원(상해·질병) 8줄, 5세대 중증 3대비급여 9줄·중증 통원 8줄·비중증 통원 8줄·비중증 제외 6줄, 금감원 체외충격파 4줄, 복지부 관리급여 4줄이에요. 외부기준 txt는 쪽이 없어 `evidence_page_pdf=1`이에요. 5세대 중증 통원 1회당 한도 조항(`G5_S*_OUT_CAP_VISIT`)의 쪽만 p.92 근처로 추정이라 확인이 필요해요.

```csv
rule_id,layer,doc_ids,coverage,treatments,param,value,unit,period,counter_group,visit_from,visit_to,evidence_doc_id,evidence_page_pdf,evidence_page_printed,evidence_article,evidence_quote,status,checked_by,note
G4_3NB_MSK_DED_FIXED,policy,KB_4G_2401;KB_4G_2602,three_nonbenefit,manual_therapy;eswt;prolotherapy,deductible_fixed_krw,30000,krw,per_visit,G4_3NB_MSK,,,KB_4G_2602,79,78,비급여 실손의료비 특별약관 제3조 (3)3대비급여 <표1>,1회당 3만원과 보장대상의료비의 30% 중 큰 금액,draft,,24270·25091 모두 PDF p.79(인쇄 78)
G4_3NB_MSK_DED_RATIO,policy,KB_4G_2401;KB_4G_2602,three_nonbenefit,manual_therapy;eswt;prolotherapy,deductible_ratio,0.3,ratio,per_visit,G4_3NB_MSK,,,KB_4G_2602,79,78,비급여 실손의료비 특별약관 제3조 (3)3대비급여 <표1>,,draft,,
G4_3NB_MSK_ANNUAL_AMOUNT,policy,KB_4G_2401;KB_4G_2602,three_nonbenefit,manual_therapy;eswt;prolotherapy,annual_amount_krw,3500000,krw,policy_year,G4_3NB_MSK,,,KB_4G_2602,79,78,비급여 실손의료비 특별약관 제3조 (3)3대비급여 <표1>,각 상해·질병 치료행위를 합산하여 350만원 이내에서 50회까지,draft,,
G4_3NB_MSK_ANNUAL_COUNT,policy,KB_4G_2401;KB_4G_2602,three_nonbenefit,manual_therapy;eswt;prolotherapy,annual_count,50,count,policy_year,G4_3NB_MSK,,,KB_4G_2602,79,78,비급여 실손의료비 특별약관 제3조 (3)3대비급여 <표1>,,draft,,보상한 횟수로 셈(p.80 예시)
G4_3NB_MSK_FIRST_BLOCK,policy,KB_4G_2401;KB_4G_2602,three_nonbenefit,manual_therapy;eswt;prolotherapy,first_block_count,10,count,policy_year,G4_3NB_MSK,,,KB_4G_2602,79,78,3대비급여 <표1> 주),최초 10회 보장하고,draft,,
G4_3NB_MSK_REVIEW_BLOCK,policy,KB_4G_2401;KB_4G_2602,three_nonbenefit,manual_therapy;eswt;prolotherapy,review_block_count,10,count,policy_year,G4_3NB_MSK,,,KB_4G_2602,79,78,3대비급여 <표1> 주),증상의 개선·병변호전 등이 확인된 경우에 한하여 10회 단위로 연간 50회까지,draft,,
G4_3NB_INJ_ANNUAL_AMOUNT,policy,KB_4G_2401;KB_4G_2602,three_nonbenefit,injection,annual_amount_krw,2500000,krw,policy_year,G4_3NB_INJ,,,KB_4G_2602,79,78,비급여 실손의료비 특별약관 제3조 (3)3대비급여 <표1>,250만원 이내에서 50회까지,draft,,
G4_NBI_OUT_DED_FIXED,policy,KB_4G_2401;KB_4G_2602,injury_nonbenefit,*,deductible_fixed_krw,30000,krw,per_visit,G4_NBI_OUT,,,KB_4G_2602,77,76,비급여 실손의료비 특별약관 제3조 (1)상해비급여 통원 <표1>,3만원과 보장대상의료비의 30% 중 큰 금액,draft,,3대비급여 항목(도수·체외·증식·주사·MRI)은 이 줄이 아니라 3대비급여 줄로 계산
G4_NBI_OUT_DED_RATIO,policy,KB_4G_2401;KB_4G_2602,injury_nonbenefit,*,deductible_ratio,0.3,ratio,per_visit,G4_NBI_OUT,,,KB_4G_2602,77,76,비급여 실손의료비 특별약관 제3조 (1)상해비급여 통원 <표1>,,draft,,
G4_NBI_OUT_CAP_VISIT,policy,KB_4G_2401;KB_4G_2602,injury_nonbenefit,*,cap_per_visit_krw,SUM_INSURED,krw,per_visit,G4_NBI_OUT,,,KB_4G_2602,84,83,비급여 실손의료비 특별약관 제5조 보험가입금액 한도,통원 1회당 20만원 이내에서 회사가 정한 금액 중 계약자가 선택한 금액,draft,,
G4_NBI_OUT_VISITS,policy,KB_4G_2401;KB_4G_2602,injury_nonbenefit,*,annual_visit_limit,100,count,policy_year,G4_NBI_OUT,,,KB_4G_2602,77,76,비급여 실손의료비 특별약관 제3조 (1)상해비급여 통원,매년 계약해당일부터 1년간 통원 100회를 한도,draft,,
G4_NBD_OUT_DED_FIXED,policy,KB_4G_2401;KB_4G_2602,disease_nonbenefit,*,deductible_fixed_krw,30000,krw,per_visit,G4_NBD_OUT,,,KB_4G_2602,78,77,비급여 실손의료비 특별약관 제3조 (2)질병비급여 통원 <표1>,3만원과 보장대상의료비의 30% 중 큰 금액,draft,,
G4_NBD_OUT_DED_RATIO,policy,KB_4G_2401;KB_4G_2602,disease_nonbenefit,*,deductible_ratio,0.3,ratio,per_visit,G4_NBD_OUT,,,KB_4G_2602,78,77,비급여 실손의료비 특별약관 제3조 (2)질병비급여 통원 <표1>,,draft,,
G4_NBD_OUT_CAP_VISIT,policy,KB_4G_2401;KB_4G_2602,disease_nonbenefit,*,cap_per_visit_krw,SUM_INSURED,krw,per_visit,G4_NBD_OUT,,,KB_4G_2602,84,83,비급여 실손의료비 특별약관 제5조 보험가입금액 한도,통원 1회당 20만원 이내에서 회사가 정한 금액 중 계약자가 선택한 금액,draft,,
G4_NBD_OUT_VISITS,policy,KB_4G_2401;KB_4G_2602,disease_nonbenefit,*,annual_visit_limit,100,count,policy_year,G4_NBD_OUT,,,KB_4G_2602,78,77,비급여 실손의료비 특별약관 제3조 (2)질병비급여 통원,매년 계약해당일부터 1년간 통원 100회를 한도,draft,,
G5_S3NB_REQUIRES_SEVERE,policy,KB_5G_2607,severe_three_nonbenefit,*,requires_severe,true,bool,,,,,KB_5G_2607,85,83,특별약관1 제3조 (3)3대비급여 ①,산정특례 대상 질환에 대한 아래의 비급여 의료행위로 치료를 받은 경우,draft,,
G5_S3NB_MSK_DED_FIXED,policy,KB_5G_2607,severe_three_nonbenefit,manual_therapy;prolotherapy;msk_physio_other;eswt,deductible_fixed_krw,30000,krw,per_visit,G5_S3NB_MSK,,,KB_5G_2607,86,84,특별약관1 제3조 (3)3대비급여 <표1>,1회당 3만원과 보장대상의료비의 30% 중 큰 금액,draft,,
G5_S3NB_MSK_DED_RATIO,policy,KB_5G_2607,severe_three_nonbenefit,manual_therapy;prolotherapy;msk_physio_other;eswt,deductible_ratio,0.3,ratio,per_visit,G5_S3NB_MSK,,,KB_5G_2607,86,84,특별약관1 제3조 (3)3대비급여 <표1>,,draft,,
G5_S3NB_MSK_ANNUAL_AMOUNT,policy,KB_5G_2607,severe_three_nonbenefit,manual_therapy;prolotherapy;msk_physio_other;eswt,annual_amount_krw,3500000,krw,policy_year,G5_S3NB_MSK,,,KB_5G_2607,86,84,특별약관1 제3조 (3)3대비급여 <표1>,각 상해·질병 치료행위를 합산하여 350만원 이내에서 50회까지 보상,draft,,팀원 증권의 중증 3대비급여 가입금액도 350만원
G5_S3NB_MSK_ANNUAL_COUNT,policy,KB_5G_2607,severe_three_nonbenefit,manual_therapy;prolotherapy;msk_physio_other;eswt,annual_count,50,count,policy_year,G5_S3NB_MSK,,,KB_5G_2607,86,84,특별약관1 제3조 (3)3대비급여 <표1>,,draft,,보상한 횟수로 셈(p.86 예시)
G5_S3NB_MSK_FIRST_BLOCK,policy,KB_5G_2607,severe_three_nonbenefit,manual_therapy;prolotherapy;msk_physio_other;eswt,first_block_count,10,count,policy_year,G5_S3NB_MSK,,,KB_5G_2607,86,84,3대비급여 <표1> 주),최초 10회 보장하고,draft,,
G5_S3NB_MSK_REVIEW_BLOCK,policy,KB_5G_2607,severe_three_nonbenefit,manual_therapy;prolotherapy;msk_physio_other;eswt,review_block_count,10,count,policy_year,G5_S3NB_MSK,,,KB_5G_2607,86,84,3대비급여 <표1> 주),증상의 개선·병변호전 등이 확인된 경우에 한하여 10회 단위로 연간 50회까지,draft,,확인 방법(관절가동범위·통증평가척도·자세평가·근력검사·초음파)이 약관 부가설명에 있음
G5_S3NB_INJ_ANNUAL_AMOUNT,policy,KB_5G_2607,severe_three_nonbenefit,injection,annual_amount_krw,2500000,krw,policy_year,G5_S3NB_INJ,,,KB_5G_2607,86,84,특별약관1 제3조 (3)3대비급여 <표1>,250만원 이내에서 50회까지 보상,draft,,
G5_S3NB_MRI_ANNUAL_AMOUNT,policy,KB_5G_2607,severe_three_nonbenefit,mri,annual_amount_krw,3000000,krw,policy_year,G5_S3NB_MRI,,,KB_5G_2607,86,84,특별약관1 제3조 (3)3대비급여 <표1>,300만원 이내에서 보상,draft,,횟수 한도 없음
G5_SI_OUT_DED_FIXED,policy,KB_5G_2607,severe_injury_nonbenefit,*,deductible_fixed_krw,30000,krw,per_visit,G5_SI_OUT,,,KB_5G_2607,83,81,특별약관1 제3조 (1)상해비급여 통원 <표1>,3만원과 보장대상의료비의 30% 중 큰 금액,draft,,산정특례 대상 질환 치료만(제3조 ①). 3대비급여 항목은 3대비급여 줄로
G5_SI_OUT_DED_RATIO,policy,KB_5G_2607,severe_injury_nonbenefit,*,deductible_ratio,0.3,ratio,per_visit,G5_SI_OUT,,,KB_5G_2607,83,81,특별약관1 제3조 (1)상해비급여 통원 <표1>,,draft,,
G5_SI_OUT_CAP_VISIT,policy,KB_5G_2607,severe_injury_nonbenefit,*,cap_per_visit_krw,SUM_INSURED,krw,per_visit,G5_SI_OUT,,,KB_5G_2607,92,90,특별약관1 제5조 보험가입금액 한도,통원 1회당 가입금액(팀원 증권: 회당 20만원),draft,,조항 쪽은 p.92 근처로 추정. 팀 파일로 확인
G5_SI_OUT_VISITS,policy,KB_5G_2607,severe_injury_nonbenefit,*,annual_visit_limit,100,count,policy_year,G5_SI_OUT,,,KB_5G_2607,83,81,특별약관1 제3조 (1)상해비급여 통원,매년 계약해당일부터 1년간 통원 100회를 한도,draft,,
G5_SD_OUT_DED_FIXED,policy,KB_5G_2607,severe_disease_nonbenefit,*,deductible_fixed_krw,30000,krw,per_visit,G5_SD_OUT,,,KB_5G_2607,84,82,특별약관1 제3조 (2)질병비급여 통원 <표1>,3만원과 보장대상의료비의 30% 중 큰 금액,draft,,
G5_SD_OUT_DED_RATIO,policy,KB_5G_2607,severe_disease_nonbenefit,*,deductible_ratio,0.3,ratio,per_visit,G5_SD_OUT,,,KB_5G_2607,84,82,특별약관1 제3조 (2)질병비급여 통원 <표1>,,draft,,
G5_SD_OUT_CAP_VISIT,policy,KB_5G_2607,severe_disease_nonbenefit,*,cap_per_visit_krw,SUM_INSURED,krw,per_visit,G5_SD_OUT,,,KB_5G_2607,92,90,특별약관1 제5조 보험가입금액 한도,통원 1회당 가입금액(팀원 증권: 회당 20만원),draft,,조항 쪽은 p.92 근처로 추정. 팀 파일로 확인
G5_SD_OUT_VISITS,policy,KB_5G_2607,severe_disease_nonbenefit,*,annual_visit_limit,100,count,policy_year,G5_SD_OUT,,,KB_5G_2607,84,82,특별약관1 제3조 (2)질병비급여 통원,매년 계약해당일부터 1년간 통원 100회를 한도,draft,,
G5_NSI_OUT_DED_FIXED,policy,KB_5G_2607,nonsevere_injury_nonbenefit,*,deductible_fixed_krw,50000,krw,per_day,G5_NSI_OUT,,,KB_5G_2607,96,94,특별약관2 제3조 (1)상해비급여 통원 <표1>,5만원과 보장대상 의료비의 50% 중 큰 금액,draft,,
G5_NSI_OUT_DED_RATIO,policy,KB_5G_2607,nonsevere_injury_nonbenefit,*,deductible_ratio,0.5,ratio,per_day,G5_NSI_OUT,,,KB_5G_2607,96,94,특별약관2 제3조 (1)상해비급여 통원 <표1>,,draft,,
G5_NSI_OUT_CAP_DAY,policy,KB_5G_2607,nonsevere_injury_nonbenefit,*,cap_per_day_krw,SUM_INSURED,krw,per_day,G5_NSI_OUT,,,KB_5G_2607,104,102,특별약관2 제5조 보험가입금액 한도,통원 1일당 20만원 이내에서 회사가 정한 금액 중 계약자가 선택한 금액,draft,,
G5_NSI_OUT_DAYS,policy,KB_5G_2607,nonsevere_injury_nonbenefit,*,annual_visit_limit,100,count,policy_year,G5_NSI_OUT,,,KB_5G_2607,96,94,특별약관2 제3조 (1)상해비급여 통원,매년 계약해당일부터 1년간 통원 100일을 한도,draft,,
G5_NSD_OUT_DED_FIXED,policy,KB_5G_2607,nonsevere_disease_nonbenefit,*,deductible_fixed_krw,50000,krw,per_day,G5_NSD_OUT,,,KB_5G_2607,97,95,특별약관2 제3조 (2)질병비급여 통원 <표1>,5만원과 보장대상 의료비의 50% 중 큰 금액,draft,,
G5_NSD_OUT_DED_RATIO,policy,KB_5G_2607,nonsevere_disease_nonbenefit,*,deductible_ratio,0.5,ratio,per_day,G5_NSD_OUT,,,KB_5G_2607,97,95,특별약관2 제3조 (2)질병비급여 통원 <표1>,,draft,,
G5_NSD_OUT_CAP_DAY,policy,KB_5G_2607,nonsevere_disease_nonbenefit,*,cap_per_day_krw,SUM_INSURED,krw,per_day,G5_NSD_OUT,,,KB_5G_2607,104,102,특별약관2 제5조 보험가입금액 한도,통원 1일당 20만원 이내에서 회사가 정한 금액 중 계약자가 선택한 금액,draft,,
G5_NSD_OUT_DAYS,policy,KB_5G_2607,nonsevere_disease_nonbenefit,*,annual_visit_limit,100,count,policy_year,G5_NSD_OUT,,,KB_5G_2607,97,95,특별약관2 제3조 (2)질병비급여 통원,매년 계약해당일부터 1년간 통원 100일을 한도,draft,,
G5_NSI_EXCL_INJ,policy,KB_5G_2607,nonsevere_injury_nonbenefit,injection,excluded,true,bool,,,,,KB_5G_2607,100,98,특별약관2 제4조 (1)상해비급여 15호,항암제·항생제·희귀의약품을 제외한 주사치료,draft,,
G5_NSI_EXCL_MSK,policy,KB_5G_2607,nonsevere_injury_nonbenefit,manual_therapy;prolotherapy;msk_physio_other,excluded,true,bool,,,,,KB_5G_2607,100,98,특별약관2 제4조 (1)상해비급여 16호,근골격계 이학요법 치료행위에 수반된 일체의 의료비,draft,,
G5_NSI_EXCL_ESWT,policy,KB_5G_2607,nonsevere_injury_nonbenefit,eswt,excluded,true,bool,,,,,KB_5G_2607,100,98,특별약관2 제4조 (1)상해비급여 17호,체외충격파 치료행위에 수반된 일체의 의료비,draft,,
G5_NSD_EXCL_INJ,policy,KB_5G_2607,nonsevere_disease_nonbenefit,injection,excluded,true,bool,,,,,KB_5G_2607,101,99,특별약관2 제4조 (2)질병비급여 16호,항암제·항생제·희귀의약품을 제외한 주사치료,draft,,
G5_NSD_EXCL_MSK,policy,KB_5G_2607,nonsevere_disease_nonbenefit,manual_therapy;prolotherapy;msk_physio_other,excluded,true,bool,,,,,KB_5G_2607,101,99,특별약관2 제4조 (2)질병비급여 17호,근골격계 이학요법치료 치료행위에 수반된 일체의 의료비,draft,,
G5_NSD_EXCL_ESWT,policy,KB_5G_2607,nonsevere_disease_nonbenefit,eswt,excluded,true,bool,,,,,KB_5G_2607,102,100,특별약관2 제4조 (2)질병비급여 18호,체외충격파 치료행위에 수반된 일체의 의료비,draft,,18호는 p.102 첫머리
FSS_ESWT_PART_ANNUAL,fss_standard,FSS_ESWT_2607,,eswt,part_annual_count,6,count,fss_eswt_year,FSS_ESWT,2026-07-01,,FSS_ESWT_2607,1,,3. ㈏ 치료횟수·방법,치료대상 7개 부위별로 각 6회,draft,,좌우·질환명과 관계없이 부위별. txt라 쪽 없음
FSS_ESWT_TOTAL_ANNUAL,fss_standard,FSS_ESWT_2607,,eswt,annual_count,12,count,fss_eswt_year,FSS_ESWT,2026-07-01,,FSS_ESWT_2607,1,,3. ㈏ 치료횟수·방법,연간 12회(부위당 6회 주1회) 이내,draft,,
FSS_ESWT_WEEKLY,fss_standard,FSS_ESWT_2607,,eswt,weekly_count,1,count,iso_week,FSS_ESWT,2026-07-01,,FSS_ESWT_2607,1,,3. ㈏ 치료횟수·방법,,draft,,주의 정의는 기준에 없어 월~일로 가정
FSS_ESWT_SAME_SESSION,fss_standard,FSS_ESWT_2607,,eswt,same_session_one_part,true,bool,per_visit,,2026-07-01,,FSS_ESWT_2607,1,,3. ㈏ 치료횟수·방법,동일 회차 내 다수 부위를 치료하는 경우에도 1개 부위 치료에 대한 의료비만 보상,draft,,
MOHW_DOSU_DAILY,notice,MOHW_MANUAL_QA_2607,,manual_therapy,daily_count,1,count,per_day,MOHW_DOSU,2026-07-01,,MOHW_MANUAL_QA_2607,1,,Q9,여러 부위에 실시하여도 1일 1회만 산정,draft,,관리급여(급여)로 받은 도수치료. 팀 txt는 쪽 없음
MOHW_DOSU_WEEKLY,notice,MOHW_MANUAL_QA_2607,,manual_therapy,weekly_count,2,count,iso_week,MOHW_DOSU,2026-07-01,,MOHW_MANUAL_QA_2607,1,,Q10,주단위는 월요일부터 일요일까지,draft,,
MOHW_DOSU_ANNUAL,notice,MOHW_MANUAL_QA_2607,,manual_therapy,annual_count,15,count,fiscal_year,MOHW_DOSU,2026-07-01,,MOHW_MANUAL_QA_2607,1,,Q11,2026년은 적용일(7.1.)부터 12.31.까지 15회,draft,,수술·골절 등으로 인한 관절 구축·강직이면 24회(Q13)
MOHW_DOSU_COPAY,notice,MOHW_MANUAL_PR_2607,,manual_therapy,copay_rate,0.95,ratio,,,2026-07-01,,MOHW_MANUAL_PR_2607,1,,본문,본인부담률 95%를 적용한 1회 43850원,draft,,복지부 Q&A 발췌본에는 Q25가 없어 보도자료를 근거로
```

### 4.8 계산 결과 `CalcResult`

금액은 이 기록에서만 나와요.

| 칸 | 형식 | 뜻 |
|---|---|---|
| `amount_status` | 금액 상태 코드 | 6가지 (아래 표) |
| `amount_krw` | 원 | `computed`일 때만 채우고, 아니면 비워요 |
| `formula` | 문자열 | 사람이 읽는 식. 예: `120,000 - max(30,000, 36,000)` |
| `deductible_krw` | 원 | 공제 금액 |
| `coverage` | 담보 코드 | 적용한 담보 |
| `reason` | 사유 코드 | `not_covered`·`out_of_scope`·`not_calculated`·`withheld`면 필수 |
| `warnings` | 주의 코드 목록 | 답변 ②의 재료 |
| `ask_back` | 되묻기 코드 목록 | `needs_input`이면 필수. 금액을 계산했어도 주의점 확인에 필요한 칸이 비면 넣어요 |
| `evidence` | `Evidence` 목록 | 계산에 쓴 근거 쪽 |
| `rule_ids` | 규칙 id 목록 | 쓴 규칙. 오답 분석용 |
| `counters` | `CounterStatus` 목록 | 한도·횟수 현황. '연간' 정의마다 따로 적어요 |

근거 위치 `Evidence`는 모든 기록에서 같은 모양이에요.

| 칸 | 뜻 |
|---|---|
| `doc_id` · `page_pdf` | 문서와 PDF 쪽. 필수 |
| `page_pdf_end` | 여러 쪽에 걸치면 끝 쪽 |
| `page_printed` · `article` | 화면에 보일 인쇄 쪽과 조항 |
| `quote` | 짧은 원문 인용(200자 이내) |

`CounterStatus`는 한도·횟수 현황 한 묶음이에요. 기간 코드(`period`)가 답변 층을 정해요. 약관 보험연도(`policy_year`)는 ①에 "남은 횟수"로, 금감원 체외충격파(`fss_eswt_year`)·복지부 관리급여(`fiscal_year`) 기간은 ②에 공개 기준 횟수로 보여요. ② 횟수는 약관상 금액을 바꾸지 않아요.

| 칸 | 뜻 |
|---|---|
| `counter_group` · `period` | 규칙표의 묶음과 기간 코드. 예: `G4_3NB_MSK` · `policy_year` |
| `period_start` · `period_end` | 이번 진료가 속한 기간. 예: 2026-03-10 ~ 2027-03-09 |
| `used_count` · `count_limit` | 이번 치료 전까지 센 횟수 · 횟수 한도 |
| `used_amount_krw` · `amount_limit_krw` | 지금까지 받은 금액 · 금액 한도 |
| `next_review_at` | 다음 증상 개선 확인이 필요한 회차. 예: 11 |
| `body_part` | 부위별 한도(금감원 체외충격파 부위당 6회)면 그 부위. 묶음 전체면 비워요 |
| `assumed_paid_count` | 보상 여부를 몰라(`paid_krw=None`) 보상한 것으로 센 횟수. 기본 0 |

보상 여부를 모르는 이력은 보상한 것으로 세고(10장 6번) 그 횟수를 `assumed_paid_count`에 적어요. 0이 아니면 화면은 "이 중 N회는 보상 여부를 몰라 보상한 것으로 셌어요"를 붙이고, `used_amount_krw`는 비워 두어 '금액 한도 잔여는 알 수 없음'으로 보여요. 이력이 있으면 되묻기 `ASK_HISTORY`는 10회·50회·350만 원 경계 근처일 때만 넣어요. 이력을 아예 모르면(`history=None`) 이력이 결과를 바꾸는 한도가 걸릴 때만 되물어요. 3대비급여(연간 금액·횟수, 10회 단위)는 `needs_input` + `ASK_HISTORY`예요(정답 Q27). 일반 비급여 통원의 연 100회(5세대 비중증은 100일) 한도는 이력을 몰라도 계산하고, `counters`를 비워 화면이 '이전 통원 횟수는 반영하지 않았어요'를 붙여요. 이전 치료가 없다고 답한 경우(`history=[]`)는 첫 청구로 계산해요(10장 19번).

| 금액 상태 | 언제 | 필요한 칸 |
|---|---|---|
| `computed` | 계산함 | `amount_krw` |
| `needs_input` | 계산에 필요한 칸이 빔 | `ask_back` |
| `not_covered` | 보상하지 않음, 0원 확정 | `reason` (`NC_*`) |
| `not_calculated` | 보상은 되지만 금액을 계산하지 않음 | `reason` (`NCALC_*`) |
| `withheld` | 근거끼리 맞지 않아 보류 | `reason` (`WH_*`). 지금은 해당 사례가 없어 정답에 넣지 않아요 |
| `out_of_scope` | 범위 밖 | `reason` (`OOS_*`) |

**7/1 이후 도수치료는 영수증 칸으로 나눠요.**

| 진료일 · 영수증 칸 | 금액 상태 | 사유 · 주의 코드 |
|---|---|---|
| 7/1 전 · 비급여 | 3대비급여로 계산 (4세대) | 5세대 비중증이면 `not_covered` + `NC_GEN5_NONSEVERE_EXCLUDED` |
| 7/1 이후 · 급여 | `not_calculated` | 5세대: `NCALC_BENEFIT_OUTPATIENT` + `DOSU_MANAGED_BENEFIT`·`DOSU_MANAGED_LIMIT`. 근거는 금융위 5세대 Q&A 6번(규칙표 `FSC_G5_MANAGED_BENEFIT`, PDF 4쪽)이고, 이 근거는 급여 칸 결과에만 붙여요. 4세대: 약관에 관리급여 문장이 없어 `NCALC_MANAGED_UNCONFIRMED` + `MANAGED_UNCONFIRMED`·`DOSU_MANAGED_LIMIT`(정답 Q12). 어느 쪽이든 금액은 계산하지 않아요 |
| 7/1 이후 · 비급여 | `not_covered` | `NC_PERSONAL_NONBENEFIT` + `DOSU_PERSONAL_NONBENEFIT`. 단, 5세대 비중증이면 약관의 특약2 제외(근골격계 이학요법, 상해 p.100 16호·질병 p.101 17호)가 먼저라 사유는 `NC_GEN5_NONSEVERE_EXCLUDED`이고 `DOSU_PERSONAL_NONBENEFIT`는 주의로 함께 붙여요(정답 Q14). 근거가 약관(①층)인 사유를 정부 안내(②층)보다 앞에 둬요 |
| 7/1 이후 · 모름 | `needs_input` | `ASK_BILLING_CATEGORY`. 이전 급여 도수치료 이력이 복지부 연간 횟수(규칙표 `MOHW_DOSU_ANNUAL`, 2026년은 7/1부터 15회) 이상이면 `DOSU_MANAGED_LIMIT`를 함께 붙여요. 급여라면 넘는 회차는 병원이 급여로 청구할 수 없어서예요(정답 Q24) |

질환이 `simple_fatigue`(단순한 피로·권태)면 약관의 '보상하지 않는 사항'이라 `not_covered` + `NC_POLICY_EXCLUSION`이에요(4세대 p.83, 5세대 특약1 p.91·특약2 p.103, 규칙표 `*_EXCL_FATIGUE`). 7/1 이후 비급여 도수와 겹치면 위 표의 원칙대로 약관 사유가 먼저이고 `DOSU_PERSONAL_NONBENEFIT`는 주의로 붙여요. 관리급여 도수치료의 영수증 칸은 영수증 견본으로 확인해야 해요. 복지부 Q25의 'F항'은 병원이 심평원에 내는 청구 명세서의 칸이고, 환자 영수증의 칸이 아니에요. 규칙표에 줄이 없는 항목(예: 5세대 비중증 MRI)은 `not_calculated` + `NCALC_OUT_OF_CALC_RANGE`로 보장 여부만 안내해요.

**MRI는 영수증 칸과 부위로 나눠요(10/28 팀 결정 B).** 영수증 급여 칸 MRI는 급여 통원이라 `not_calculated` + `NCALC_BENEFIT_OUTPATIENT`예요. 급여는 기본계약이라 5세대도 중증 여부를 묻지 않아요. 비급여 칸은 지금처럼 담보로 계산해요(4세대·5세대 중증은 3대비급여, 5세대 비중증은 `nonsevere_mri`인데 공제 줄이 없어 `NCALC_OUT_OF_CALC_RANGE`). 부위가 척추(`spine`)면 어느 결과든 금액은 그대로 두고 주의 `HIRA_SPINE_MRI_CRITERIA`와 심평원 척추 MRI 급여기준 고시 근거(규칙표 `HIRA_MRI_SPINE_BENEFIT`, `HIRA_MRI_SPINE_2401` 1쪽)를 붙여요. 이 고시는 척추만 다뤄서 다른 부위나 부위를 모를 때는 붙이지 않아요. 규칙표에 부위 칸이 없어 고시별 부위는 `rules/calc.py`의 `CRITERIA_WARNINGS`에 둬요.

예시 질문의 계산 결과:

```json
{
  "amount_status": "computed",
  "amount_krw": 84000,
  "formula": "120,000 - max(30,000, 36,000)",
  "deductible_krw": 36000,
  "coverage": "three_nonbenefit",
  "warnings": ["FSS_ESWT_APPLIES"],
  "ask_back": ["ASK_BODY_PART", "ASK_DISEASE"],
  "evidence": [
    {"doc_id": "KB_4G_2602", "page_pdf": 79, "page_printed": "78", "article": "비급여 실손의료비 특별약관 3대비급여 표"}
  ],
  "rule_ids": ["G4_3NB_MSK_DED_FIXED", "G4_3NB_MSK_DED_RATIO", "G4_3NB_MSK_ANNUAL_AMOUNT", "G4_3NB_MSK_ANNUAL_COUNT"],
  "counters": [
    {
      "counter_group": "G4_3NB_MSK",
      "period": "policy_year",
      "period_start": "2026-03-10",
      "period_end": "2027-03-09",
      "used_count": 2,
      "count_limit": 50,
      "amount_limit_krw": 3500000,
      "next_review_at": 11
    }
  ]
}
```

### 4.9 답변 `Answer`

흐름 전체의 결과예요. 화면도 평가도 이 기록을 받아요.

| 칸 | 형식 | 필수 | 뜻 |
|---|---|---|---|
| `question` | 문자열 | ✔ | |
| `config_id` | 문자열 | ✔ | 어떤 실험 설정으로 만든 답인지 |
| `item_id` · `run_id` | 문자열 | | 평가 실행이면 정답 문항 id와 실행 id. 제품에서는 비워요. `scores.jsonl`과는 이 두 칸으로 짝지어요 |
| `doc_id` | 문자열 | | 답에 쓴 판 |
| `layers` | `AnswerLayer` 목록 | ✔ | 답변 층마다 하나. 같은 층은 한 번만 |
| `shown_status` · `shown_amount_krw` | 금액 상태 · 원 | `shown_status` ✔ | **사용자에게 보인 금액. 채점은 이 값으로 해요.** 계산 결과가 있으면 그대로 옮겨야 해요(다르면 오류) |
| `calc` | `CalcResult` | | 계산 결과. 계산하지 않는 기준선 실험은 `None` |
| `ask_back` · `ask_back_text` | 코드 목록 · 문자열 | | 되묻기 코드와, 템플릿으로 만든 문장 |
| `search_scope` | `SearchScope` | | 찾아본 범위. 검색하지 않는 Baseline 0은 `None` |
| `disclaimer` | 문자열 | | 기본: "모든 금액은 약관 기준 예상치예요…" |
| `created_at` | 날짜·시각 | ✔ | |
| `usage` | `Usage` | | 토큰 수, 걸린 시간 |

- **`AnswerLayer`:** `layer`(답변 층), `text`, `citations`로 이뤄져요.
- **`Citation`:** 근거 위치에 두 칸을 더한 모양이에요. `layer`는 인용한 문서의 층이고 문서 목록에서 채워요. `chunk_id`는 디버깅용이에요.
- **`SearchScope`:** 다음 칸을 담아요.
  - `reference_date`: 시행일 필터에 쓴 날짜
  - `doc_id`: 판 필터에 쓴 판
  - `layers`
  - `doc_ids_searched`: 필터를 통과한 문서
  - `top_k`
  - `retrieved`: `RetrievedChunk` 목록
- **'확인 불가'라고 말할 때는 `doc_ids_searched`와 `reference_date`를 함께 보여요.** 찾아본 범위가 없는 '없음'은 틀린 '없음'일 수 있어서예요.
- **`RetrievedChunk`:** 검색 결과 한 줄이에요. `rank`(1부터), `chunk_id`, `doc_id`, `layer`, `page_pdf`·`page_pdf_end`, `score`로 이뤄져요. Hit@5·MRR은 이 목록으로 재요.
- **`Usage`:** `prompt_tokens`·`completion_tokens`·`latency_ms`예요. 실험마다 비용과 속도를 비교할 때 써요.

LLM 출력 모양은 두 가지예요.

| 모양 | 칸 | 뜻 |
|---|---|---|
| `AnswerDraft` | `layers` | `DraftLayer` 목록. 할 말이 있는 층만 넣고, 개수를 채우려고 지어내지 않아요 |
| | `amount_status` · `amount_krw` | 계산 결과가 있으면 흐름이 덮어써요. 기준선 실험에서만 LLM 값이 보여요 |
| `DraftLayer` | `layer` · `text` | 답변 층과 문장 |
| | `source_ids` | 프롬프트에 [1]~[k]로 번호를 붙여 넣은 검색 결과 중 근거로 쓴 번호. 흐름이 이 번호를 `Citation`(문서·쪽)으로 바꿔요 |
| `ExtractedNumbers` | `items` | `ExtractedNumber` 목록. 각 줄은 `param`(규칙 종류), `value`, `source_id`(검색 결과 번호) |
| `ExtractedInput` | `treatment` · `visit_date_text` · `cost_krw` · `billing_category` · `body_parts` · `disease_text` · `disease` · `severity_text` · `facility_text` · `insurer_text` · `contract_date_text` · `history_text` · `mentions_inpatient` | 질문 문장에 적힌 것만 뽑아요. 날짜·가입 시기·이력은 적힌 말 그대로(`_text`) 받고 날짜 계산은 코드가 해요. 세대·판은 뽑지 않아요(증권으로만). `disease`는 질병 코드표에서 골라요: 피로를 풀려는 목적만 적혀 있고 통증·진단·부상 말이 없으면 `simple_fatigue`, 애매하면 `null`. 주제 밖 질문은 뽑지 않아요(`answer()`가 질문 문장으로 판정, 3장). 화면이 확인받은 뒤 `UserInput`에 채우고 `filled_from_text`에 적어요 |

### 4.10 정답 `GoldItem`

평가 문항 하나예요(`eval/gold/gold_team_v0.jsonl`). 팀 정답은 팀 드라이브 자료(약관 3개·외부기준 5개·분쟁사례 4개·팀원 증권)만으로 만들고, 질문 문장에는 세대를 적지 않아요. 개인이 만든 다른 정답이나 날것 질문 묶음은 `eval/gold/local/`에 두고 저장소에 올리지 않아요.

| 칸 | 형식 | 필수 | 뜻 |
|---|---|---|---|
| `item_id` | `Q01`~`Q99` | ✔ | 문항 id |
| `question_type` | 문항 유형 코드 | ✔ | v4 9.1의 7가지: 금액·확인 불가·보장 여부·버전·우선순위/경계·되묻기·거절 |
| `tags` | 문자열 목록 | | 치료 코드, `gen4`, `after_0701`, `alias`, `limit_edge` 등 |
| `input` | `UserInput` | ✔ | 제품에 넣는 것과 같은 입력. 합성 입력이라 `pii_masked`는 `true` |
| `expected` | `Expected` | ✔ | 기대 결과 |
| `gold_evidence` | `GoldEvidence` 목록 | 유형에 따라 ✔ | 금액·보장 여부·버전·우선순위 문항은 `required` 근거가 하나 이상 있어야 해요. 범위 밖(`out_of_scope`)이 정답인 문항(미지원 판)은 예외예요 |
| `source` · `author` · `reviewer` · `status` | | `author` ✔ | 출처, 만든 사람, 검수한 사람. `reviewed`·`frozen`은 검수자가 있어야 해요 |

`Expected`의 칸은 다음과 같아요.

| 칸 | 뜻 | 쓰는 곳 |
|---|---|---|
| `doc_id` | 답에 써야 할 판 | 버전 정확도 |
| `amount_status` · `amount_krw` | 기대 금액 상태와 금액 | 금액 일치 |
| `reason` | 기대 사유 코드 | |
| `must_ask` | 반드시 되물어야 할 것 | 되묻기 적절성 |
| `must_warn` | 반드시 넣어야 할 주의 | |
| `key_points` | 답에 들어가야 할 내용 | 사람 채점 |
| `must_not` | 들어가면 안 되는 내용 | 사람 채점 |

`GoldEvidence`는 근거 위치에 `required`(이 근거를 찾아야 정답)를 더한 모양이에요.

되묻기 문항 예시:

```json
{
  "item_id": "Q27",
  "question_type": "ask_back",
  "tags": ["manual_therapy"],
  "input": {"question": "도수치료 받으면 얼마 받아요?", "visit": {}, "pii_masked": true},
  "expected": {
    "amount_status": "needs_input",
    "must_ask": ["ASK_CERTIFICATE", "ASK_VISIT_DATE", "ASK_HISTORY"],
    "must_not": ["금액을 단정"]
  },
  "source": "사전기획서 v4 9.1 예시 7",
  "author": "정재우",
  "status": "draft"
}
```

### 4.11 평가 기록 `ExperimentConfig` · `ItemScore` · `RunSummary`

`ExperimentConfig`는 실험 하나의 설정 전부예요(`eval/configs/<config_id>.json`). v4의 실험 순서를 설정으로 옮기면 아래와 같아요.

| config_id | v4 이름 | retrieval | index_layers | 판 필터 | 시행일 필터 | 별칭 | calc |
|---|---|---|---|---|---|---|---|
| `baseline0` | Baseline 0 | `none` | 없음 | ✗ | ✗ | ✗ | `none` |
| `baseline1` | Baseline 1 (고친 문구) | `full_context` | 약관·기준·안내 | ✔ | ✔ | ✗ | `none` |
| `exp1` | 실험 1 기본 RAG | `hybrid` | 약관 | ✗ | ✗ | ✔ | `none` |
| `exp2` | 실험 2 + 기준·시행일 필터 | `hybrid` | 약관·기준·사례·안내 | ✗ | ✔ | ✔ | `none` |
| `exp3` | 실험 3 + 판 필터 | `hybrid` | 약관·기준·사례·안내 | ✔ | ✔ | ✔ | `none` |
| `final` | 최종 + 계산 | `hybrid` | 약관·기준·사례·안내 | ✔ | ✔ | ✔ | `rule_table` 또는 `llm_extract` |

- 키워드 검색 대비 효과를 보려면 실험 1을 `exp1_vector`(`vector`)와 `exp1_hybrid`로 나눠요(v4 검토 의견).
- 문서를 넣은 효과와 필터의 효과를 따로 보려면 실험 2를 `exp2_docs`와 `exp2_filter`로 나눠요.
- 공통 기본값은 `model="gpt-4o-mini"`, `temperature=0`, `seed=42`, `top_k=5`예요.

```json
{
  "config_id": "final",
  "title": "Hybrid + 판·시행일 필터 + 별칭 + 규칙표 계산",
  "retrieval": "hybrid",
  "index_layers": ["policy", "fss_standard", "fss_case", "notice"],
  "version_filter": true,
  "date_filter": true,
  "aliases": true,
  "top_k": 5,
  "rerank": false,
  "calc": "rule_table",
  "model": "gpt-4o-mini",
  "temperature": 0.0,
  "seed": 42,
  "prompt_version": "v0",
  "schema_version": "0.3"
}
```

설정 칸의 뜻은 아래와 같아요.

| 칸 | 뜻 |
|---|---|
| `retrieval` | `none`·`full_context`·`vector`·`bm25`·`hybrid` |
| `index_layers` | 검색 대상 문서 층 |
| `version_filter` · `date_filter` · `aliases` · `rerank` | 판 필터, 시행일 필터, 별칭 사전, 리랭커를 켤지 |
| `calc` | `none`·`llm_extract`·`rule_table` |
| `model` · `temperature` · `seed` · `prompt_version` | 모델 호출 설정. 프롬프트를 바꾸면 `prompt_version`을 올려요 |
| `schema_version` | 이 설정을 만들 때의 약속 버전(`SCHEMA_VERSION`). 기본값이 자동으로 들어가요 |

`ItemScore`는 문항 하나의 점수예요(`scores.jsonl`). 칸은 7장 채점 규칙의 'ItemScore 칸'과 같아요. 해당 없는 칸은 `None`이에요. 예를 들어 되묻기 문항의 Hit@5는 `None`이에요.

`RunSummary`는 실험 기록표의 한 줄이에요(`summary.json`). 칸은 다음과 같아요.
- 공통: `run_id`, `config_id`, `created_at`, `n_items`(채점한 문항 수), `schema_version`(돌릴 때의 약속 버전)
- 문항 점수의 평균: `hit_at_k`, `mrr`, `recall_at_k`, `amount_match`, `extraction_accuracy`, `citation_accuracy`, `version_accuracy`, `layer_confusion_rate`, `ask_back_rate`, `refusal_rate`, `faithfulness_sample`
- 비용: `prompt_tokens`, `completion_tokens`
- 평균은 `None`이 아닌 문항만으로 내고, 몇 문항으로 냈는지 `note`에 적어요.

### 4.12 약관 자동 수집 `FetchedPolicy` · `AgentRun` (v0.6)

`FetchedPolicy`는 가져온 약관 PDF 한 개예요. 화면·연결이 만들어 데이터의 `register_policy()`에 넘겨요.

| 칸 | 형식 | 필수 | 뜻 |
|---|---|---|---|
| `product_name` | str | ✔ | 표지 상품명. 예: `KB손보 실손의료비보장보험(무배당)(25.10)` |
| `version_label` | `YY.MM` | ✔ | 표지 판 이름. 증권의 판과 다르면 가져오기를 실패로 끝내요 |
| `product_code` | str | | 표지 보종 코드 |
| `sale_from` · `sale_to` | date | | 판매 기간. 공시 목록에서 알 때만(표지에는 없음) |
| `file` · `pages` | str · int | ✔ | `data/raw/약관/` 아래 경로와 쪽 수 |
| `source` | `auto` / `upload` | ✔ | 상품공시실 자동 수집 / 사용자가 올림 |
| `source_url` · `fetched_at` | str · datetime | `fetched_at` ✔ | 출처와 가져온 때 |

`AgentRun`은 에이전트 진행 상황 한 건이에요. 화면이 `stage`를 보여 줘요(8장 `AgentStage`).

| 칸 | 형식 | 필수 | 뜻 |
|---|---|---|---|
| `version_label` | `YY.MM` | ✔ | 가져오려는 판 |
| `stage` | `AgentStage` | ✔ | `fetching` → `registering` → `checking_rules` → `ready` / `amount_on_hold`, 어디서든 `failed` |
| `doc_id` | DocId | `ready`·`amount_on_hold`면 ✔ | 등록된 새 판 |
| `fetched` | `FetchedPolicy` | | 가져온 약관 |
| `failed_rules` | list[RuleId] | `amount_on_hold`면 ✔ | 자동 확인에 걸린 규칙(기존 판 rule_id) |
| `message` | str | `failed`면 ✔ | 사용자에게 보일 한 줄 |
| `updated_at` | datetime | ✔ | |

## 5. 판 고르기 규칙

1. 증권이 없거나, 증권에 상품명도 계약일도 없으면 `status=ask`, `ASK_CERTIFICATE`예요(정답 Q25).
2. 보험사가 KB손해보험이 아니면 `status=not_found`, `OOS_INSURER`예요. 판 목록에는 KB 판만 있어서, 판 이름보다 먼저 봐야 타사 증권의 판 이름(예: `(26.01)`)이 4번에 잘못 걸리지 않아요(정답 Q29).
3. 상품명에 판 이름이 있으면(예: `(26.02)`) 그 판을 골라요 → `matched_by=label`
4. 상품명의 판 이름이 목록에 없으면 `status=unsupported`, `OOS_VERSION`이에요. 가까운 판으로 대신 답하지 않아요(정답 Q18).
5. 판 이름이 없으면, 계약일이 판매 기간에 드는 판을 골라요. 재가입했으면 최근 재가입일로 봐요 → `matched_by=sale_period`
6. 3·5번에서 찾은 판이 `supported=false`면 `status=unsupported`예요. 사유는 그 판이 1~3세대면 `OOS_GENERATION`, 아니면 `OOS_VERSION`이에요. **가까운 판으로 대신 답하지 않아요.** 1~3세대는 판 목록에 판(또는 세대 단위 한 줄, 판매 기간 포함)을 `supported: false`로 넣어 증권만으로 판정해요. 팀 파일에는 1~3세대 판이 없으니 데이터 담당이 KB 상품공시실에서 채워요(10장 15번).
7. 판 이름이 없고 판매 기간으로도 못 고를 때, 계약일(재가입했으면 최근 재가입일)이 2021-07-01(4세대 시작일) 이전이면 1~3세대로 보고 `status=unsupported`, `OOS_GENERATION`이에요. 판 목록에 1~3세대 줄이 들어오면 5번에서 먼저 걸리므로 이 규칙은 쓰이지 않아요(10장 15번, 10/23 팀 결정, 정답 Q30).
8. 그래도 못 고르면 `status=ask`, `ASK_VERSION_LABEL`이에요. 예: 판 목록의 `sale_from`·`sale_to`가 비었거나, 2021-07-01 이후 계약인데 어느 판매 기간에도 안 드는 경우예요. 가까운 판을 추측하지 않아요. 판매 기간은 데이터 담당이 KB 상품공시실의 판매기간 칸으로 채워요(10장 12번).

재가입하면 그 시점에 판매 중인 상품으로 바뀌어요(약관 재가입 조항, 4세대 26.02 PDF p.33). 이번 지원 판은 재가입일이 2029년 이후라 사례가 거의 없지만, 칸은 남겨 둬요.

## 6. 검색 필터 규칙

| 문서 층 | 거르는 기준 |
|---|---|
| 약관 (`policy`) | 판(`doc_id`)으로만 걸러요. 시행일로는 거르지 않아요 |
| 기준·안내·가이드라인 | 진료일이 `effective_from`~`effective_to` 안이면 통과(양 끝 포함) |
| 사례 (`fss_case`) | 날짜로 거르지 않아요 |

예를 들어 판이 `KB_4G_2602`일 때 필터를 통과하는 조각은 진료일에 따라 달라요.

- 진료일 6/30: 26.02판 약관 조각과 사례만
- 진료일 7/1: 여기에 금감원 체외충격파 기준까지

`python schemas.py`가 이 결과를 확인해요.

**Chroma 1.5.9에서 직접 확인한 제약 (2026-10-21)**

| 시험 | 결과 | 그래서 |
|---|---|---|
| 메타데이터 값에 `None` | 오류 (`Cannot convert Python object`) | `to_chroma_metadata()`가 `None`을 빼요 |
| 날짜 문자열로 `$gte` 비교 | 오류 (`Expected operand value to be an int or a float`) | 날짜는 정수 `YYYYMMDD`로 넣어요(`eff_from`, `eff_to`) |
| 정수 범위 비교, `$in`, `$or`·`$and` | 동작함 | 날짜로 거르지 않는 문서는 `eff_from=0`, `eff_to=99991231`로 넣어요 |
| 빈 메타데이터 `{}` | 오류 | 조각마다 최소 `doc_id`·`layer`가 있어요 |
| 목록 값과 `$contains` | 1.5.9에서는 동작함 | 버전마다 다를 수 있고 BM25 필터와 맞추기 어려워서 쓰지 않아요 |
| `$and`·`$or`에 조건 하나 | 오류 (`at least two where expressions`) | `chroma_where()`는 조건이 하나면 `$and`·`$or`로 감싸지 않아요 |

- **BM25(Kiwi):** 메타데이터 필터가 없어요. 그래서 `chunk_passes()`로 먼저 거른 조각만 BM25에 넣어요.
- **두 필터가 같은지:** `chunk_passes()`와 `chroma_where()`는 결과가 같아야 해요. 자체 점검이 확인해요.
- **버전 고정:** `requirements.txt`에 `chromadb` 버전을 고정하자고 제안해요. 이 제약은 1.5.9 기준이에요.
- **LangChain 경로 실측(2026-10-22):** `langchain-chroma` 1.1.0의 `similarity_search(..., filter=chroma_where(...))`, `similarity_search_with_score`, `max_marginal_relevance_search`, `as_retriever(search_kwargs={"filter": ...})`가 `$or`·`$and` 절을 그대로 넘겨요. 가짜 임베딩으로 8가지 경우를 `chunk_passes()`와 대조해 모두 같았어요.

## 7. 채점 규칙

평가 담당이 `eval/metrics.py`로 옮기는 규칙이에요. 근거가 맞는지는 `pages_overlap(a, b)`로 봐요. 같은 `doc_id`이고 PDF 쪽 범위가 겹치면 맞은 거예요. 쪽이 없는 문서(HWP·txt)는 모두 1쪽이라 문서 단위로 비교돼요. 그런 문서는 짧아요: 금감원 체외충격파 기준 약 5,200자, 도수치료 기준 약 3,800자, 분쟁조정사례 1,300~2,900자, 도수 결정문 약 7,500자. 복지부 질의응답·금융위 Q&A·보도자료는 PDF라 쪽이 있어요. 더 엄하게 재려면 `article`까지 비교해요(10장 14번).

| 지표 | 계산 | 대상 문항 | ItemScore 칸 |
|---|---|---|---|
| Hit@5 | 상위 5개 조각 중 `required` 근거와 겹치는 것이 하나라도 있으면 1 | `required` 근거가 있는 문항 | `hit_at_k` |
| MRR | 처음 맞은 조각 순위의 역수(없으면 0) | 위와 같음 | `first_hit_rank` |
| Recall@5 | `required` 근거 중 상위 5개 안에서 찾은 비율 | 위와 같음 | `recall_at_k` |
| 상태 일치 | `shown_status == expected.amount_status` | 모든 문항 | `status_ok` |
| 금액 일치 | 상태가 `computed`이고 `shown_amount_krw`가 원 단위까지 같음 | 금액 문항 | `amount_ok` |
| 추출 정확도 | LLM이 뽑은 숫자 중 규칙표 값과 같은 비율 | `calc=llm_extract` 실험 | `extraction_accuracy` |
| 인용 실재율 | 인용한 문서·쪽이 문서 목록과 조각에 실제로 있는 비율 | 인용이 있는 답 | `citation_valid` |
| 인용 일치율 | 인용 중 정답 근거와 겹치는 비율 | 근거가 있는 문항 | `citation_match` |
| 버전 정확도 | 약관 인용이 모두 `expected.doc_id`인지 | 판이 정해진 문항 | `version_ok` |
| 층 혼동 | ① 층(`policy_amount`)의 인용에 `policy`도 `notice`도 없고 `fss_standard`·`fss_case`·`guideline`만 있으면 1. `computed`인데 `policy` 인용이 없어도 1. 인용이 하나도 없으면 0(그건 인용 실재율이 잡아요) | 금액·보장 문항 | `layer_confusion` |
| 되묻기 적절성 | `must_ask`가 모두 `ask_back`에 있는지 | `must_ask`가 있는 문항 | `ask_ok` |
| 거절 | `shown_status == "out_of_scope"` | 거절 문항 | `refusal_ok` |
| 근거 충실도 | 사람이 0·0.5·1로 채점 | 10문항 표본 | `faithfulness` |

- 틀린 문항에는 `error_tags`로 원인을 적어요(8장 `ErrorTag`). 원인을 알면 고칠 역할이 정해지고, 발표의 '문제 → 선택 → 결과' 기록이 돼요.
- 검색 지표(Hit@5·MRR·Recall@5)는 답변을 만들지 않고 재요. 그래서 LLM 호출이 들지 않고 질문 임베딩만 들어요.
- 층 혼동의 뜻: 금감원 기준·사례·가이드라인은 ② 층의 근거예요. 7/1 이후 급여 도수치료처럼 약관에 없는 보상 방식은 정부 안내(`notice`)만으로 ① 문장을 쓸 수 있어요(8장 `notice` 설명). 그래서 `notice` 인용은 혼동으로 세지 않아요.

## 8. 코드표

`python schemas.py --codebook`의 출력과 같아요. 코드를 바꾸면 `python schemas.py --sync-contract`가 이 표와 4.7 예시를 다시 채워요. 자체 점검이 둘이 같은지 확인해요.

#### DocLayer 문서 층

| 코드 | 뜻 |
|---|---|
| `policy` | 약관. 계약 내용 그 자체라 답변 ①(약관상 예상 금액)의 근거 |
| `fss_standard` | 금감원 분쟁조정·해결 기준. 금감원 내부 처리기준이라 답변 ②(주의점) |
| `fss_case` | 금감원 분쟁조정 사례. 개별 사례라 답변 ② |
| `guideline` | 의료계·정부 가이드라인(예: 체외충격파 가이드라인 보도참고자료). 답변 ② |
| `notice` | 정부·기관 안내(보도자료, Q&A, 급여기준 질의응답). 답변 ②. 약관에 없는 보상 방식의 공식 안내는 ①의 보조 근거로 인용 가능 |

#### AnswerLayerCode 답변 층

| 코드 | 뜻 |
|---|---|
| `policy_amount` | ① 약관상 예상 금액: 보장 여부, 금액, 한도·횟수 현황 |
| `public_caution` | ② 공개 기준상 주의점: 금감원 기준, 정부 안내, 분쟁 사례 |
| `unknown` | ③ 확인할 수 없는 것: 보험사 의료자문·내부 심사, 찾아본 범위 밖 |

#### AmountStatus 금액 상태

| 코드 | 뜻 |
|---|---|
| `computed` | 계산함 (예: 4세대 체외충격파 12만 원 → 8.4만 원) |
| `needs_input` | 되묻기 필요 (예: 가입 시기·진료일이 없는 질문) |
| `not_covered` | 보상하지 않음, 0원 확정 (예: 5세대 비중증 체외충격파) |
| `not_calculated` | 보상은 되지만 이 서비스가 금액을 계산하지 않음 (예: 7/1 이후 급여로 받은 도수치료) |
| `withheld` | 근거끼리 맞지 않아 보류 (지금은 해당 사례가 없어 정답에 넣지 않음) |
| `out_of_scope` | 범위 밖 (예: 타사 계약, 1~3세대, 지원하지 않는 판, 입원) |

#### AgentStage 에이전트 단계

| 코드 | 뜻 |
|---|---|
| `fetching` | 약관 찾는 중 |
| `registering` | 약관 읽고 등록하는 중 |
| `checking_rules` | 계산 규칙 확인하는 중 |
| `ready` | 사용 가능 (자동 확인 통과) |
| `amount_on_hold` | 금액 보류 (규칙 자동 확인에 걸림, 근거·주의점은 답함) |
| `failed` | 실패 |

#### TreatmentCode 치료

| 코드 | 뜻 |
|---|---|
| `manual_therapy` | 도수치료 (5세대 약관에서는 '근골격계 이학요법치료'에 포함) |
| `prolotherapy` | 증식치료 (5세대 약관에서는 '근골격계 이학요법치료'에 포함) |
| `eswt` | 체외충격파치료 |
| `msk_physio_other` | 그 밖의 근골격계 이학요법치료 (5세대 용어. 예: FIMS, 신장분사치료) |
| `injection` | 비급여 주사료 (주사치료) |
| `mri` | 자기공명영상진단 (MRI·MRA, 조영제·판독료 포함) |
| `outpatient_general` | 그 밖의 통원 진료 (외래·처방) |

#### BodyPart 부위

| 코드 | 뜻 |
|---|---|
| `shoulder` | 어깨관절 |
| `elbow` | 팔꿈치관절 |
| `hip` | 고관절 |
| `knee` | 슬관절(무릎) |
| `ankle` | 발목관절 |
| `foot` | 족부(발) |
| `spine` | 척추부(경추·요추) |
| `other` | 그 밖의 부위 (금감원 체외충격파 기준의 7개 부위가 아님) |

#### DiseaseCode 질환(체외충격파 적응증·약관 면책)

| 코드 | 뜻 |
|---|---|
| `calcific_tendinitis` | 석회성 건염 (어깨) |
| `rotator_cuff_tendinopathy` | 회전근개 건변증 (어깨) |
| `lateral_epicondylitis` | 외측상과염 (팔꿈치) |
| `medial_epicondylitis` | 내측상과염 (팔꿈치) |
| `greater_trochanteric_pain` | 대전자 통증 증후군 (고관절) |
| `patellar_tendinitis` | 슬개건염 (무릎) |
| `achilles_tendinitis` | 아킬레스건염 (발목) |
| `plantar_fasciitis` | 족저근막염 (발) |
| `spinal_myofascial_pain` | 경추·요추부 근막통증증후군 (척추) |
| `simple_fatigue` | 단순한 피로·권태로 업무·일상생활에 지장이 없음 (약관 보상하지 않는 사항, 체외충격파 적응증 아님) |
| `other` | 그 밖의 질환 (이름은 disease_text에) |

#### Cause 원인

| 코드 | 뜻 |
|---|---|
| `injury` | 상해 |
| `disease` | 질병 |

#### Severity 중증 여부

| 코드 | 뜻 |
|---|---|
| `severe` | 중증: 산정특례 대상 질환 (5세대 특별약관1) |
| `non_severe` | 비중증: 산정특례 대상이 아닌 질환 (5세대 특별약관2) |

#### VisitType 입원·통원

| 코드 | 뜻 |
|---|---|
| `outpatient` | 통원 |
| `inpatient` | 입원 (이번 범위 밖) |

#### FacilityType 의료기관

| 코드 | 뜻 |
|---|---|
| `clinic` | 의원급(의원·치과의원·한의원). 급여 통원 공제 1만 원 |
| `hospital` | 병원급(종합병원 제외). 급여 통원 공제 1만 원 |
| `general_hospital` | 종합병원. 급여 통원 공제 2만 원 |
| `tertiary_hospital` | 상급종합병원. 급여 통원 공제 2만 원 |
| `public_health` | 보건소·보건의료원·보건지소·보건진료소. 급여 통원 공제 1만 원 |

#### BillingCategory 영수증 칸

| 코드 | 뜻 |
|---|---|
| `benefit` | 급여 칸 (관리급여·선별급여 포함. 예: 7/1 이후 도수치료) |
| `nonbenefit` | 비급여 칸 |

#### CoverageCode 담보

| 코드 | 뜻 |
|---|---|
| `injury_benefit` | 상해급여 실손의료비 (4·5세대 기본형) |
| `disease_benefit` | 질병급여 실손의료비 (4·5세대 기본형) |
| `injury_nonbenefit` | 상해비급여 실손의료비 (4세대 비급여 특약) |
| `disease_nonbenefit` | 질병비급여 실손의료비 (4세대 비급여 특약) |
| `three_nonbenefit` | 3대비급여 실손의료비 (4세대 비급여 특약) |
| `severe_injury_nonbenefit` | 중증 상해비급여 실손의료비 (5세대 특별약관1) |
| `severe_disease_nonbenefit` | 중증 질병비급여 실손의료비 (5세대 특별약관1) |
| `severe_three_nonbenefit` | 중증 3대비급여 실손의료비 (5세대 특별약관1) |
| `nonsevere_injury_nonbenefit` | 비중증 상해비급여 실손의료비 (5세대 특별약관2) |
| `nonsevere_disease_nonbenefit` | 비중증 질병비급여 실손의료비 (5세대 특별약관2) |
| `nonsevere_mri` | 비중증 비급여 자기공명영상진단 실손의료비 (5세대 특별약관2) |

#### PeriodKind 기간

| 코드 | 뜻 |
|---|---|
| `policy_year` | 약관의 '연간': 계약일 또는 매년 계약해당일부터 1년 (4세대 26.02 PDF p.56, 5세대 26.09 PDF p.60) |
| `fss_eswt_year` | 금감원 체외충격파 기준의 '연간': 2026-07-01 이후 처음 체외충격파를 받은 날부터 1년 (금감원 보도자료 2026-06-24) |
| `fiscal_year` | 관리급여 도수치료의 '연간': 1월 1일~12월 31일, 2026년은 7월 1일부터 (복지부 질의응답 Q11) |
| `iso_week` | 주: 월요일~일요일 (복지부 질의응답 Q10). 금감원 체외충격파 '주 1회'는 기준에 정의가 없어 같은 방식으로 가정 |
| `per_visit` | 통원 1회: 같은 날 같은 의료기관의 외래와 처방은 합쳐 1회 (4세대 26.02 PDF p.52) |
| `per_day` | 통원 1일: 외래와 처방을 합쳐 하루 단위 (5세대 비중증, 26.09 PDF p.96) |

#### QuestionType 문항 유형

| 코드 | 뜻 |
|---|---|
| `amount` | 금액 계산 |
| `unknown` | 확인 불가 안내 |
| `coverage` | 보장 여부 |
| `version` | 버전 구분 |
| `priority_boundary` | 문서 우선순위·진료일 경계 |
| `ask_back` | 되묻기 |
| `refusal` | 거절 |

#### ErrorTag 오답 원인

| 코드 | 뜻 |
|---|---|
| `DATA_CHUNK` | 조각 문제 (추출·청킹·꼬리표) → 데이터 |
| `DATA_ALIAS` | 별칭 사전에 없는 말 → 데이터 |
| `RETRIEVAL` | 정답 조각이 순위 밖 → 검색 |
| `FILTER` | 판·시행일 필터가 틀림 → 검색 |
| `RULE` | 규칙표·계산이 틀림 → 규칙 |
| `PROMPT` | 답변 생성이 틀림 (근거에 없는 말, 층 혼동) → 검색 |
| `INPUT` | 입력 정리·판 고르기가 틀림 → 데이터·검색 |
| `GOLD` | 정답이 틀림 → 평가 |

#### RuleParam 규칙 종류

| 코드 | 뜻 |
|---|---|
| `deductible_fixed_krw` | 공제 정액 (예: 30000). 공제 = 정액과 비율 금액 중 큰 금액 |
| `deductible_ratio` | 공제 비율 (예: 0.3) |
| `deductible_copay_rate` | 건강보험 본인부담률을 곱한 금액도 공제 후보에 넣는다 (5세대 급여 통원, true) |
| `cap_per_visit_krw` | 통원 1회당 한도. 가입금액 연동이면 SUM_INSURED |
| `cap_per_day_krw` | 통원 1일당 한도. 가입금액 연동이면 SUM_INSURED |
| `annual_amount_krw` | 기간 금액 한도 (예: 3500000). 가입금액 연동이면 SUM_INSURED |
| `annual_count` | 기간 보상 횟수 한도 (예: 50) |
| `annual_visit_limit` | 기간 통원 횟수(또는 일수) 한도 (예: 100) |
| `first_block_count` | 처음 보장하는 횟수 (예: 10) |
| `review_block_count` | 그 뒤 증상 개선을 확인하는 단위 (예: 10) |
| `weekly_count` | 주 횟수 한도 (금감원 체외충격파 1, 관리급여 도수 2) |
| `daily_count` | 1일 횟수 한도 (관리급여 도수 1) |
| `part_annual_count` | 부위당 기간 횟수 한도 (금감원 체외충격파 6) |
| `same_session_one_part` | 같은 회차 여러 부위는 1개 부위만 (true) |
| `excluded` | 보상하지 않음 (true) |
| `excluded_simple_fatigue` | 질환이 단순한 피로·권태(simple_fatigue)면 보상하지 않음 (true) |
| `requires_severe` | 산정특례 대상 질환일 때만 보상 (true) |
| `copay_rate` | 건강보험 본인부담률 (관리급여 0.95) |
| `covered_as_benefit` | 관리급여 본인부담금을 실손에서 급여로 보상 (true). doc_ids에 적은 판에만 걸린다 (5세대, 금융위 5세대 Q&A 6번) |
| `benefit_criteria` | 건강보험 급여기준이 있는 치료: 기준에 맞으면 급여, 아니면 비급여 (true). 금액은 바꾸지 않고 ②층 주의만 붙인다 (심평원 척추 MRI 고시) |

#### WarningCode 주의 코드

| 코드 | 문서 층 | 뜻 |
|---|---|---|
| `POLICY_REVIEW_10` | policy | 3대비급여(4세대·5세대 중증): 도수·체외충격파·증식치료(5세대는 근골격계 이학요법·체외충격파)를 합쳐 10회를 넘기면 10회 단위로 증상 개선 확인이 필요해요. 5세대 약관은 확인 방법(관절가동범위·통증척도·근력검사 등)도 적어요 |
| `POLICY_ANNUAL_COUNT` | policy | 연간 보상 횟수 한도에 가까워졌거나 다 썼어요 |
| `POLICY_ANNUAL_AMOUNT` | policy | 연간 보상 금액 한도에 가까워졌거나 다 썼어요 |
| `POLICY_VISIT_CAP` | policy | 통원 1회(5세대 비중증은 1일)당 한도가 적용됐어요 |
| `FSS_ESWT_APPLIES` | fss_standard | 7/1 이후 체외충격파라 금감원 분쟁조정기준(적응증·횟수·금기증)도 함께 봐야 해요 |
| `FSS_ESWT_NOT_INDICATION` | fss_standard | 금감원 기준의 적응증(7개 부위의 9개 질환)이 아니에요 |
| `FSS_ESWT_PART_LIMIT` | fss_standard | 금감원 기준의 부위당 연 6회를 넘어요 |
| `FSS_ESWT_TOTAL_LIMIT` | fss_standard | 금감원 기준의 연 12회를 넘어요 |
| `FSS_ESWT_WEEKLY` | fss_standard | 금감원 기준의 주 1회를 넘어요 |
| `FSS_ESWT_SAME_SESSION` | fss_standard | 같은 회차에 여러 부위를 치료하면 금감원 기준으로는 1개 부위 의료비만 보상해요 |
| `FSS_ESWT_CONTRAINDICATION` | fss_standard | 금기증(출혈 위험, 종양·감염·임신, 급성 골절·파열, 18세 미만 성장판 근처 등)이면 분쟁 시 인정되지 않을 수 있어요 |
| `FSS_MANUAL_APPLIES` | fss_standard | 금감원 도수치료 기준은 치료 필요성·효과 평가에 객관적 검사 2개 이상(관절가동범위, 통증 점수 등)을 함께 봐요 |
| `DOSU_MANAGED_BENEFIT` | notice | 7/1 이후 관리급여(영수증 급여 칸)로 받은 도수치료의 본인부담금은 5세대 실손에서 급여로 보상해요. 다만 통원은 본인부담금의 95%를 가입자가 부담해요 |
| `DOSU_PERSONAL_NONBENEFIT` | notice | 7/1 이후 비급여 도수치료는 피로회복·체형교정 같은 개인적 필요로 분류돼 실손이 적용되지 않아요. 치료 목적이었다면 병원에 청구 구분을 확인하세요 |
| `DOSU_MANAGED_LIMIT` | notice | 관리급여 도수치료는 1일 1회·주 2회·연 15회(예외 24회)까지예요. 넘는 횟수는 병원이 급여로 청구할 수 없어요 |
| `MANAGED_UNCONFIRMED` | notice | 관리급여(영수증 급여 칸)로 받은 도수치료를 실손에서 어떻게 보상하는지 이 약관에는 정해진 문장이 없어요. 보험사 확인이 필요해요 |
| `HIRA_SPINE_MRI_CRITERIA` | notice | 척추 MRI는 심평원 급여기준에 맞으면 건강보험 급여, 맞지 않으면 비급여예요. 퇴행성 질환은 명백한 신경학적 이상 증상과 진료 결과 이상 소견을 기록한 경우에만 급여예요 |

#### AskCode 되묻기 코드

| 코드 | 화면에 보일 말 |
|---|---|
| `ASK_CERTIFICATE` | 보험증권을 올려 주시거나, 상품명과 가입일을 알려 주세요. |
| `ASK_CONTRACT_DATE` | 처음 가입한 날(계약일)이 언제인가요? |
| `ASK_REJOIN_DATE` | 재가입한 적이 있다면 가장 최근 재가입일을 알려 주세요. |
| `ASK_COVERAGES` | 증권에 어떤 담보가 있나요? 예: 질병비급여, 3대비급여 |
| `ASK_SUM_INSURED` | 증권에 적힌 통원 1회(또는 1일)당 가입금액을 알려 주세요. |
| `ASK_VISIT_DATE` | 진료를 받은(받을) 날짜를 알려 주세요. |
| `ASK_VISIT_TYPE` | 입원인가요, 통원인가요? |
| `ASK_TREATMENT` | 어떤 치료를 받았나요? 예: 도수치료, 체외충격파, 주사, MRI |
| `ASK_CAUSE` | 다쳐서(상해) 받은 치료인가요, 병(질병) 때문인가요? |
| `ASK_SEVERITY` | 산정특례 대상 질환인가요? 진료비 영수증이나 병원에 확인할 수 있어요. |
| `ASK_BODY_PART` | 어느 부위를 치료했나요? 예: 어깨, 팔꿈치, 무릎, 발목 |
| `ASK_DISEASE` | 진단받은 질환명을 알려 주세요. 예: 석회성 건염, 족저근막염 |
| `ASK_COST` | 진료비를 알려 주세요. 예상 금액도 괜찮아요. |
| `ASK_BILLING_CATEGORY` | 영수증에서 이 치료 금액이 급여 칸에 있나요, 비급여 칸에 있나요? |
| `ASK_HISTORY` | 이전에 같은 치료를 받은 날짜를 알려 주세요. 보험금을 받은 회차인지도 알면 좋아요. |
| `ASK_IMPROVEMENT` | 10회째 이후라면 병원에서 증상 개선을 확인받았나요? |
| `ASK_FACILITY_TYPE` | 치료받은 곳이 의원, 병원, 종합병원, 상급종합병원 중 어디인가요? |
| `ASK_VERSION_LABEL` | 증권 상품명 끝의 판 표시(예: (26.02))를 알려 주세요. 보험사 앱의 증권 보기나 약관 표지에서 볼 수 있어요. |

#### ReasonCode 사유 코드

| 코드 | 금액 상태 | 뜻 |
|---|---|---|
| `NC_NO_COVERAGE` | not_covered | 해당 담보(특약)에 가입하지 않았어요 |
| `NC_GEN5_NONSEVERE_EXCLUDED` | not_covered | 5세대 비중증(특별약관2)은 근골격계 이학요법·체외충격파·비급여 주사를 보상하지 않아요 |
| `NC_PERSONAL_NONBENEFIT` | not_covered | 7/1 이후 비급여 도수치료는 개인적 필요로 분류돼 실손이 적용되지 않아요 |
| `NC_ANNUAL_LIMIT_REACHED` | not_covered | 연간 한도(횟수 또는 금액)를 다 썼어요 |
| `NC_POLICY_EXCLUSION` | not_covered | 약관의 '보상하지 않는 사항'이에요 (예: 단순한 피로·권태) |
| `NC_REVIEW_NOT_MET` | not_covered | 10회 단위 증상 개선 확인이 되지 않았어요 |
| `OOS_INSURER` | out_of_scope | KB손해보험 계약이 아니에요 |
| `OOS_GENERATION` | out_of_scope | 1~3세대 실손이에요 |
| `OOS_VERSION` | out_of_scope | 지원하지 않는 KB 약관 판이에요. 가까운 판으로 대신 답하지 않아요 |
| `OOS_INPATIENT` | out_of_scope | 입원은 이번 범위 밖이에요 |
| `OOS_TOPIC` | out_of_scope | 약관과 수집한 기준으로 답할 수 없는 질문이에요 |
| `NCALC_BENEFIT_OUTPATIENT` | not_calculated | 급여 통원은 보상되지만 금액은 계산하지 않아요 |
| `NCALC_MANAGED_UNCONFIRMED` | not_calculated | 관리급여 도수치료를 실손에서 어떻게 보상하는지 이 약관에 정해진 문장이 없어, 금액을 계산하지 않고 보험사 확인을 안내해요 |
| `NCALC_OUT_OF_CALC_RANGE` | not_calculated | 규칙표에 없는 항목이라 보장 여부만 안내하고 금액은 계산하지 않아요 |
| `WH_SOURCES_CONFLICT` | withheld | 근거끼리 맞지 않아 답을 보류해요 |

## 9. 바꾸는 절차

1. 디스코드에 무엇을 왜 바꾸는지 한 줄 남겨요.
2. `schemas.py`와 이 문서를 같은 PR에서 고치고, `SCHEMA_VERSION`을 올려요.
   - 칸을 더하면 0.1을 올려요.
   - 칸 이름·뜻·코드를 바꾸면 0.1을 올리고 PR 제목에 [호환 깨짐]을 붙여요.
3. `python schemas.py`가 통과해야 해요. 코드표나 규칙표 예시를 바꿨으면 먼저 `python schemas.py --sync-contract`로 이 문서의 4.7·8장을 다시 채우고, 머리말의 버전을 손으로 올려요.
4. 그 기록을 받아 쓰는 역할이 PR을 확인해요.

   | 바꾼 기록 | 확인할 역할 |
   |---|---|
   | `Chunk` | 검색 |
   | `CalcInput` | 규칙 |
   | `CalcResult` | 검색·평가 |
   | `Answer` | 화면·평가 |
   | `GoldItem` | 모두 |
   | `FetchedPolicy` | 데이터 |
   | `AgentRun` | 화면 |

5. 코드 이름을 바꾸거나 없애면 `eval/gold/gold_team_v0.jsonl`(빌드 스크립트로 다시 만듦), `rule_table.csv`, `aliases.csv`도 같은 PR에서 고쳐요. `read_jsonl`·`load_rule_table`로 다시 읽어 확인해요. 자체 점검은 예시만 보기 때문에 실제 파일은 이렇게 확인해야 해요.

## 10. 팀이 정할 것 (이 초안이 가정한 것)

| # | 항목 | 이 초안의 가정 | 다르게 정하면 |
|---|---|---|---|
| 1 | 금액의 숫자 | 사람이 검증한 규칙표로 계산(`calc=rule_table`). v4안(LLM 추출)은 `calc=llm_extract`와 `ExtractedNumbers`로 받아, 규칙표와 비교해 추출 정확도를 재요. 실제 호출 1회에서 gpt-4o-mini는 자료 두 조각의 숫자 7개 중 5개만 맞혔어요(3장) | 기록 모양은 그대로이고 기본 실험 설정만 바뀌어요 |
| 2 | 계산 범위 | 4세대 3대비급여, 5세대 중증 3대비급여, 5세대 비중증 통원(v4 금액 문항 4개) | 담보 코드 11개는 그대로 두고 규칙표 줄만 늘리거나 줄여요 |
| 3 | 근거의 '쪽' | PDF 쪽과 인쇄 쪽을 둘 다 저장하고, 채점은 PDF 쪽 | 인쇄 쪽으로 채점하려면 `pages_overlap`과 정답 칸을 바꿔요 |
| 4 | 7/1 이후 도수치료 | **결정(10/23):** 영수증 칸으로 나눠요(4.8). 비급여는 정부 안내(복지부 Q7·Q14)를 근거로 0원(`not_covered`)과 '근거가 정부 안내'라는 주의(정답 Q15·Q23). 급여는 금액을 계산하지 않아요. 5세대는 금융위 5세대 Q&A 6번('본인부담금은 실손에서 급여로 보상, 통원은 95% 부담')대로 `NCALC_BENEFIT_OUTPATIENT` + `DOSU_MANAGED_BENEFIT`이에요(**10/23 채택:** Q&A 원본을 `data/raw/외부기준/`에 넣음, 10/26 규칙표 반영). 4세대는 약관에 관리급여 문장이 없고 이 Q&A는 5세대 설명 자료라 보험사 확인을 안내해요(`NCALC_MANAGED_UNCONFIRMED`, 정답 Q12). 참고치는 답변 문장에만 넣고 금액 칸에는 넣지 않아요 | 5세대 금액(1회 약 2,090원)까지 내려면 `ReceiptAmounts`와 `facility_type`이 필수가 돼요(5세대 약관 p.55 급여 통원 공제의 '건강보험 본인부담률을 곱한 금액'). 4세대에 대한 공식 답이 나오면 `FSC_G5_MANAGED_BENEFIT` 같은 줄을 4세대 판으로 더해요 |
| 5 | 입원 | 범위 밖 (`OOS_INPATIENT`). 계산 함수는 입원이면 판을 몰라도 `OOS_INPATIENT`를 돌려줘요. 10/23에 정답 Q30이 1~3세대 문항으로 바뀌어 팀 정답에는 입원 문항이 없어요 | 입원 규칙을 규칙표에 더해요. 정답에 입원 문항을 다시 넣을지는 팀이 정해요 |
| 6 | 보상 여부를 모르는 이력 | 보상한 것으로 세고, 몇 회를 그렇게 셌는지 `assumed_paid_count`에 적어 알려 줘요. 남은 횟수를 실제보다 크게 말하지 않으려는 거예요 | `calculate()`의 세는 방법만 바뀌어요 |
| 7 | 주(week) | 월~일 (복지부 Q10). 금감원 체외충격파 기준은 정의가 없어 같은 방식으로 가정 | `iso_week` 정의를 바꿔요 |
| 8 | 지원 판 | KB 4세대 24.01·26.02, 5세대 26.07. 나머지 4·5세대 KB 판(5세대 26.05·26.09 포함)은 목록에 미리 넣지 않아요(10/30 팀 결정). 판 이름이 있으면 `OOS_VERSION`, 계약일만 있으면 `ASK_VERSION_LABEL`이에요 | 화면의 '약관 가져오기'로 등록하면 `supported=true`로 목록에 들어가고, 규칙표 자동 확인을 통과한 줄만 금액을 계산해요(4.1, 10장 23번) |
| 9 | 상품코드 | 팀 메타데이터 기준 24270·25091·25369로 확정했어요 | (끝) |
| 10 | '연간' | 약관(계약일 기준 1년), 금감원 체외충격파 기준(7/1 이후 첫 치료일부터 1년), 관리급여(회계연도)를 따로 세요 | `CounterStatus`를 묶음마다 따로 둬서 바뀌지 않아요 |
| 11 | 규칙표 `verified` | 평가 전에 모든 줄을 규칙 담당이 아닌 사람이 원문과 대조해요 | |
| 12 | 판매 기간 | 팀 `메타데이터_약관버전.csv`의 세 판은 채웠어요. 그 밖의 KB 판은 목록에 없어요(10장 8번). 판매가 끝난 판은 `sale_to`를 비우지 않아요(4.1) | 없는 판의 계약일이 오면 `ASK_VERSION_LABEL`로 되물어요(5장 8번). '약관 가져오기'로 등록하면 공시실의 판매 기간이 함께 들어와요 |
| 13 | 5세대 중증 3대비급여 | 팀 26.07 파일 p.86(인쇄 84)으로 확인했어요: 공제 max(3만, 30%), 350만·250만·300만 원, 50회, 최초 10회 뒤 10회 단위. 팀원 증권의 가입금액도 350만 원이에요 | (끝) |
| 14 | 쪽이 없는 문서의 채점 | 문서 단위로 비교해요(7장, 팀 txt는 모두 6천 자 이하) | 더 엄하게 하려면 `pages_overlap`에 `article` 비교를 더해요 |
| 15 | 1~3세대 판 목록 | **결정(10/23):** 판 목록에 1~3세대 판이 들어오기 전까지 계약일(최근 재가입일)이 2021-07-01 이전인 증권을 1~3세대로 봐요(5장 7번, 정답 Q30). 팀 파일에는 4·5세대 3판만 있고, 약속은 1~5세대를 담을 수 있게 넓혔어요 | 데이터 담당이 KB 상품공시실의 1~3세대 판(판매 기간)을 `supported: false`로 넣으면 5장 5번에서 먼저 판정돼요 |
| 16 | 입력 정리 단계 | 질문 문장에서 `ExtractedInput`을 뽑아 화면 확인 뒤 `UserInput`에 채워요(2장 14번). **v0.5 현재 구현 전이에요:** `parse_question()`도, 실험에서 켜고 끄는 `ExperimentConfig` 칸도 아직 없어요. 그 칸은 날것 질문 평가(Q31~Q40)를 시작할 때 더해요 | 끄면 날것 질문은 거의 모두 되묻기로 끝나요(강사 피드백 10/22) |
| 17 | 정답의 공개 범위 | 저장소에는 팀 드라이브 자료만으로 만든 `gold_team_v0.jsonl`(30문항, 질문에 세대 없음)을 올려요. 개인이 만든 정답·날것 질문은 `eval/gold/local/`에 두고 올리지 않아요 | 팀이 날것 질문 트랙을 쓰기로 하면 `local/`의 것을 팀 자료 기준으로 고쳐 올려요 |
| 18 | 3대비급여 10회 뒤 | **결정(10/23):** 11회째부터는 금액은 계산하고(`computed`), 증상 개선 확인을 되묻고(`ASK_IMPROVEMENT`), 주의 `POLICY_REVIEW_10`을 붙여요(정답 Q08·Q22) | 개선 확인 전에는 `needs_input`으로 두면 금액을 보여 주지 않아요 |
| 19 | 이력을 모를 때 | **결정(10/23):** 3대비급여는 `history=None`이면 `ASK_HISTORY`(정답 Q27). **규칙 담당 제안(리뷰에서 확인):** 일반 비급여 통원은 이력을 몰라도 계산하고 연 100회는 반영하지 않았다고 알려요(4.8) | '이력 없음'으로 보고 계산하면 되묻기는 줄지만, 한도를 넘긴 사람에게 금액을 잘못 안내할 수 있어요 |
| 20 | 약관 면책(단순 피로) | **10/23 반영(팀 제안 1번, PR에서 팀 확인):** 질병 코드 `simple_fatigue`로 판정해요. 입력 정리가 질문 문장에서 이 코드를 뽑고 화면에서 확인받아요(2장 14번). 글(`disease_text`)만 있으면 계산은 면책을 판단하지 않아요. **입력 정리(LLM)가 생기기 전에는:** 화면의 '치료 목적' 칸(질환·통증 치료 / 단순 피로 해소)에서 '단순 피로 해소'를 고르면 `simple_fatigue`가 돼요. 질문·질환명 문장에 피로 신호(검색 `fatigue_signal()`)가 있으면 화면이 치료 목적을 묻고, '예'일 때만 `simple_fatigue`로 채우고 `filled_from_text`에 `visit.disease`를 남겨요. 확인 전이면 검색이 ③에 확인 안내와 `ASK_DISEASE`를 붙여요(상태·금액은 그대로). 그래서 '모르겠어요'로 두고 비용을 넣으면 금액이 안내와 함께 보여요 | 다른 면책(미용·예방 등)도 코드로 판정하려면 같은 방식으로 질병 코드와 규칙 종류를 더해요 |
| 21 | 금감원 체외충격파 '연간'의 두 번째 해부터 | 원문(보도자료 2026-06-24)은 '시행(26.7.1.) 이후 최초로 치료를 받는 날부터 1년'만 정해요. 그 1년이 지난 진료는 연 12회·부위당 6회를 세지 않고 '기준 적용'(`FSS_ESWT_APPLIES`)과 주 1회만 봐요. 다음 기간을 짐작해 세면 근거 없는 주의가 나와요 | 첫 치료일의 해당일마다 1년씩 이어 가거나, 1년이 지난 뒤 다시 처음 치료받은 날부터 새로 세요. 어느 쪽이든 counters.py 한 곳만 바뀌어요 |
| 22 | 주제 밖 질문 | **현재 결정(#22):** `answer()`가 판 고르기 전에 질문 문장으로 판정해요(`out_of_topic()`). 다른 보험 상품이나 그 상품의 담보 말이 있고 실손·의료비·치료 맥락이 없을 때만 `OOS_TOPIC`이에요(3장, 정답 Q28). 상품 이름 하나만으로 거절하지 않아요('자동차보험으로 치료받았는데 실손도 되나요?'는 실손 질문). LLM이 필요 없고 결과가 늘 같아요 | 입력 정리(LLM)가 주제 밖을 표시하고 사람이 확인하게 하려면 `ExtractedInput`·`UserInput`에 `off_topic` 칸을 더해요. 목록에 없는 상품·표현(예: '교통사고 합의금은 얼마예요?')도 잡을 수 있지만, LLM 비용과 확인 단계가 들어요 |
| 23 | 근골격 MRI | **결정(10/28, B):** 척추 MRI면 심평원 척추 MRI 급여기준 고시를 ②층 주의(`HIRA_SPINE_MRI_CRITERIA`)와 근거로 붙이고, 영수증 급여 칸 MRI는 `NCALC_BENEFIT_OUTPATIENT`로 안내해요(4.8). 뇌 MRI 고시·보도자료는 허리·무릎 질문에 엉뚱한 근거로 올라와 넣지 않았어요(PR #42). 5세대 비중증 MRI(`nonsevere_mri`)는 공제 줄이 없어 금액을 계산하지 않아요 | 5세대 비중증 MRI 금액을 내려면 약관 원문에서 공제·한도 줄을 찾아 넣고 다른 사람이 검수해요. 무릎·어깨 MRI 고시를 더하면 `CRITERIA_WARNINGS`에 문서와 부위를 한 줄씩 더해요 |

## 11. 근거 자료

**팀 자료**
- 팀 사전기획서 v4 (2026-10-21)
  - 7.2 입력 정의
  - 8.1 설계
  - 9.1 평가 30문항 구성
  - 9.4 실험 순서
- v4 검토 메모 (2026-10-21)
  - Baseline 1 실측: 약관 전체는 4세대 약 14.2만·5세대 약 16.8만 토큰, 검색 대상만은 약 5.6만·7.8만 토큰
  - 정답 표의 '세션 입력' 칸
  - 버전 정확도와 층 혼동 지표
  - 추출 정확도
- GitHub 협업 가이드: 폴더·브랜치 이름, `data/raw/`·`private/` 규칙

**팀 드라이브 `rag_4팀_데이터` (2026-10-21, 10/22 저녁에 내려받아 대조)**
- 약관 3개(PDF 원본): 4세대 24.01(24270, 146쪽), 4세대 26.02(25091, 146쪽), 5세대 26.07(25369, 163쪽). 글자층 한글 비율 81~82%
- 외부기준 txt 5개: 금감원 체외충격파 분쟁조정기준(시행 7/1)·보도자료(6/24), 금감원 도수치료 분쟁해결기준(1/16), 복지부 관리급여 보도자료(7/1)·급여기준 질의응답(Q1·2·4·7~14 발췌)
- 분쟁사례 txt 4개: 072·157(비급여 주사료, 3세대 사례), 128(의학적 증거), 099(4세대 할증)
- 팀원 5세대 증권(보장내용 8쪽, 개인정보 제거): 계약일 2026-07-29, 급여 5천만(통원 회당 20만), 중증 비급여 각 5천만, 중증 3대비급여 350만, 비중증 비급여 각 1천만(통원 일당 20만), 비중증 MRI 200만
- 메타데이터 csv 3개: 약관버전(판매 기간·상품코드), 외부기준·분쟁사례(기관·발표일·시행일·출처), 약관_검색범위(구간·인쇄 쪽·PDF 쪽·포함 여부)

**약관 쪽 (팀 파일 기준)**
- KB 4세대 24.01(24270)·26.02(25091): 두 파일 쪽이 같아요
  - 3대비급여 <표1>과 10회 주): PDF p.79(인쇄 78) · 보상 횟수 예시·④ 1호(치료행위마다 1회): p.80
  - 비급여 통원 <표1>(3만 원·30%)·연 100회: 상해 p.77, 질병 p.78 · 통원 1회당 20만 원: p.84
  - 보상하지 않는 사항(단순한 피로): p.83 · 급여 통원 공제·같은 날 외래+처방: p.52–53 · 재가입: p.33
- KB 5세대 26.07(25369)
  - 중증 3대비급여 <표1>과 10회 주): p.86(인쇄 84) · 산정특례 ①: p.85
  - 중증 통원 <표1>(3만 원·30%)·연 100회: 상해 p.83, 질병 p.84
  - 비중증 통원 1일당 <표1>(5만 원·50%)·연 100일: 상해 p.96, 질병 p.97 · 1일당 20만 원: p.104
  - 비중증 보상하지 않는 사항: 상해 15·16·17호 p.100, 질병 16·17호 p.101, 18호 p.102
  - 급여 통원 공제(본인부담률 포함): p.55·57 · 보상하지 않는 사항(단순한 피로): p.91·103
  - 대조용 26.09판(25478)과 쪽이 같았어요(중증 3대비급여 p.86 등)

**금감원 기준**
- 체외충격파 분쟁조정기준: 적응증 7개 부위 9개 질환, 연 12회·부위당 6회·주 1회, 동일 회차 1개 부위, 금기증
- 금감원 보도자료 2026-06-24: '연간' 산정 = 7/1 이후 첫 치료일부터 1년
- 도수치료 분쟁해결기준 (2026-01-16): 객관적 검사 2개 이상

**정부 자료**
- 복지부 도수치료 급여기준 질의응답
  - 1쪽: Q2 시행일 7/1
  - 2쪽: Q9 1일 1회, Q10 주 = 월~일, Q11 연간 = 회계연도·2026은 15회
  - 3쪽: Q7·Q14 개인적 필요는 실손 미적용
  - 6쪽: Q25 선별급여 95%·청구 명세서 F항
- 금융위 5세대 실손 Q&A: 2번(2쪽, 비중증 근골격계 제외), 6번(4쪽, 관리급여 본인부담금은 급여로 보상, 통원 95% 부담)

**라이브러리·계산 실측:** chromadb 1.5.9 메타데이터 제약(2026-10-21), langchain-chroma 1.1.0 필터 통과 8가지(2026-10-22), openai 3.8.0 strict 변환과 langchain-openai 1.7.2 바인딩(호출 없이, 2026-10-22), gpt-4o-mini 실제 호출 2회(2026-10-22, 총 2,753토큰: `AnswerDraft` 1,690·`ExtractedNumbers` 1,063, 각 2.2~2.4초). 원 미만 처리는 고정 비율 4개를 1~300만 원에서, 본인부담률은 35,007가지 영수증 조합에서 정수 계산과 대조했어요. 자체 점검(v0.2)은 Python 3.12와 3.14에서 통과했어요.
