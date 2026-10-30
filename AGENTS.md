# 실손Check 팀 에이전트 안내

팀원 누구의 에이전트든 이 저장소에서 일을 시작할 때 이 파일을 읽어요. Claude Code는 `CLAUDE.md`를 거쳐, Codex와 GitHub Copilot 에이전트는 바로 읽어요. 내용을 바꿀 때는 PR로 바꾸고, 한 명 이상이 확인해요. 짧게 유지해요. 에이전트가 세션마다 읽어서, 길면 그만큼 비용이 들어요.

## 프로젝트

- **실손Check:** KB손해보험 실손 약관과 금감원·복지부 기준을 근거로, 통원 치료의 예상 보험금과 주의점을 근거 쪽과 함께 알려 주는 RAG 서비스예요. 근거 자료는 `data/raw/`(팀 드라이브 `rag_4팀_데이터` 구조 그대로)에 있는 것만 써요. 금융위 5세대 Q&A는 5세대에만 근거로 써요(`CONTRACT.md` 10장 4번).
  - 약관: 4세대 24.01·26.02판, 5세대 26.07판. 목록에 없는 판은 에이전트(`agent/`)가 KB 상품공시실에서 가져와 등록해요.
  - LG CNS KG 과정 2차 미니프로젝트, 4명, 발표 2026-11-02(월)
- **답변은 3층이에요.**
  - ① 약관상 예상 금액
  - ② 공개 기준상 주의점
  - ③ 확인할 수 없는 것

## 지금 계획 (10/28)

- **목표는 최종 구현 하나가 화면에서 끝까지 도는 것이에요.** Baseline·실험 비교·지표(Hit@5·MRR 등)는 하지 않기로 했어요. 저장소에 남은 `answer_baseline0()`·`ExperimentConfig` 같은 실험용 코드는 지우지 않지만 새로 늘리지 않아요. 자료를 넣을지 정하는 작은 비교(예: 별칭 켬/끔)는 괜찮아요.
- **화면은 Svelte + FastAPI예요(10/28, 강사 피드백).** Streamlit(`app/app.py`)은 비상용으로 남겨요.
- **흐름:** Svelte 화면(`web/`) → API(`api/main.py` → `api/service.py`) → `UserInput` → `retrieval/pipeline.py`의 `answer()` → 주제 밖 판정 → 판 고르기(`data/versions.py`) → 계산(`rules/calc.py`) → 검색 → LLM이 3층 문장 → 화면
  - 화면 규칙(판 판정, 보류 안내, 근거 요약, 증권 칸 채우기, 계산만 흐름으로 넘어가기)은 `app/core.py` 한 곳에 두고 Svelte·Streamlit이 같이 써요. 화면 코드에 같은 규칙을 다시 쓰지 않아요.
  - 증권 PDF는 `data/certificate.py`가 읽어요.
  - 검색·LLM을 끄거나 계산이 `CalcNotSupported`로 멈추면 `app/demo_answer.py`(계산만, LLM 없음)로 답해요.
- **새 판 흐름(에이전트):** 화면의 '약관 가져오기' → `agent/run.py` → 가져오기(`agent/fetch.py`) → 등록(`data/register.py`) → 규칙 자동 확인(`rules/draft.py`). 모두 통과한 줄은 `verified`·`checked_by=자동확인`으로 규칙표에 들어가고, 걸리면 `rules/drafts/`에 두고 금액을 보류해요.
- **확인 기준:** 팀 정답 30문항이 화면 흐름에서 정답과 맞는지 봐요. 실제 OpenAI로 30문항을 돌리는 건 비용이 들어 사람에게 먼저 물어요.
- **발표 시연(11/02):** 26.05판(5세대) 증권으로 '약관 가져오기' → 자동 확인 통과 → 금액까지 보여요. 시연·리허설로 등록한 판의 파일(`data/processed`·`rules/rule_table.csv`의 변경, 새 PDF, `rules/drafts/`)은 커밋하지 않고 `git restore data/ rules/`·`git clean`으로 되돌려요.

## 먼저 읽을 것

1. `CONTRACT.md` 0장·2장: 데이터 형식 약속이에요. 기록 모양의 정본은 `schemas.py`예요.
2. `README.md`: 설치·실행 방법과 변경 이력이에요. 최근 무엇이 바뀌었는지는 변경 이력 맨 위 줄부터 봐요.
3. `eval/gold/gold_team_v0_검수표.md`: 팀 정답 30문항이에요. 정답 JSONL은 손으로 고치지 않고 `eval/gold/build_gold_team_v0.py`를 고쳐 다시 만들어요. `eval/gold/local/`은 개인 작업용이라 커밋하지 않아요.
4. 이어서 하는 작업이면 관련 PR 본문(`gh pr view <번호>`): 지난 작업의 이유와 확인 방법이 있어요.

## 폴더와 담당

| 폴더 | 담당 | 사람 |
|---|---|---|
| `data/` | 데이터·증권 (추출, 청킹, 문서·판 목록, 별칭, 증권 읽기) | 신예림 |
| `retrieval/` | 검색·답변 (색인, 검색, `answer()`, 프롬프트) | 최윤지 |
| `rules/` | 규칙·계산 (규칙표, 계산 함수, 횟수 세기) | 정재우 |
| `eval/` · `app/` · `api/` · `web/` | 화면·연결 (팀 정답, Svelte 화면, API 서버, 화면 공용 규칙 `app/core.py`, 비상용 Streamlit, PR 확인과 main 합치기) | 이윤지 |
| `agent/` | 약관 자동 수집 에이전트 (약관 PDF 가져오기, 단계 순서대로 부르기) | 이윤지 |

남의 폴더나 공용 파일(`CONTRACT.md`, `schemas.py`, `requirements.txt`, 이 파일)을 고칠 때는 먼저 사람에게 알려요.

## 반드시 지킬 것

1. **기록 모양은 `schemas.py` 모델을 따라요.**
   - 필요한 칸이나 코드가 없으면 dict 키를 임의로 늘리지 마세요.
   - `CONTRACT.md` 9장 절차대로 두 파일을 함께 고쳐요.
2. **금액은 규칙표와 계산 코드만 만들어요.**
   - 규칙표는 `rules/rule_table.csv`예요.
   - LLM이 금액을 만들게 하지 않아요. 규칙 숫자를 코드에 직접 쓰지 않아요.
3. **근거는 `doc_id`와 `page_pdf`로 적어요.** 약관 PDF는 `data/raw/`의 한 벌만 써요.
4. **개인정보**
   - 증권 원본과 영수증은 `private/`에만 둬요.
   - 질문 문장은 `mask_pii()`로 가린 뒤에만 LLM에 보내요.
   - 질문 문장에서 뽑은 값(`ExtractedInput`)은 사용자가 화면에서 확인한 뒤에만 `UserInput`에 채워요. 세대·판은 문장에서 뽑지 않고 증권으로만 정해요.
   - 실험 기록에는 합성 입력만 남겨요.
   - `.env`와 API 키는 커밋하지 않아요.
5. **LLM 호출은 비용이 들어요.**
   - 테스트는 가짜 LLM·가짜 임베딩으로 돌려요.
   - 실제 OpenAI를 부르는 실행(30문항 전체 답변 등)은 호출 수를 세고 사람에게 확인받아요.
6. **모르는 칸은 짐작해 채우지 않고 되묻기 코드로 돌려줘요.**
7. **프롬프트에 개수를 강제하지 않아요.** "정확히 3개" 같은 지시는 없는 내용을 지어내게 만들어요.

## 작업 방식

- **브랜치와 커밋**
  - 브랜치 이름은 `역할/할일`이에요. 예: `rules/3nb-calc`
  - 커밋 메시지는 `[역할] 무엇을 했는지`예요.
- **PR과 main:** 팀원은 브랜치로 PR을 올리고 main에 직접 커밋하지 않아요. 화면·연결 담당이 PR을 확인해 main에 합쳐요. 화면·연결 담당은 자기 폴더(`app/`·`eval/`·`api/`·`web/`) 작업과 합칠 때 생긴 README 충돌 정리를 main에 바로 올려요.
  - PR을 합칠 때는 대상 브랜치가 `main`인지 확인해요. 다른 PR 위에 쌓은 PR은 그 PR이 먼저 합쳐지면 main이 아닌 쪽으로 합쳐질 수 있어요(#38).
- **PR 본문:** 무엇을, 왜, 어떻게 확인했는지 적어요. 다른 담당이 할 일이 생기면 "○○ 담당께"로 따로 적어요. 다음 사람의 에이전트가 이 기록을 읽고 이어 가요.
- **PR 전 점검**
  - `python schemas.py`가 통과해야 해요.
  - 아래 테스트가 모두 통과해야 해요. 다른 PR이 먼저 합쳐지면 충돌 없이도 테스트가 깨질 수 있어서, 최신 main을 합친 뒤 한 번 더 돌려요.
  - 코드표나 규칙표 예시를 바꿨으면 `python schemas.py --sync-contract`를 먼저 돌려요.
- **README 변경 이력:** PR마다 한 줄씩, 그 PR 안에서 함께 고쳐요. 최신 줄이 맨 위예요.

## 자주 쓰는 명령

```bash
python schemas.py                          # 데이터 형식 자체 점검
python schemas.py --codebook               # 코드표
python schemas.py --json-schema AnswerDraft  # LLM 구조화 출력 스키마 (ExtractedInput·ExtractedNumbers도 같은 방법)
python schemas.py --sync-contract           # 코드표·규칙표 예시를 바꿨을 때 CONTRACT.md 다시 채우기
python eval/gold/build_gold_team_v0.py      # 팀 정답 다시 만들기(검증 포함)
python -m unittest rules.test_calc data.test_versions data.test_certificate data.test_aliases retrieval.test_pipeline retrieval.test_search agent.test_agent rules.test_draft api.test_api
python rules/draft.py check <doc_id>        # 새 판 규칙 자동 확인 결과만 보기(파일은 그대로)

# 화면: 터미널 두 개 (검색·LLM 답변은 .env의 OPENAI_API_KEY 필요)
uvicorn api.main:app --reload --port 8000   # API 서버, http://localhost:8000/docs
cd web && npm install && npm run dev        # Svelte 화면, http://localhost:5173 (Node.js LTS, npm install은 처음 한 번)
streamlit run app/app.py                    # 비상용 화면
gh pr view <번호>                           # 지난 작업의 이유와 확인 방법
```

패키지 버전은 `CONTRACT.md` 1장의 조합에 맞춰요. 화면 패키지는 `web/package-lock.json`으로 고정해요.

## 사람에게 먼저 물어볼 것

- 약속(칸·코드·규칙표)이나 범위(지원 판, 계산 범위)를 바꾸는 일
- 비용이 드는 실행, 파일 내려받기
- 개인정보가 닿는 작업, 되돌리기 어려운 git 작업(강제 푸시, 이력 지우기)

## 개인 설정

개인 지시는 이 파일에 넣지 않아요. Claude Code는 저장소의 `CLAUDE.local.md`(커밋되지 않음)나 자기 PC의 설정을 쓰고, Codex는 자기 PC의 개인 설정 파일을 써요.
